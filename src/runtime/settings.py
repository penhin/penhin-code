from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

from penhin_code.infrastructure.config import (
    ENV_FILE,
    get_active_provider,
    get_provider_model,
    load_config,
)
from penhin_code.runtime.models import model_context_window

from penhin import CircuitBreaker


logger = logging.getLogger("penhin_code.runtime.settings")
_environment_sources: dict[str, str] = {}


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return (
        default
        if value is None
        else value.strip().lower() not in {"0", "false", "no", "off"}
    )


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        logger.warning(f"[config] invalid {name}={value!r}; using {default}")
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        logger.warning(f"[config] invalid {name}={value!r}; using {default}")
        return default


def build_circuit_breaker() -> CircuitBreaker | None:
    if not _env_bool("CIRCUIT_BREAKER_ENABLED", True):
        return None
    return CircuitBreaker(
        failure_threshold=_env_int("CIRCUIT_BREAKER_FAILURE_THRESHOLD", 5),
        recovery_timeout=_env_float("CIRCUIT_BREAKER_RECOVERY_TIMEOUT", 30.0),
        success_threshold=_env_int("CIRCUIT_BREAKER_SUCCESS_THRESHOLD", 1),
    )


def build_compact_circuit_breaker() -> CircuitBreaker | None:
    if not _env_bool("COMPACT_CIRCUIT_BREAKER_ENABLED", True):
        return None
    return CircuitBreaker(
        failure_threshold=_env_int("COMPACT_CIRCUIT_BREAKER_FAILURE_THRESHOLD", 2),
        recovery_timeout=_env_float("COMPACT_CIRCUIT_BREAKER_RECOVERY_TIMEOUT", 60.0),
        success_threshold=_env_int("COMPACT_CIRCUIT_BREAKER_SUCCESS_THRESHOLD", 1),
    )


def configured_provider() -> str:
    return os.getenv("LLM_PROVIDER", "").strip().lower() or get_active_provider()


def configured_model(provider: str) -> str:
    return os.getenv("MODEL_ID", "").strip() or get_provider_model(provider)


def configured_context_window(provider: str, model: str) -> int:
    value = _env_int("PENHIN_CONTEXT_WINDOW", model_context_window(provider, model))
    if value <= 0:
        raise ValueError("PENHIN_CONTEXT_WINDOW must be positive")
    return value


def configured_provider_options(provider: str) -> dict:
    names = {
        "openai": "OPENAI_BASE_URL",
        "anthropic": "ANTHROPIC_BASE_URL",
        "deepseek": "DEEPSEEK_BASE_URL",
        "openai-codex": "PENHIN_OPENAI_CODEX_BASE_URL",
    }
    url = os.getenv(names.get(provider, ""), "")
    return {"base_url": url} if url else {}


def setting_source(name: str) -> str:
    if not os.getenv(name):
        if name == "LLM_PROVIDER":
            return "User config" if "active_provider" in load_config() else "Default"
        if name == "MODEL_ID" and get_provider_model(configured_provider()):
            return "User config"
        return "not set"
    return _environment_sources.get(name, "Process environment")


def mark_setting_source(name: str, source: str) -> None:
    _environment_sources[name] = source


def load_environment(workspace: Path | None = None) -> None:
    _environment_sources.clear()
    original_names = set(os.environ)
    for path, label in (
        (ENV_FILE, "User env"),
        ((workspace or Path.cwd()) / ".env", "Project env"),
    ):
        values = dotenv_values(path)
        load_dotenv(path, override=False)
        for name, value in values.items():
            if (
                name not in original_names
                and value is not None
                and name not in _environment_sources
            ):
                _environment_sources[name] = label
    for name in original_names:
        _environment_sources[name] = "Process environment"
