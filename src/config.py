"""User preferences and their persistent locations."""

import json
import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Lock
from typing import Any

from penhin_code.atomic_io import atomic_write_text


CONFIG_DIR = Path.home() / ".penhin"
CONFIG_FILE = CONFIG_DIR / "config.json"
ENV_FILE = CONFIG_DIR / ".env"
LANGUAGES = {"en": "English", "zh": "简体中文"}
DEFAULT_CONFIG = {"permission_mode": "default", "language": "en"}
PACKAGE_NAME = "penhin-code"
# Windows cannot replace an open file while the terminal reads preferences.
_config_io = Lock()


def get_version() -> str:
    override = os.getenv("PENHIN_VERSION", "").strip()
    if override:
        return override
    try:
        installed = version(PACKAGE_NAME)
        return installed or "dev"
    except PackageNotFoundError:
        return "dev"


def load_config() -> dict[str, Any]:
    try:
        with _config_io:
            text = CONFIG_FILE.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)

    config = dict(DEFAULT_CONFIG)
    if isinstance(data, dict):
        config.update(data)
    return config


def save_config(config: dict[str, Any]) -> None:
    text = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    with _config_io:
        atomic_write_text(CONFIG_FILE, text, mode=0o600)


def get_permission_mode() -> str:
    return str(load_config().get("permission_mode", DEFAULT_CONFIG["permission_mode"]))


def set_permission_mode(mode: str) -> None:
    config = load_config()
    config["permission_mode"] = mode
    save_config(config)


def get_language() -> str:
    language = load_config().get("language")
    return language if isinstance(language, str) and language in LANGUAGES else DEFAULT_CONFIG["language"]


def set_language(language: str) -> None:
    if language not in LANGUAGES:
        raise ValueError(f"Supported languages: {', '.join(LANGUAGES)}")
    config = load_config()
    config["language"] = language
    save_config(config)


def get_credential_backend() -> str:
    return str(load_config().get("credential_backend", "keyring"))


def set_credential_backend(backend: str) -> None:
    if backend not in {"keyring", "file"}:
        raise ValueError(f"unsupported credential backend: {backend}")
    config = load_config()
    config["credential_backend"] = backend
    save_config(config)


def get_provider_model(provider: str) -> str:
    models = load_config().get("provider_models", {})
    return str(models.get(provider, "")) if isinstance(models, dict) else ""


def set_provider_model(provider: str, model: str) -> None:
    config = load_config()
    models = config.get("provider_models", {})
    if not isinstance(models, dict):
        models = {}
    config["provider_models"] = {**models, provider: model}
    save_config(config)


def get_provider_thinking_level(provider: str) -> str:
    levels = load_config().get("provider_thinking_levels", {})
    return str(levels.get(provider, "")) if isinstance(levels, dict) else ""


def set_provider_thinking_level(provider: str, level: str) -> None:
    config = load_config()
    levels = config.get("provider_thinking_levels", {})
    if not isinstance(levels, dict):
        levels = {}
    config["provider_thinking_levels"] = {**levels, provider: level}
    save_config(config)


def get_active_provider() -> str:
    return str(load_config().get("active_provider", "anthropic"))


def set_active_provider(provider: str) -> None:
    config = load_config()
    config["active_provider"] = provider
    save_config(config)


def set_model_selection(provider: str, model: str, thinking_level: str | None) -> None:
    """Persist one complete model selection with a single atomic file write."""
    config = load_config()
    models = config.get("provider_models", {})
    levels = config.get("provider_thinking_levels", {})
    config["active_provider"] = provider
    config["provider_models"] = {
        **(models if isinstance(models, dict) else {}), provider: model,
    }
    config["provider_thinking_levels"] = {
        **(levels if isinstance(levels, dict) else {}), provider: thinking_level or "",
    }
    save_config(config)


EDITOR_DEFAULTS = {"opening": True, "spelling": False, "suggestions": False, "reminders": False}


def editor_options() -> dict[str, bool]:
    values = load_config().get("editor")
    if not isinstance(values, dict):
        return EDITOR_DEFAULTS.copy()
    return {key: values.get(key, default) is True for key, default in EDITOR_DEFAULTS.items()}


def set_editor_option(key: str, enabled: bool) -> None:
    if key not in EDITOR_DEFAULTS:
        raise ValueError(key)
    save_config({**load_config(), "editor": {**editor_options(), key: enabled}})
