"""Exercise the desktop balance response through Penhin's offline transport."""

from types import SimpleNamespace

import httpx
import pytest
from penhin.auth import ApiKeyCredential, ResolvedAuth

from penhin_code import account_usage as accounts


@pytest.fixture
def api_balance(monkeypatch):
    def query(provider, key, base_url=""):
        auth = ResolvedAuth(provider, ApiKeyCredential(key=key), "test") if key else None
        resolver = SimpleNamespace(resolve=lambda _: auth)
        connection = SimpleNamespace(options={"base_url": base_url}, project_auth=None)
        monkeypatch.setattr(accounts, "provider_connection", lambda _: connection)
        monkeypatch.setattr(accounts, "auth_resolver", lambda: resolver)
        return accounts.account_usage(provider)

    return query


@pytest.fixture
def server(monkeypatch):
    replies = []
    client = httpx.Client

    def handle(request):
        assert request.method == "GET"
        assert str(request.url) == "https://api.deepseek.com/user/balance"
        assert request.headers["Authorization"] == "Bearer test-secret"
        assert replies, "Unexpected request, retry or redirect"
        reply = replies.pop()
        if isinstance(reply, Exception):
            raise reply
        return reply

    def offline(**options):
        assert options["trust_env"] is options["follow_redirects"] is False
        assert 0 < options["timeout"] <= 10
        return client(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(httpx, "Client", offline)
    return replies


@pytest.mark.parametrize("base_url", ["", "https://api.deepseek.com", "https://api.deepseek.com/v1/"])
def test_total_balance_is_exact_and_does_not_imply_a_quota(server, api_balance, base_url):
    server.append(httpx.Response(200, json={
        "is_available": True,
        "balance_infos": [
            {"currency": "CNY", "total_balance": "1.000006", "granted_balance": "1.00"},
            {"currency": "USD", "total_balance": "0.00"},
        ],
        "unknown": "test-secret",
    }))
    assert api_balance("deepseek", "test-secret", base_url) == {
        "provider": "deepseek", "kind": "api", "status": "ok", "balances": [
            {"currency": "CNY", "amount": "1.000006"},
            {"currency": "USD", "amount": "0.00"},
        ],
    }


@pytest.mark.parametrize(("provider", "base_url"), [
    ("openai", ""),
    ("deepseek", "https://gateway.invalid"),
    ("deepseek", "https://api.deepseek.com@other.invalid"),
    ("deepseek", "https://api.deepseek.com.invalid"),
    ("deepseek", "https://api.deepseek.com/v1/custom"),
    ("deepseek", "http://api.deepseek.com"),
])
def test_unknown_gateways_never_send_keys(server, api_balance, provider, base_url):
    assert api_balance(provider, "test-secret", base_url) == {
        "provider": provider, "kind": "api", "status": "unsupported", "custom": bool(base_url),
    }
    assert api_balance("deepseek", None)["status"] == "unconfigured"


@pytest.mark.parametrize(("response", "status"), [
    (httpx.Response(302, headers={"Location": "https://gateway.invalid"}), "unavailable"),
    (httpx.Response(403, text="test-secret"), "unauthorized"),
    (httpx.Response(429), "unavailable"),
    (httpx.ConnectTimeout("test-secret"), "unavailable"),
    (httpx.Response(200, text="not json"), "unavailable"),
    (httpx.Response(200, json={"balance_infos": []}), "unavailable"),
    (httpx.Response(200, json={"balance_infos": [
        {"currency": "CNY", "total_balance": "NaN"},
    ]}), "unavailable"),
    (httpx.Response(200, json={"balance_infos": [
        {"currency": "test-secret", "total_balance": "1.00"},
    ]}), "unavailable"),
])
def test_invalid_responses_never_expose_secrets_or_fake_a_zero(server, api_balance, response, status):
    server.append(response)
    assert api_balance("deepseek", "test-secret") == {
        "provider": "deepseek", "kind": "api", "status": status, "balances": [],
    }


def test_usage_requires_https_and_a_bounded_json_object(server, api_balance):
    assert api_balance("deepseek", "test-secret", "http://api.deepseek.com/user/balance")["status"] == "unsupported"
    for payload in ([], {"balance_infos": [{"currency": "USD", "total_balance": "5"}], "data": "x" * 65536}):
        server.append(httpx.Response(200, json=payload))
        assert api_balance("deepseek", "test-secret")["status"] == "unavailable"
        assert not server
