"""Read the active account without running a model or refreshing its login."""

import os
from types import SimpleNamespace

import httpx
import pytest
from penhin import AuthService, ModelClient, providers
from penhin.auth import OAuthCredential

from penhin_code import auth, models


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(models, "_environment_sources", {})
    monkeypatch.setattr(models, "ENV_FILE", tmp_path / "user.env")
    service = AuthService()
    monkeypatch.setattr(auth, "credential_store", lambda: service.store)
    monkeypatch.setattr(ModelClient, "connect", lambda *a, **kw: pytest.fail("opened a model"))
    monkeypatch.setattr(AuthService, "resolve", lambda *a: pytest.fail("used refreshable authentication"))
    return service


@pytest.mark.parametrize("workspace", [False, True])
def test_usage_selects_the_same_account_as_chat(tmp_path, account, monkeypatch, workspace):
    from penhin_code.account_usage import account_usage

    account.save_api_key("deepseek", "fake-personal")
    project = tmp_path / ".env"
    project.write_text("DEEPSEEK_BASE_URL=https://api.deepseek.com/v1\nDEEPSEEK_API_KEY=fake-project\n")
    models.load_environment(tmp_path, include_project=workspace)
    project.unlink()  # Use the selected settings, never re-parse a different file.
    calls = []

    def respond(request):
        calls.append(request.url.path)
        expected = "fake-project" if workspace else "fake-personal"
        assert request.headers["Authorization"] == f"Bearer {expected}"
        return httpx.Response(200, json={"balance_infos": [{"currency": "USD", "total_balance": "0.0001"}]})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    assert account_usage("deepseek") == {
        "provider": "deepseek", "kind": "api", "status": "ok",
        "balances": [{"currency": "USD", "amount": "0.0001"}],
    }
    assert calls == ["/user/balance"]


def test_expired_subscription_is_read_only_and_unsupported_is_distinct(tmp_path, account, monkeypatch):
    from penhin_code.account_usage import account_usage

    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("unexpected request"))
    models.load_environment(tmp_path)
    account.save("openai-codex", OAuthCredential("fake-token", "fake-refresh", 0, "fake-account"))
    result = account_usage("openai-codex")
    assert result == {
        "kind": "subscription", "provider": "openai-codex", "status": "unauthorized",
        "plan": None, "windows": [], "credits": None, "unlimited": False,
    }
    assert account_usage("openai") == {"kind": "api", "provider": "openai", "status": "unconfigured"}
    account.save_api_key("openai", "fake-personal")
    assert account_usage("openai") == {
        "kind": "api", "provider": "openai", "status": "unsupported", "custom": False,
    }


def test_public_query_owns_the_protocol_and_failure_does_not_retry_with_legacy_http(tmp_path, account, monkeypatch):
    from penhin_code.account_usage import account_usage

    account.save_api_key("deepseek", "fake-personal")
    endpoint = "https://example.invalid/"
    monkeypatch.setenv("DEEPSEEK_BASE_URL", endpoint)
    models.load_environment(tmp_path)
    seen = []

    def query(resolved, *, base_url):
        seen.append((resolved.provider, base_url))
        raise OSError("offline")

    monkeypatch.setattr(providers, "query_account_usage", query, raising=False)
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("retried in the host"))
    assert account_usage("deepseek") == {"kind": "api", "provider": "deepseek", "status": "unavailable"}
    assert seen == [("deepseek", endpoint)]


def test_usage_listener_only_needs_the_public_model_interface():
    from penhin_code.account_usage import watch_subscription

    callbacks, events = [], []
    watch_subscription(SimpleNamespace(watch_account_usage=callbacks.append), events.append)
    callbacks[0](SimpleNamespace(
        provider="anthropic", status="ok", credits=None, unlimited=False, plan=None,
        windows=[SimpleNamespace(minutes=300, used_percent=12.5, resets_at=None)],
    ))
    assert events == [{
        "kind": "subscription", "provider": "anthropic", "status": "ok", "credits": None,
        "unlimited": False, "plan": None, "windows": [{"minutes": 300, "used": 12.5, "resets_at": None}],
    }]
