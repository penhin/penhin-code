import pytest
from types import SimpleNamespace
from penhin import ModelClient
from penhin.auth import AuthService, InMemoryCredentialStore, provider_auth_ids
from penhin.auth.oauth import OAuthError
from penhin.models import model_profiles
from penhin_code import models as runtime
from penhin_code.models import (
    parse_model_reference,
    validate_model,
)
from penhin_code.models import configured_context_window


def test_model_choices_come_from_the_core():
    for provider in provider_auth_ids():
        for profile in model_profiles(provider):
            for level in profile.thinking_levels:
                assert parse_model_reference(f"{provider}/{profile.model}:{level}", provider) == (
                    provider, profile.model, level,
                )
    validate_model("openai", "custom-model")
    assert parse_model_reference("deepseek/deepseek-v4-pro:max", "openai") == (
        "deepseek",
        "deepseek-v4-pro",
        "max",
    )


def test_thinking_choice_uses_only_the_levels_offered_for_this_model(monkeypatch):
    monkeypatch.setattr(runtime, "get_provider_thinking_level", lambda provider: "medium")
    choose = runtime.effective_thinking_level
    assert choose("openai", ("medium", "high"), "high") == "high"
    assert choose("openai", ("medium", "high")) == "medium"
    assert choose("openai", ("low", "high")) == "high"
    assert choose("openai", ("low", "max")) == "low"
    assert choose("openai", ()) is None
    with pytest.raises(ValueError, match="medium"):
        choose("openai", (), "medium")


def test_codex_catalog_excludes_api_only_models():
    assert parse_model_reference("openai/gpt-5.5", "openai-codex") == ("openai", "gpt-5.5", None)
    with pytest.raises(ValueError, match="Unknown model"):
        parse_model_reference("openai-codex/gpt-5.5", "openai-codex")


def test_context_window_override(monkeypatch):
    monkeypatch.setenv("PENHIN_CONTEXT_WINDOW", "64000")
    assert configured_context_window() == 64000
    monkeypatch.setenv("PENHIN_CONTEXT_WINDOW", "0")
    with pytest.raises(ValueError, match="must be positive"):
        configured_context_window()


@pytest.mark.parametrize("override", [None, "invalid"])
def test_context_window_uses_the_client_default_without_an_override(monkeypatch, override):
    if override is None:
        monkeypatch.delenv("PENHIN_CONTEXT_WINDOW", raising=False)
    else:
        monkeypatch.setenv("PENHIN_CONTEXT_WINDOW", override)
    assert configured_context_window() is None


@pytest.mark.parametrize("required", [False, True])
def test_start_without_credentials(monkeypatch, required):
    manager = runtime.ModelManager(
        AuthService(InMemoryCredentialStore(), environment={})
    )
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "openai")
    if required:
        with pytest.raises(runtime.AuthenticationRequired):
            manager.initialize(required=True)
    else:
        manager.initialize(required=False)
    assert not manager.available()


def test_refresh_failure_allows_interactive_login_but_required_auth_still_fails(monkeypatch):
    auth = AuthService(InMemoryCredentialStore(), environment={})

    def failed_refresh(provider):
        raise OAuthError("OAuth token request failed with HTTP 401")

    monkeypatch.setattr(auth, "resolve", failed_refresh)
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "openai-codex")
    monkeypatch.setattr(runtime, "configured_model", lambda provider: model_profiles(provider)[0].model)
    manager = runtime.ModelManager(auth)
    manager.initialize(required=False)
    assert not manager.available()
    with pytest.raises(OAuthError, match="401"):
        manager.initialize(required=True)


def test_manager_creates_core_clients_and_closes_replaced_transport(monkeypatch):
    class Transport:
        def __init__(self):
            self.closed = False
            self.client = self

        def close(self):
            self.closed = True

    transports = []

    def create(*args, **kwargs):
        transport = Transport()
        transports.append(transport)
        return transport

    auth = AuthService(
        InMemoryCredentialStore(), environment={"OPENAI_API_KEY": "offline-key"}
    )
    manager = runtime.ModelManager(auth)
    monkeypatch.setattr("penhin.models.client.create_provider", create)
    manager.switch_provider("openai", "custom")
    assert isinstance(manager.current(), ModelClient)
    manager.switch_provider("openai", "another")
    assert transports[0].closed and not transports[1].closed
    manager.close()
    assert transports[1].closed


def test_custom_transport_options_are_owned_by_core_client(monkeypatch):
    from penhin_code.models import configured_provider_options

    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://gateway.example/v1")
    assert configured_provider_options("deepseek") == {
        "base_url": "https://gateway.example/v1"
    }


def test_failed_selection_preserves_live_connection_and_config(monkeypatch):
    manager = runtime.ModelManager()
    previous = SimpleNamespace(provider_id="openai", model="old", thinking_level=None)
    manager._runtime = previous
    saved = []
    monkeypatch.setattr(runtime, "auth_service", lambda: object())
    monkeypatch.setattr(runtime, "set_model_selection", lambda *args: saved.append(args))

    def fail(*args, **kwargs):
        raise ValueError("invalid model options")

    monkeypatch.setattr(ModelClient, "connect", fail)
    with pytest.raises(ValueError, match="invalid model options"):
        manager.switch_provider("openai", "new", thinking_level="high", persist=True)
    assert manager.current() is previous
    assert saved == []


def test_model_and_thinking_changes_replace_client_without_mutating_old_one(monkeypatch):
    manager = runtime.ModelManager()
    connections = []
    monkeypatch.setattr(runtime, "auth_service", lambda: object())

    def connect(provider, model, **kwargs):
        client = SimpleNamespace(
            provider_id=provider, model=model, thinking_level=kwargs["thinking_level"],
            closed=0, continuation={"turn": model},
        )
        def close():
            client.closed += 1
        client.close = close
        connections.append(client)
        return client

    monkeypatch.setattr(ModelClient, "connect", connect)
    manager.switch_provider("openai", "old", thinking_level=None)
    manager.set_model("new")
    manager.set_thinking_level("high")
    assert [(item.model, item.thinking_level) for item in connections] == [
        ("old", None), ("new", None), ("new", "high"),
    ]
    assert [item.closed for item in connections] == [1, 1, 0]
    assert connections[0].continuation == {"turn": "old"}
    manager.close()
    manager.close()
    assert connections[-1].closed == 1


def test_persistence_failure_closes_unused_replacement(monkeypatch):
    manager = runtime.ModelManager()
    previous = SimpleNamespace(model="old")
    manager._runtime = previous
    closed = []
    replacement = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(runtime, "auth_service", lambda: object())
    monkeypatch.setattr(ModelClient, "connect", lambda *args, **kwargs: replacement)

    def fail(*args):
        raise OSError("read-only config")

    monkeypatch.setattr(runtime, "set_model_selection", fail)
    with pytest.raises(OSError, match="read-only config"):
        manager.switch_provider("openai", "new", persist=True)
    assert manager.current() is previous
    assert closed == [True]


def test_cleanup_failure_keeps_new_persisted_selection(monkeypatch):
    manager = runtime.ModelManager()
    calls = []

    def close():
        calls.append("close old")
        raise OSError("transport close")

    manager._runtime = SimpleNamespace(close=close)
    replacement = SimpleNamespace(close=lambda: calls.append("close new"))
    monkeypatch.setattr(runtime, "auth_service", lambda: object())
    monkeypatch.setattr(ModelClient, "connect", lambda *args, **kwargs: replacement)
    monkeypatch.setattr(runtime, "set_model_selection", lambda *args: calls.append(args))
    with pytest.raises(runtime.ModelCleanupError, match="Switched to openai/new"):
        manager.switch_provider("openai", "new", thinking_level=None, persist=True)
    assert manager.current() is replacement
    assert calls == [("openai", "new", None), "close old"]
    manager.close()
    assert calls.count("close old") == 1
