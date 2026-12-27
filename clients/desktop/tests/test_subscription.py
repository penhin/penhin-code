"""Offline quota probes with synthetic OAuth credentials and provider transports."""

import base64
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest
from penhin.auth import OAuthCredential

from penhin_code.subscription import refresh_subscription, subscription_info, watch_subscription


CODEX = "openai-codex"
ORIGIN = "https://chatgpt.com/backend-api"
CLAIMS = {"https://api.openai.com/auth": {"chatgpt_plan_type": "pro"}, "email": "user@example.invalid"}
TOKEN = "header." + base64.urlsafe_b64encode(json.dumps(CLAIMS).encode()).decode().rstrip("=") + ".signature"
AUTH = OAuthCredential(TOKEN, "refresh-secret", 4_000_000_000, "test-account")


@pytest.fixture
def replies(monkeypatch):
    monkeypatch.delenv("PENHIN_OPENAI_CODEX_BASE_URL", raising=False)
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
    return responses


def test_read_only_account_quota_returns_only_usage(replies):
    hint = subscription_info(CODEX, AUTH)
    assert hint["plan"] == "Pro" and not hint["windows"] and hint["credits"] is None
    replies.append(httpx.Response(200, json={
        "plan_type": "plus", "email": "user@example.invalid", "account_id": "test-account",
        "rate_limit": {
            "primary_window": {"limit_window_seconds": 18000, "used_percent": 0, "reset_at": 1900000000},
            "secondary_window": {"limit_window_seconds": 604800, "used_percent": 10.5},
        },
        "credits": {"balance": "0", "unlimited": False},
    }))
    assert refresh_subscription(CODEX, AUTH) == {
        "kind": "subscription", "provider": CODEX, "status": "ok", "plan": "Plus",
        "windows": [
            {"minutes": 300, "used": 0, "resets_at": 1900000000},
            {"minutes": 10080, "used": 10.5, "resets_at": None},
        ],
        "credits": "0", "unlimited": False,
    }


def test_unsupported_credentials_and_gateways_never_make_requests(replies, monkeypatch):
    for credential in (None, replace(AUTH, expires_at=0), replace(AUTH, account_id=None)):
        assert refresh_subscription(CODEX, credential)["status"] == "unauthorized"
    assert refresh_subscription("anthropic", AUTH)["status"] == "unsupported"
    monkeypatch.setenv("PENHIN_OPENAI_CODEX_BASE_URL", ORIGIN + ".invalid")
    assert refresh_subscription(CODEX, AUTH)["status"] == "unsupported"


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
    replies.append(response)
    assert refresh_subscription(CODEX, AUTH) == {
        **subscription_info(CODEX, AUTH), "status": expected,
    }
    assert subscription_info(CODEX, replace(AUTH, access_token="opaque"))["plan"] is None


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
    with httpx.Client(transport=transport) as client:
        provider = SimpleNamespace(client=client, access_token=TOKEN)
        watch_subscription(SimpleNamespace(provider_id=CODEX, provider=provider), seen.append)
        client.post("https://other.invalid/codex/responses")
        client.post(ORIGIN + "/codex/responses")
    assert seen == [{
        "kind": "subscription", "provider": CODEX, "status": "ok", "plan": "Pro",
        "windows": [{"minutes": 300, "used": 100, "resets_at": 1900000000}],
        "credits": None, "unlimited": True,
    }]


def test_anthropic_subscription_observes_an_existing_request_only_for_oauth():
    seen = []
    headers = {"anthropic-ratelimit-unified-7d-utilization": "0.1"}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, headers=headers))
    with httpx.Client(transport=transport) as client:
        sdk = SimpleNamespace(_client=client, auth_token=None)
        model = SimpleNamespace(provider_id="anthropic", provider=SimpleNamespace(client=sdk))
        watch_subscription(model, seen.append)
        client.post("https://api.anthropic.com/v1/messages")
        assert not seen
        sdk.auth_token = "synthetic"
        watch_subscription(model, seen.append)
        client.post("https://api.anthropic.com/v1/messages?beta=true")
    assert seen[0]["windows"] == [{"minutes": 10080, "used": 10, "resets_at": None}]


def test_usage_failure_cannot_interrupt_the_image_wrapped_chat_stream(tmp_path):
    from pathlib import Path
    import runpy

    image_client = runpy.run_path(str(Path(__file__).resolve().parents[1] / "host.py"))["ImageClient"]
    received = []

    def fail(usage):
        received.append(usage)
        raise RuntimeError("Window closed")

    def serve(request):
        return httpx.Response(200, headers={"x-codex-credits-balance": "0.125"}, text="event")

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        provider = SimpleNamespace(client=client, access_token=TOKEN)
        watch_subscription(SimpleNamespace(provider_id=CODEX, provider=provider), fail)
        provider.client = image_client(client, tmp_path)
        with provider.client.stream("POST", ORIGIN + "/codex/responses", json={"input": []}) as reply:
            assert list(reply.iter_lines()) == ["event"]
    assert received[0]["credits"] == "0.125"
