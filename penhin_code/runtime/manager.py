"""Application-owned model selection and construction."""
from __future__ import annotations
from penhin_code.auth.service import AuthService
from penhin_code.auth.providers import provider_auth_ids
from penhin_code.auth.storage import CredentialStoreUnavailable
from penhin_code.infrastructure.config import get_provider_thinking_level
from penhin_code.providers.models import validate_model
from penhin_code.providers.registry import create_provider
from .client import ModelClient
from dataclasses import dataclass
from penhin_code.auth.models import AuthenticationRequired
from .settings import (
    build_circuit_breaker, build_compact_circuit_breaker, configured_model, configured_provider,
    configured_compaction_reserve_tokens, configured_context_window,
    load_environment, mark_setting_source, setting_source,
)


@dataclass(frozen=True)
class RuntimeStatus:
    available: bool
    provider: str
    model: str
    auth_expires_at: int | None = None


class RuntimeManager:
    def __init__(self, auth: AuthService | None = None) -> None:
        self.auth = auth or AuthService()
        self._runtime: ModelClient | None = None

    def initialize(self, required: bool = True) -> None:
        load_environment()
        self._runtime = None
        try:
            self.switch_provider(configured_provider(), configured_model(configured_provider()))
        except (AuthenticationRequired, CredentialStoreUnavailable, ValueError):
            if required:
                raise

    def current(self) -> ModelClient:
        if self._runtime is None:
            raise AuthenticationRequired("No authenticated runtime is available. Use /login first.")
        return self._runtime

    def available(self) -> bool:
        return self._runtime is not None

    def switch_provider(self, provider: str, model: str) -> None:
        if provider not in provider_auth_ids():
            raise ValueError(f"Unsupported provider: {provider}")
        resolved = self.auth.resolve(provider)
        if resolved is None or not model:
            raise AuthenticationRequired(f"Missing credentials or model for {provider}. Use /login first.")
        validate_model(provider, model)
        window = configured_context_window(provider, model)
        self._runtime = ModelClient(
            provider=create_provider(provider, resolved), model=model, provider_id=provider,
            auth=self.auth, auth_expires_at=getattr(resolved.credential, "expires_at", None),
            thinking_level=get_provider_thinking_level(provider) or None,
            circuit_breaker=build_circuit_breaker(), compact_circuit_breaker=build_compact_circuit_breaker(),
            context_window=window, compaction_reserve_tokens=configured_compaction_reserve_tokens(window),
        )

    def set_model(self, model: str) -> None:
        current = self.current()
        validate_model(current.provider_id, model)
        current.model = model
        current.context_window = configured_context_window(current.provider_id, model)
        current.compaction_reserve_tokens = configured_compaction_reserve_tokens(current.context_window)
        current.continuation = None

    def set_thinking_level(self, level: str | None) -> None:
        self.current().thinking_level = level

    def resolve_auth(self, provider: str):
        return self.auth.resolve(provider)

    def status(self) -> RuntimeStatus:
        current = self._runtime
        return RuntimeStatus(available=current is not None,
            provider=current.provider_id if current else configured_provider(),
            model=current.model if current else configured_model(configured_provider()),
            auth_expires_at=current.auth_expires_at if current else None)

    def configured_provider(self) -> str:
        return self._runtime.provider_id if self._runtime else configured_provider()

    setting_source = staticmethod(setting_source)
    mark_setting_source = staticmethod(mark_setting_source)
    load_environment = staticmethod(load_environment)


# The CLI application has one manager. Core execution always receives a client explicitly.
runtime_manager = RuntimeManager()
