import pytest

from penhin_code.auth import ApiKeyCredential, ResolvedAuth
from penhin_code.providers.models import model_context_window, model_options, parse_model_reference, validate_model
from penhin_code.runtime import manager as runtime
from penhin_code.providers.registry import create_provider as build_provider
from penhin_code.runtime.settings import configured_compaction_reserve_tokens, configured_context_window


@pytest.mark.parametrize(("provider", "model"), [
    ("anthropic", "claude-sonnet-5"),
    ("openai", "gpt-5.6"),
    ("openai", "o3-mini"),
    ("gemini", "gemini-3.5-flash"),
    ("deepseek", "deepseek-v4-pro"),
])
def test_validate_model_accepts_native_provider_models(monkeypatch, provider: str, model: str) -> None:
    monkeypatch.delenv("PENHIN_SKIP_MODEL_COMPATIBILITY_CHECK", raising=False)
    validate_model(provider, model)


def test_validate_model_rejects_an_incompatible_native_model(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="not compatible"):
        validate_model("openai", "claude-sonnet-5")


def test_validate_model_allows_a_custom_openai_gateway(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://gateway.example/v1")
    validate_model("openai", "custom-model")


@pytest.mark.parametrize("provider", ["anthropic", "openai", "openai-codex", "gemini", "deepseek"])
def test_model_catalog_contains_only_compatible_unique_models(monkeypatch, provider: str) -> None:
    monkeypatch.delenv("PENHIN_SKIP_MODEL_COMPATIBILITY_CHECK", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    options = model_options(provider)
    assert len(options) >= (2 if provider == "deepseek" else 5)
    assert len({item.id for item in options}) == len(options)
    for item in options:
        validate_model(provider, item.id)


def test_context_windows_have_provider_specific_fallbacks() -> None:
    assert model_context_window("anthropic", "custom") == 200_000
    assert model_context_window("gemini", "custom") == 1_048_576
    assert model_context_window("deepseek", "custom") == 128_000


def test_context_window_and_reserve_can_be_overridden(monkeypatch) -> None:
    monkeypatch.setenv("PENHIN_CONTEXT_WINDOW", "64000")
    monkeypatch.setenv("PENHIN_COMPACTION_RESERVE_TOKENS", "8000")

    window = configured_context_window("openai", "custom")

    assert window == 64_000
    assert configured_compaction_reserve_tokens(window) == 8_000


def test_parse_pi_style_model_reference_with_thinking_level() -> None:
    assert parse_model_reference("deepseek/deepseek-v4-pro:max", "anthropic") == (
        "deepseek", "deepseek-v4-pro", "max",
    )
    assert parse_model_reference("deepseek-v4-flash", "deepseek") == (
        "deepseek", "deepseek-v4-flash", None,
    )


def test_parse_model_reference_rejects_unsupported_thinking_level() -> None:
    with pytest.raises(ValueError, match="not supported"):
        parse_model_reference("deepseek/deepseek-v4-pro:medium", "anthropic")


def test_build_provider_selects_openai(monkeypatch) -> None:
    expected = object()
    resolved = ResolvedAuth("openai", ApiKeyCredential(key="test-key"), "test")
    from unittest.mock import patch
    with patch("penhin_code.providers.openai.OpenAIProvider", return_value=expected):
        assert build_provider("openai", resolved) is expected


def test_build_provider_selects_deepseek() -> None:
    expected = object()
    resolved = ResolvedAuth("deepseek", ApiKeyCredential(key="test-key"), "test")
    from unittest.mock import patch
    with patch("penhin_code.providers.deepseek.DeepSeekProvider", return_value=expected) as provider:
        assert build_provider("deepseek", resolved) is expected
    provider.assert_called_once_with(api_key="test-key", base_url="https://api.deepseek.com")


def test_optional_runtime_start_allows_login_without_credentials(monkeypatch) -> None:
    manager = runtime.RuntimeManager()
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "anthropic")
    monkeypatch.setattr(manager.auth, "resolve", lambda _provider: None)
    manager.initialize(required=False)
    assert not manager.available()


def test_required_runtime_start_rejects_missing_credentials(monkeypatch) -> None:
    manager = runtime.RuntimeManager()
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "anthropic")
    monkeypatch.setattr(manager.auth, "resolve", lambda _provider: None)
    with pytest.raises(runtime.AuthenticationRequired):
        manager.initialize(required=True)
