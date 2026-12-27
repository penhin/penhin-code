"""Retain the locked Penhin 0.1.2 balance adapter's offline safety checks."""

import httpx
import pytest

from penhin_code._legacy_account_usage import api_balance, read_usage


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
def test_total_balance_is_exact_and_does_not_imply_a_quota(server, base_url):
    server.append(httpx.Response(200, json={
        "is_available": True,
        "balance_infos": [
            {"currency": "CNY", "total_balance": "1.000006", "granted_balance": "1.00"},
            {"currency": "USD", "total_balance": "0.00"},
        ],
        "unknown": "test-secret",
    }))
    assert api_balance("deepseek", "test-secret", base_url) == {
        "kind": "api", "status": "ok", "balances": [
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
def test_unknown_gateways_never_send_keys(server, provider, base_url):
    assert api_balance(provider, "test-secret", base_url)["status"] == "unsupported"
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
def test_invalid_responses_never_expose_secrets_or_fake_a_zero(server, response, status):
    server.append(response)
    assert api_balance("deepseek", "test-secret") == {"kind": "api", "status": status, "balances": []}


def test_usage_requires_https_and_a_bounded_json_object(server):
    headers = {"Authorization": "Bearer test-secret"}
    assert read_usage("http://api.deepseek.com/user/balance", headers) == ("unavailable", None)
    for payload in ([], {"data": "x" * 65536}):
        server.append(httpx.Response(200, json=payload))
        assert read_usage("https://api.deepseek.com/user/balance", headers) == ("unavailable", None)
