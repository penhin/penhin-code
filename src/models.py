"""Model choices, environment settings, and application client lifecycle."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, load_dotenv
from penhin import AuthService, AuthenticationRequired, CircuitBreaker, ModelClient
from penhin.auth import CredentialStoreUnavailable, provider_auth_ids
from penhin.auth.oauth import OAuthError
from penhin.models import LLMRequest, LLMResponse, LLMUsage, model_profiles

from penhin_code.auth import auth_service
from penhin_code.config import (
    ENV_FILE,
    get_active_provider,
    get_provider_model,
    get_provider_thinking_level,
    load_config,
    set_model_selection,
)


@dataclass(frozen=True)
class ModelOption:
    id: str
    name: str
    thinking_levels: tuple[str, ...] = ()
    context_window: int | None = None


# Capability data is maintained by Penhin; this module only shapes CLI choices.
MODEL_CATALOG = {
    provider: tuple(
        ModelOption(
            profile.model,
            profile.model,
            profile.thinking_levels,
            profile.context_window,
        )
        for profile in model_profiles(provider)
    )
    for provider in provider_auth_ids()
}


def model_options(provider: str) -> tuple[ModelOption, ...]:
    return MODEL_CATALOG.get(provider, ())


def model_option(provider: str, model: str) -> ModelOption | None:
    return next((item for item in model_options(provider) if item.id == model), None)


def model_context_window(provider: str, model: str) -> int:
    option = model_option(provider, model)
    if option is not None and option.context_window is not None:
        return option.context_window
    return 128_000


def model_thinking_levels(provider: str, model: str) -> tuple[str, ...]:
    option = model_option(provider, model)
    return option.thinking_levels if option is not None else ()


class ReviewProvider:
    """One independent, non-streaming decision on the session's transport."""

    retry_errors = ()  # A failed review yields to the user immediately.

    def __init__(self, parent: ModelClient):
        self.parent = parent
        self.usage: LLMUsage | None = None
        self.requested = False

    def client(self) -> ModelClient:
        profile = self.parent.profile
        level = self.parent.thinking_level
        if profile:
            levels = profile.thinking_levels
            current = level or profile.default_thinking_level
            if "low" in levels and current in levels and levels.index(current) > levels.index("low"):
                level = "low"
        return ModelClient(
            self, self.parent.model, provider_id=self.parent.provider_id,
            thinking_level=level, retry_delays=(), request_options=self.parent.request_options,
        )

    def create_message(self, request: LLMRequest) -> LLMResponse:
        # Penhin 0.1.2 has no per-call effort/usage hook on generate_text.
        # Borrow under its lease so refresh, lifetime and ownership stay with the parent.
        with self.parent._borrow_provider() as provider:
            self.requested = True
            response = provider.create_message(request)
            self.usage = response.usage
            return response


def parse_model_reference(
    reference: str, current_provider: str
) -> tuple[str, str, str | None]:
    """Resolve Pi-style ``provider/model:thinking`` model references."""
    value = reference.strip()
    if not value:
        raise ValueError("model reference cannot be empty")

    def resolve(candidate: str) -> tuple[str, str] | None:
        if "/" in candidate:
            provider, model = candidate.split("/", 1)
            return (
                (provider, model) if model_option(provider, model) is not None else None
            )
        current = model_option(current_provider, candidate)
        if current is not None:
            return current_provider, current.id
        matches = [
            (provider, item.id)
            for provider, options in MODEL_CATALOG.items()
            for item in options
            if item.id == candidate
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous model {candidate!r}; use provider/model")
        return None

    exact = resolve(value)
    if exact is not None:
        return exact[0], exact[1], None

    base, separator, level = value.rpartition(":")
    resolved = resolve(base) if separator else None
    if resolved is None:
        raise ValueError(f"Unknown model: {value}")
    levels = model_thinking_levels(*resolved)
    if level not in levels:
        choices = ", ".join(levels) or "none"
        raise ValueError(
            f"Thinking level {level!r} is not supported by {resolved[0]}/{resolved[1]}; choose {choices}"
        )
    return resolved[0], resolved[1], level


def supports_custom_model(provider: str) -> bool:
    return provider in provider_auth_ids()


def validate_model(provider: str, model: str) -> None:
    if provider not in provider_auth_ids() or not model.strip():
        raise ValueError("Choose a supported provider and a nonempty model ID")


logger = logging.getLogger(__name__)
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


@dataclass(frozen=True)
class ModelStatus:
    available: bool
    provider: str
    model: str
    auth_expires_at: int | None = None


class ModelCleanupError(RuntimeError):
    """The new selection is active, but closing the previous connection failed."""


_CONFIGURED_THINKING = object()


class ModelManager:
    def __init__(self, auth: AuthService | None = None) -> None:
        self.auth = auth
        self._runtime: ModelClient | None = None

    def initialize(self, required: bool = True) -> None:
        load_environment()
        try:
            self.switch_provider(
                configured_provider(), configured_model(configured_provider())
            )
        except (AuthenticationRequired, CredentialStoreUnavailable, OAuthError, ValueError):
            if required:
                raise

    def current(self) -> ModelClient:
        if self._runtime is None:
            raise AuthenticationRequired(
                "No authenticated runtime is available. Use /login first."
            )
        return self._runtime

    def available(self) -> bool:
        return self._runtime is not None

    def switch_provider(
        self,
        provider: str,
        model: str,
        *,
        thinking_level: str | None | object = _CONFIGURED_THINKING,
        persist: bool = False,
    ) -> None:
        """Construct before switching; callers serialize this with model execution."""
        if provider not in provider_auth_ids():
            raise ValueError(f"Unsupported provider: {provider}")
        auth = self.auth if self.auth is not None else auth_service()
        if not model:
            raise AuthenticationRequired(
                f"Missing credentials or model for {provider}. Use /login first."
            )
        validate_model(provider, model)
        window = configured_context_window(provider, model)
        level = (
            get_provider_thinking_level(provider) or None
            if thinking_level is _CONFIGURED_THINKING
            else thinking_level
        )
        replacement = ModelClient.connect(
            provider,
            model,
            auth=auth,
            provider_options=configured_provider_options(provider),
            thinking_level=level,
            circuit_breaker=build_circuit_breaker(),
            compact_circuit_breaker=build_compact_circuit_breaker(),
            context_window=window,
        )

        try:
            if persist:
                set_model_selection(provider, model, level)
        except BaseException as failure:
            try:
                replacement.close()
            except BaseException as cleanup:
                raise BaseExceptionGroup(
                    "Saving the model selection and closing its unused connection failed",
                    [failure, cleanup],
                ) from None
            raise
        previous = self._runtime
        self._runtime = replacement
        if previous is not None:
            try:
                previous.close()
            except Exception as error:
                raise ModelCleanupError(
                    f"Switched to {provider}/{model}; previous connection cleanup failed: {error}"
                ) from error

    def close(self):
        previous, self._runtime = self._runtime, None
        if previous is not None:
            previous.close()

    def set_model(self, model: str) -> None:
        current = self.current()
        self.switch_provider(
            current.provider_id, model, thinking_level=current.thinking_level,
        )

    def set_thinking_level(self, level: str | None) -> None:
        current = self.current()
        self.switch_provider(current.provider_id, current.model, thinking_level=level)

    def status(self) -> ModelStatus:
        current = self._runtime
        return ModelStatus(
            available=current is not None,
            provider=current.provider_id if current else configured_provider(),
            model=current.model if current else configured_model(configured_provider()),
            auth_expires_at=current.auth_expires_at if current else None,
        )

    def configured_provider(self) -> str:
        return self._runtime.provider_id if self._runtime else configured_provider()

    setting_source = staticmethod(setting_source)
    mark_setting_source = staticmethod(mark_setting_source)
    load_environment = staticmethod(load_environment)
