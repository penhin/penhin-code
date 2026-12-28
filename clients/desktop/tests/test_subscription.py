"""Offline quota probes with synthetic OAuth credentials and provider transports."""

import base64
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest
from penhin import ModelClient
from penhin.auth import OAuthCredential
from penhin.providers.openai import CodexHTTPError, OpenAICodexProvider

from penhin_code import account_usage as accounts
from penhin_code.account_usage import account_usage, watch_subscription


CODEX = "openai-codex"
ORIGIN = "https://chatgpt.com/backend-api"
CLAIMS = {"https://api.openai.com/auth": {"chatgpt_plan_type": "pro"}, "email": "user@example.invalid"}
TOKEN = "header." + base64.urlsafe_b64encode(json.dumps(CLAIMS).encode()).decode().rstrip("=") + ".signature"
AUTH = OAuthCredential(TOKEN, "refresh-secret", 4_000_000_000, "test-account")


@pytest.fixture(params=["personal", "project"])
def replies(monkeypatch, request):
    resolver = SimpleNamespace(resolve=lambda provider: SimpleNamespace(credential=AUTH, provider=provider))
    project = request.param == "project"
    connection = SimpleNamespace(options={}, project_auth=SimpleNamespace(resolver=resolver) if project else None)
    monkeypatch.setattr(accounts, "provider_connection", lambda provider: connection)
    monkeypatch.setattr(accounts, "auth_resolver", lambda: pytest.fail("used personal credentials") if project else resolver)
    responses = []
    client = httpx.Client

    def serve(request):
        assert request.method == "GET" and str(request.url) == ORIGIN + "/wham/usage"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert request.headers["chatgpt-account-id"] == "test-account"
        assert "refresh-secret" not in str(request.headers.raw)
        assert responses, "Unexpected network request"
        return responses.pop()

    def offline(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(serve), **kwargs)

    monkeypatch.setattr(httpx, "Client", offline)
    return responses, connection, resolver


def test_read_only_account_quota_returns_only_usage(replies):
    responses, _, _ = replies
    responses.append(httpx.Response(200, json={
        "plan_type": "plus", "email": "user@example.invalid", "account_id": "test-account",
        "rate_limit": {
            "primary_window": {"limit_window_seconds": 18000, "used_percent": 0, "reset_at": 1900000000},
            "secondary_window": {"limit_window_seconds": 604800, "used_percent": 10.5},
        },
        "credits": {"balance": "0", "unlimited": False},
    }))
    assert account_usage(CODEX) == {
        "kind": "subscription", "provider": CODEX, "status": "ok", "plan": "Plus",
        "windows": [
            {"minutes": 300, "used": 0, "resets_at": 1900000000},
            {"minutes": 10080, "used": 10.5, "resets_at": None},
        ],
        "credits": "0", "unlimited": False,
    }


def test_unsupported_credentials_and_gateways_never_make_requests(replies):
    _, connection, resolver = replies
    assert account_usage("anthropic")["status"] == "unsupported"
    connection.options = {"base_url": ORIGIN + ".invalid"}
    assert account_usage(CODEX)["status"] == "unsupported"
    connection.options = {}
    for credential in (replace(AUTH, expires_at=0), replace(AUTH, account_id=None)):
        resolver.resolve = lambda provider: SimpleNamespace(credential=credential, provider=provider)
        assert account_usage(CODEX)["status"] == "unauthorized"


@pytest.mark.parametrize(("response", "expected"), [
    (httpx.Response(401, text=TOKEN), "unauthorized"),
    (httpx.Response(302, headers={"location": "https://other.invalid/"}), "unavailable"),
    (httpx.Response(200, json={
        "plan_type": "private", "credits": {"balance": "secret", "unlimited": "yes"},
        "rate_limit": {
            "primary_window": {"limit_window_seconds": 604800, "used_percent": "NaN"},
            "secondary_window": {"limit_window_seconds": 1, "used_percent": True},
        },
    }), "unavailable"),
])
def test_missing_and_malformed_quotas_do_not_invent_zero_or_leak_data(replies, response, expected):
    responses, _, _ = replies
    responses.append(response)
    assert account_usage(CODEX) == {
        "kind": "subscription", "provider": CODEX, "status": expected, "plan": "Pro",
        "windows": [], "credits": None, "unlimited": False,
    }


def test_existing_codex_transport_reports_only_official_response_headers():
    seen = []
    headers = {
        "x-codex-primary-window-minutes": "300",
        "x-codex-primary-used-percent": "100",
        "x-codex-primary-reset-at": "1900000000",
        "x-codex-secondary-window-minutes": "10080",
        "x-codex-secondary-used-percent": "nan",
        "x-codex-credits-unlimited": "true",
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(429, headers=headers))
    for base_url in ("https://other.invalid", ORIGIN):
        with httpx.Client(transport=transport) as client:
            provider = OpenAICodexProvider(TOKEN, "test-account", base_url=base_url, client=client)
            with ModelClient(provider, "test", provider_id=CODEX, retry_delays=()) as model:
                watch_subscription(model, seen.append)
                with pytest.raises(CodexHTTPError, match="429"):
                    model.call_with_retry("", [{"role": "user", "content": "hello"}])
    assert seen == [{
        "kind": "subscription", "provider": CODEX, "status": "ok", "plan": "Pro",
        "windows": [{"minutes": 300, "used": 100, "resets_at": 1900000000}],
        "credits": None, "unlimited": True,
    }]


def test_anthropic_subscription_observes_an_existing_request_only_for_oauth(monkeypatch):
    import httpx2
    from penhin.providers.anthropic import AnthropicProvider

    seen, requests = [], []

    def respond(transport, request):
        assert request.method == "POST" and request.url.host == "api.anthropic.com"
        requests.append(request.url.path)
        return httpx2.Response(200, headers={"anthropic-ratelimit-unified-7d-utilization": "0.1"}, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "test",
            "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 2},
        })

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", respond)
    for credentials in ({"api_key": "test-only"}, {"auth_token": "test-only", "oauth": True}):
        provider = AnthropicProvider(base_url="https://api.anthropic.com", **credentials)
        with ModelClient(provider, "test", provider_id="anthropic", retry_delays=()) as model:
            watch_subscription(model, seen.append)
            assert model.generate_text(system="", prompt="hello") == "done"
        if "api_key" in credentials:
            assert not seen
    assert requests == ["/v1/messages", "/v1/messages"]
    assert len(seen) == 1 and seen[0]["provider"] == "anthropic"
    assert seen[0]["windows"] == [{"minutes": 10080, "used": 10, "resets_at": None}]


def test_usage_failure_cannot_interrupt_the_image_wrapped_chat_stream(tmp_path):
    from pathlib import Path
    import runpy

    configure_images = runpy.run_path(str(Path(__file__).resolve().parents[1] / "host.py"))["configure_images"]
    received = []

    def fail(usage):
        received.append(usage)
        raise RuntimeError("Window closed")

    def serve(request):
        terminal = {"type": "response.completed", "response": {
            "status": "completed", "output": [{"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "done"}]}],
        }}
        return httpx.Response(200, headers={"x-codex-credits-balance": "0.125"},
                              text="data: " + json.dumps(terminal) + "\n\n")

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        provider = OpenAICodexProvider(TOKEN, "test-account", base_url=ORIGIN, client=client)
        with ModelClient(provider, "test", provider_id=CODEX, retry_delays=()) as model:
            watch_subscription(model, fail)
            configure_images(model, tmp_path)
            assert model.generate_text(system="", prompt="hello") == "done"
    assert received[0]["credits"] == "0.125"
