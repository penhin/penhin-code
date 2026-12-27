"""Model choices, environment settings, and application client lifecycle."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from dotenv import dotenv_values, load_dotenv
from penhin import AuthService, AuthenticationRequired, CircuitBreaker, ModelClient, TextGenerationError
from penhin.auth import CredentialStoreUnavailable, provider_auth_ids, provider_key_name
from penhin.auth.oauth import OAuthError
from penhin.models import LLMRequest, LLMResponse, LLMUsage, ModelProfile, model_profile

from penhin_code.auth import auth_service
from penhin_code.config import (
    ENV_FILE,
    get_active_provider,
    get_provider_model,
    get_provider_thinking_level,
    load_config,
    set_model_selection,
)


def model_thinking_levels(provider: str, model: str) -> tuple[str, ...]:
    profile = model_profile(provider, model)
    return profile.thinking_levels if profile else ()


def effective_thinking_level(
    provider: str, levels: tuple[str, ...], requested: str | None = None,
) -> str | None:
    """Resolve an explicit choice or the saved preference against the offered levels."""
    if requested:
        if requested not in levels:
            raise ValueError(f"Unsupported thinking level: {requested!r}")
        return requested
    if not levels:
        return None
    saved = get_provider_thinking_level(provider)
    if saved in levels:
        return saved
    return "high" if "high" in levels else levels[0]


def review_thinking_level(model: ModelClient) -> str | None:
    profile = model.profile
    if profile is None:
        return model.thinking_level
    if hasattr(profile, "minimum_thinking_level"):
        return profile.minimum_thinking_level or model.thinking_level
    # Penhin 0.1.2 lists effort levels in ascending order after any special mode.
    return next((level for level in profile.thinking_levels if level != "between_tools"), model.thinking_level)


def legacy_review_text(
    model: ModelClient, *, system: str, prompt: str, max_tokens: int, thinking_level: str | None,
) -> tuple[str | None, LLMUsage | None]:
    """Only for Penhin 0.1.2, which cannot return usage from generate_text."""
    class Meter:
        retry_errors = ()
        usage: LLMUsage | None = None

        def create_message(self, request: LLMRequest) -> LLMResponse:
            response = provider.create_message(request)
            self.usage = response.usage
            return response

    with model._borrow_provider() as provider:
        meter = Meter()
        client = ModelClient(
            meter, model.model, provider_id=model.provider_id, thinking_level=thinking_level,
            retry_delays=(), request_options=model.request_options,
        )
        try:
            text = client.generate_text(system=system, prompt=prompt, max_tokens=max_tokens)
        except ValueError:
            # The transport can return usage even when text validation fails.
            text = None
        return text, meter.usage


def parse_model_reference(
    reference: str, current_provider: str
) -> tuple[str, str, str | None]:
    """Resolve Pi-style ``provider/model:thinking`` model references."""
    value = reference.strip()
    if not value:
        raise ValueError("model reference cannot be empty")

    def resolve(candidate: str) -> ModelProfile | None:
        if "/" in candidate:
            return model_profile(*candidate.split("/", 1))
        current = model_profile(current_provider, candidate)
        if current is not None:
            return current
        matches = [
            profile for provider in provider_auth_ids()
            if (profile := model_profile(provider, candidate)) is not None
        ]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous model {candidate!r}; use provider/model")
        return matches[0] if matches else None

    exact = resolve(value)
    if exact is not None:
        return exact.provider, exact.model, None

    base, separator, level = value.rpartition(":")
    resolved = resolve(base) if separator else None
    if resolved is None:
        raise ValueError(f"Unknown model: {value}")
    resolved.validate_thinking(level)
    return resolved.provider, resolved.model, level


def supports_custom_model(provider: str) -> bool:
    return provider in provider_auth_ids()


def validate_model(provider: str, model: str) -> None:
    if provider not in provider_auth_ids() or not model.strip():
        raise ValueError("Choose a supported provider and a nonempty model ID")


logger = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class _Source:
    label: str
    fingerprint: int
    literal: bool = False
    endpoint: str = ""


_environment_lock = RLock()
_environment_sources: dict[str, _Source] = {}
_BASE_URL_KEYS = {
    "openai": "OPENAI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
    "deepseek": "DEEPSEEK_BASE_URL",
    "openai-codex": "PENHIN_OPENAI_CODEX_BASE_URL",
}


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return (
        default
        if value is None
        else value.strip().lower() not in {"0", "false", "no", "off"}
    )


def _env_number(name, parse, default, used):
    value = os.getenv(name)
    if value is None:
        return default
    try:
        number = parse(value)
    except ValueError:
        fallback = "model default" if default is None else default
        logger.warning("[config] invalid %s (%s), using %s", name, setting_source(name), fallback)
        return default
    if used is not None:
        used.add(name)
    return number


def _breaker(prefix, failures, timeout, used):
    if used is not None:
        used.add(prefix + "ENABLED")
    if not _env_bool(prefix + "ENABLED", True):
        return None
    return CircuitBreaker(
        failure_threshold=_env_number(prefix + "FAILURE_THRESHOLD", int, failures, used),
        recovery_timeout=_env_number(prefix + "RECOVERY_TIMEOUT", float, timeout, used),
        success_threshold=_env_number(prefix + "SUCCESS_THRESHOLD", int, 1, used),
    )


def build_circuit_breaker(used: set[str] | None = None) -> CircuitBreaker | None:
    return _breaker("CIRCUIT_BREAKER_", 5, 30.0, used)


def build_compact_circuit_breaker(used: set[str] | None = None) -> CircuitBreaker | None:
    return _breaker("COMPACT_CIRCUIT_BREAKER_", 2, 60.0, used)


def configured_provider() -> str:
    return os.getenv("LLM_PROVIDER", "").strip().lower() or get_active_provider()


def configured_model(provider: str) -> str:
    return os.getenv("MODEL_ID", "").strip() or get_provider_model(provider)


def configured_context_window(used: set[str] | None = None) -> int | None:
    value = _env_number("PENHIN_CONTEXT_WINDOW", int, None, used)
    if value is not None and value <= 0:
        raise ValueError("PENHIN_CONTEXT_WINDOW must be positive")
    return value


def provider_base_url_key(provider: str) -> str | None:
    """Environment key for the provider's endpoint, if it can be overridden."""
    return _BASE_URL_KEYS.get(provider)


def configured_provider_options(provider: str) -> dict:
    key = provider_base_url_key(provider)
    if not key:
        return {}
    source = _environment_sources.get(key)
    url = source.endpoint if source and source.endpoint else os.getenv(key)
    return {"base_url": url} if url else {}


def setting_source(name: str) -> str:
    value = os.getenv(name)
    source = _environment_sources.get(name)
    if source and source.endpoint:
        return source.label
    if not value:
        if name == "LLM_PROVIDER":
            return "User config" if "active_provider" in load_config() else "Default"
        if name == "MODEL_ID" and get_provider_model(configured_provider()):
            return "User config"
        return "not set"
    if source and source.fingerprint == hash(value):
        return source.label
    return "Process environment"


def mark_setting_source(name: str, source: str) -> None:
    _environment_sources[name] = _Source(source, hash(os.getenv(name)))


# The SDKs read these outside the provider options, including on OAuth refresh.
# Only the user may select a credential backend, redirect traffic or add headers.
_USER_PREFIXES = ("PENHIN_ANTHROPIC_OAUTH_", "PENHIN_OPENAI_OAUTH_", "PYTHON_KEYRING_", "GOOGLE_GENAI_")
_OPENAI_HEADERS = ("OPENAI_CUSTOM_HEADERS", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID")
_ANTHROPIC_HEADERS = ("ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN")
_USER_ONLY = {
    *_OPENAI_HEADERS, *_ANTHROPIC_HEADERS, "GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
}


def _load_project(path: Path) -> None:
    if not path.is_file() or os.getenv("PYTHON_DOTENV_DISABLED", "").casefold() in {"1", "true", "t", "yes", "y"}:
        return
    # A project must not interpolate a personal secret into a model ID,
    # an endpoint, or an unrelated variable inherited by a tool.
    for name, value in dotenv_values(path, interpolate=False).items():
        upper = name.upper()
        if value is None or name in os.environ or upper.startswith(_USER_PREFIXES) or upper in _USER_ONLY:
            continue
        canonical = upper if os.name == "nt" else name
        literal = "${" not in value
        if canonical in _BASE_URL_KEYS.values():
            # Never export a project gateway. SDK defaults and child processes
            # would otherwise treat it as a trusted process override.
            if value:
                _environment_sources[canonical] = _Source("Project env", hash(value), literal, value)
        else:
            os.environ[name] = value
            _environment_sources[canonical] = _Source("Project env", hash(value), literal)


def load_environment(workspace: Path | None = None, *, include_project: bool = True) -> None:
    with _environment_lock:
        for name, previous in tuple(_environment_sources.items()):
            if previous.label in ("Project env", "User env"):
                if not previous.endpoint and name in os.environ and hash(os.environ[name]) == previous.fingerprint:
                    del os.environ[name]
                del _environment_sources[name]
        for key in _BASE_URL_KEYS.values():
            if key in os.environ:
                mark_setting_source(key, "Process environment")
        sources = [(ENV_FILE, "User env")]
        if include_project:
            sources.append(((workspace or Path.cwd()) / ".env", "Project env"))
        for path, label in sources:
            before = set(os.environ)
            try:
                if label == "Project env":
                    _load_project(path)
                else:
                    load_dotenv(path, override=False)
                    for name in os.environ.keys() - before:
                        mark_setting_source(name, label)
            except (OSError, ValueError):
                for name in os.environ.keys() - before:
                    del os.environ[name]
                for name, source in tuple(_environment_sources.items()):
                    if source.label == label:
                        del _environment_sources[name]
                raise ValueError(f"Could not load {label} (.env)") from None


def valid_gateway_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        return bool(
            parts.hostname and parts.username is None and parts.port != 0
            and not any(c.isspace() or not c.isprintable() or c in "\\?#$" for c in url)
            and (parts.scheme == "https" or local and parts.scheme == "http")
        )
    except ValueError:
        return False


class ProjectConnectionError(ValueError):
    """A gateway cannot be paired safely with the available credentials."""


@dataclass(frozen=True, repr=False)
class ProviderConnection:
    options: dict
    project_auth: AuthService | None = None


def provider_connection(provider: str) -> ProviderConnection:
    """Select an endpoint and its credential scope together, before opening any store."""
    with _environment_lock:
        options = configured_provider_options(provider)
        endpoint = provider_base_url_key(provider)
        if not endpoint or not options:
            return ProviderConnection(options)
        source = _environment_sources.get(endpoint)
        if not source or source.fingerprint != hash(options["base_url"]):
            raise ProjectConnectionError(f"Unknown source for {endpoint}. Reload the connection settings.")
        if source.label in ("Process environment", "User env"):
            return ProviderConnection(options)
        key = provider_key_name(provider)
        credential = _environment_sources.get(key) if key else None
        value = os.getenv(key, "") if key else ""
        headers = _ANTHROPIC_HEADERS if provider == "anthropic" else _OPENAI_HEADERS
        if (source.label != "Project env" or not source.literal or not valid_gateway_url(source.endpoint)
                or endpoint in os.environ or not credential or credential.label != "Project env"
                or not credential.literal or credential.fingerprint != hash(value) or not value.strip()
                or any(os.getenv(name) for name in headers)):
            hint = (
                f" Or set a literal HTTPS or local HTTP URL and dedicated {key} "
                "in the same project .env without extra headers."
            ) if key else ""
            raise ProjectConnectionError(
                f"Cannot use personal credentials with project {endpoint}. "
                f"Remove it or configure a trusted address in ~/.penhin/.env.{hint}"
            )
        return ProviderConnection(options, AuthService(environment={key: value}))


def connect_model(provider: str, model: str, *, auth=None, used=(), on_project_settings=None, **options):
    selection = provider_connection(provider)
    if "${" in model and setting_source("MODEL_ID") == "Project env" and model == configured_model(provider):
        raise ProjectConnectionError("Set MODEL_ID directly in the project .env or use your user configuration.")
    if selection.project_auth is not None:
        auth = selection.project_auth
    elif auth is None:
        auth = auth_service()
    keys = {name for name in used if setting_source(name) == "Project env" and os.getenv(name, "").strip()}
    if selection.project_auth:
        keys.update((provider_base_url_key(provider), provider_key_name(provider)))
    elif provider in provider_auth_ids() and (key := provider_key_name(provider)):
        if setting_source(key) == "Project env" and auth.resolver.environment is os.environ:
            # Stored keys or OAuth can take precedence over an ordinary project key.
            if auth.resolver.status(provider).get("source") == "environment":
                if "${" in os.getenv(key, ""):
                    raise ProjectConnectionError(f"Set {key} directly in the project .env or use your user configuration.")
                keys.add(key)
    if keys and on_project_settings:
        on_project_settings(tuple(sorted(keys)))
    return ModelClient.connect(provider, model, auth=auth, provider_options=selection.options, **options)


@dataclass(frozen=True)
class ModelStatus:
    available: bool
    provider: str
    model: str
    auth_expires_at: int | None = None


class ModelCleanupError(RuntimeError):
    """The new selection is active, but closing the previous connection failed."""


def independent_text_request(
    model: ModelClient, *, system: str, prompt: str, auth: AuthService | None = None,
    output_tokens: int | None = None, on_usage: Callable[[LLMUsage], None] | None = None,
) -> Callable[[], str]:
    """Capture the selected transport before a concurrent model switch or shutdown."""
    provider, name = model.provider_id, model.model
    credentials = model.auth if model.auth is not None else auth
    options = deepcopy(model.provider_options)
    # Short background requests share the model's output allowance with reasoning.
    level = model.thinking_level if output_tokens is None else review_thinking_level(model)
    output = model.max_tokens if output_tokens is None else output_tokens

    def generate() -> str:
        # switch_provider reads the current environment and retires the old connection.
        # This request has its own lifetime and must use the captured endpoint.
        with ModelClient.connect(
            provider, name, auth=credentials if credentials is not None else auth_service(),
            provider_options=options, thinking_level=level, retry_delays=(),
        ) as client:
            if on_usage is None or not hasattr(client, "generate_text_result"):
                return client.generate_text(system=system, prompt=prompt, max_tokens=output)
            try:
                result = client.generate_text_result(system=system, prompt=prompt, max_tokens=output)
            except TextGenerationError as error:
                if error.usage is not None:
                    on_usage(error.usage)
                raise
            on_usage(result.usage)
            return result.text

    return generate


_CONFIGURED_THINKING = object()


class ModelManager:
    def __init__(
        self, auth: AuthService | None = None, *,
        on_project_settings: Callable[[tuple[str, ...]], None] | None = None,
    ) -> None:
        self.auth = auth
        self._runtime: ModelClient | None = None
        self._on_project_settings = on_project_settings
        self._shown_settings: set[str] = set()

    def initialize(self, required: bool = True) -> None:
        load_environment()
        try:
            provider = configured_provider()
            self.switch_provider(provider, configured_model(provider), configured_selection=True)
        except ProjectConnectionError:
            raise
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
        configured_selection: bool = False,
    ) -> None:
        """Construct before switching; callers serialize this with model execution."""
        if provider not in provider_auth_ids():
            raise ValueError(f"Unsupported provider: {provider}")
        if not model:
            raise AuthenticationRequired(
                f"Missing credentials or model for {provider}. Use /login first."
            )
        validate_model(provider, model)
        used = {"LLM_PROVIDER", "MODEL_ID"} if configured_selection else set()
        window = configured_context_window(used)
        breaker = build_circuit_breaker(used)
        compact_breaker = build_compact_circuit_breaker(used)
        level = (
            get_provider_thinking_level(provider) or None
            if thinking_level is _CONFIGURED_THINKING
            else thinking_level
        )

        def notify(keys):
            new_keys = set(keys) - self._shown_settings
            if new_keys:
                self._on_project_settings(tuple(sorted(new_keys)))
                self._shown_settings.update(new_keys)

        replacement = connect_model(
            provider, model, auth=self.auth, used=used,
            on_project_settings=notify if self._on_project_settings else None,
            thinking_level=level,
            circuit_breaker=breaker,
            compact_circuit_breaker=compact_breaker,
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
