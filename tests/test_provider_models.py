import pytest
from penhin import ModelClient
from penhin.auth import AuthService, InMemoryCredentialStore
from penhin.models import model_profiles
from penhin_code.runtime import manager as runtime
from penhin_code.runtime.models import (
    model_options,
    parse_model_reference,
    validate_model,
)
from penhin_code.runtime.settings import configured_context_window


def test_model_choices_come_from_the_core():
    for provider in ("anthropic", "openai", "gemini", "deepseek"):
        assert {item.id for item in model_options(provider)} == {
            item.model for item in model_profiles(provider)
        }
    validate_model("openai", "custom-model")
    assert parse_model_reference("deepseek/deepseek-v4-pro:max", "openai") == (
        "deepseek",
        "deepseek-v4-pro",
        "max",
    )


def test_context_window_override(monkeypatch):
    monkeypatch.setenv("PENHIN_CONTEXT_WINDOW", "64000")
    assert configured_context_window("openai", "custom") == 64000


@pytest.mark.parametrize("required", [False, True])
def test_start_without_credentials(monkeypatch, required):
    manager = runtime.RuntimeManager(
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
    manager = runtime.RuntimeManager(auth)
    monkeypatch.setattr("penhin.models.client.create_provider", create)
    manager.switch_provider("openai", "custom")
    assert isinstance(manager.current(), ModelClient)
    manager.switch_provider("openai", "another")
    assert transports[0].closed and not transports[1].closed
    manager.close()
    assert transports[1].closed


def test_custom_transport_options_are_owned_by_core_client(monkeypatch):
    from penhin_code.runtime.settings import configured_provider_options

    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://gateway.example/v1")
    assert configured_provider_options("deepseek") == {
        "base_url": "https://gateway.example/v1"
    }
