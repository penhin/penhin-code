"""Application-owned model selection and construction."""

from __future__ import annotations
from penhin import AuthService, AuthenticationRequired, ModelClient
from penhin_code.auth import auth_service
from penhin.auth import provider_auth_ids, CredentialStoreUnavailable
from penhin_code.infrastructure.config import get_provider_thinking_level, set_model_selection
from penhin_code.runtime.models import validate_model
from dataclasses import dataclass
from .settings import (
    build_circuit_breaker,
    build_compact_circuit_breaker,
    configured_model,
    configured_provider,
    configured_context_window,
    configured_provider_options,
    load_environment,
    mark_setting_source,
    setting_source,
)


@dataclass(frozen=True)
class RuntimeStatus:
    available: bool
    provider: str
    model: str
    auth_expires_at: int | None = None


class RuntimeCleanupError(RuntimeError):
    """The new selection is active, but closing the previous connection failed."""


_CONFIGURED_THINKING = object()


class RuntimeManager:
    def __init__(self, auth: AuthService | None = None) -> None:
        self.auth = auth
        self._runtime: ModelClient | None = None

    def initialize(self, required: bool = True) -> None:
        load_environment()
        try:
            self.switch_provider(
                configured_provider(), configured_model(configured_provider())
            )
        except (AuthenticationRequired, CredentialStoreUnavailable, ValueError):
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
                raise RuntimeCleanupError(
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

    def status(self) -> RuntimeStatus:
        current = self._runtime
        return RuntimeStatus(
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


# The CLI application has one manager. Core execution always receives a client explicitly.
runtime_manager = RuntimeManager()
