"""Runtime commands and their terminal interaction."""
import os
from pathlib import Path
from penhin_code.cli import ui
from penhin_code.infrastructure.config import CONFIG_FILE, ENV_FILE, get_permission_mode, get_provider_model, get_provider_thinking_level, get_version, set_active_provider, set_provider_model, set_provider_thinking_level
from penhin_code.auth import auth_resolver, provider_auth_ids
from penhin_code.auth.storage import CredentialStoreUnavailable
from penhin_code.agent.session import Session
from penhin_code.runtime import runtime_manager
from penhin_code.providers.models import model_options, model_thinking_levels, parse_model_reference, supports_custom_model, validate_model
from penhin_code.tools.builtin.workspace import workspace_info
from penhin_code.agent.session_store import session_id_from_path
from .types import CommandSpec


def provider_label(provider: str) -> str:
    labels = {
        "anthropic": "Anthropic API",
        "openai": "OpenAI API",
        "openai-codex": "OpenAI ChatGPT Plus/Pro",
        "gemini": "Gemini API",
        "deepseek": "DeepSeek API",
    }
    return labels.get(provider, provider or "-")

def provider_base_url(provider: str) -> tuple[str, str] | None:
    env_names = {
        "anthropic": ("ANTHROPIC_BASE_URL", "Anthropic base URL"),
        "openai": ("OPENAI_BASE_URL", "OpenAI base URL"),
        "openai-codex": ("PENHIN_OPENAI_CODEX_BASE_URL", "OpenAI Codex base URL"),
        "deepseek": ("DEEPSEEK_BASE_URL", "DeepSeek base URL"),
    }
    env_name, label = env_names.get(
        provider,
        (f"{provider.upper()}_BASE_URL", f"{provider} base URL"),
    )
    value = os.getenv(env_name, "")
    if not value:
        return None
    return label, value

def proxy_url() -> str:
    return (
        os.getenv("HTTPS_PROXY")
        or os.getenv("https_proxy")
        or os.getenv("HTTP_PROXY")
        or os.getenv("http_proxy")
        or "-"
    )

def setting_sources() -> str:
    sources = []
    if CONFIG_FILE.exists():
        sources.append("User config")
    if ENV_FILE.exists():
        sources.append("User env")
    if Path(".env").exists():
        sources.append("Project env")
    return ", ".join(sources) if sources else "-"

def session_id(context: Session | None) -> str:
    if context is None or context.session_path is None:
        return "-"
    return session_id_from_path(context.session_path)

def runtime_model() -> str:
    try:
        return runtime_manager.current().model
    except RuntimeError:
        return get_provider_model(runtime_manager.configured_provider()) or "-"

def _select_provider_model(provider: str) -> str:
    current = get_provider_model(provider)
    options = tuple(
        (
            item.id,
            f"{item.name}  ·  {item.id}" + ("  (current)" if item.id == current else ""),
        )
        for item in model_options(provider)
    )
    if supports_custom_model(provider):
        options += (("__custom__", "Custom model ID"),)
    if not options:
        raise ValueError(f"No model catalog is available for {provider}")
    selected = ui.prompt_select(f"Choose a model for {provider}", options)
    if selected == "__custom__":
        selected = ui.prompt_text(f"Custom model ID for {provider}")
    validate_model(provider, selected)
    return selected

def _select_authenticated_model() -> tuple[str, str]:
    """Choose one model from authenticated providers in a single command surface."""
    choices: list[tuple[str, str]] = []
    for provider in provider_auth_ids():
        try:
            if not auth_resolver().status(provider).get("configured"):
                continue
        except CredentialStoreUnavailable:
            continue
        choices.extend(
            (f"{provider}/{item.id}", f"{provider_label(provider)} - {item.name} ({item.id})")
            for item in model_options(provider)
        )
    if not choices:
        raise ValueError("No authenticated provider is available. Use /login first.")
    provider, model = ui.prompt_select("Choose a model", tuple(choices)).split("/", 1)
    return provider, model

def _effective_thinking_level(provider: str, model: str, requested: str | None = None) -> str | None:
    levels = model_thinking_levels(provider, model)
    if not levels:
        return None
    saved = get_provider_thinking_level(provider)
    level = requested or (saved if saved in levels else "high" if "high" in levels else levels[0])
    if level not in levels:
        raise ValueError(f"Thinking level {level!r} is not supported; choose {', '.join(levels)}")
    return level

def build_status_lines(context: Session | None = None) -> list[str]:
    provider = runtime_manager.configured_provider()
    base_url = provider_base_url(provider)
    try:
        auth_status = auth_resolver().status(provider)
    except CredentialStoreUnavailable as error:
        auth_status = {"configured": False, "type": None, "source": str(error), "backend": None}
    session_name = (
        context.session_manager.get_session_name()
        if context is not None and context.session_manager is not None
        else ""
    )
    lines = [
        f"Version: {get_version()}",
        f"Session name: {session_name or '/rename to add a name'}",
        f"Session ID: {session_id(context)}",
        f"cwd: {workspace_info().get('cwd', '-')}",
        f"API provider: {provider_label(provider)}",
        f"Authentication: {'configured' if auth_status['configured'] else 'not configured'} "
        f"({auth_status.get('type') or '-'}; {auth_status.get('source') or 'not set'})",
    ]
    if base_url:
        label, value = base_url
        lines.append(f"{label}: {value}")
    lines.extend([
        f"Proxy: {proxy_url()}",
        "",
        f"Model: {runtime_model()}",
        f"Thinking: {get_provider_thinking_level(provider) or '-'}",
        model_compatibility_line(provider),
        "IDE: Not connected",
        "MCP servers: none",
        f"Permission mode: {get_permission_mode()}",
        f"Setting sources: {setting_sources()}",
    ])
    return lines

def model_compatibility_line(provider: str) -> str:
    try:
        validate_model(provider, runtime_model())
    except ValueError as error:
        return f"Model compatibility: incompatible ({error})"
    return "Model compatibility: compatible"

def handle_status_command(args: list[str], context: Session | None = None):
    for line in build_status_lines(context):
        ui.print_info(line)

def handle_model_command(args: list[str], context: Session | None = None):
    current_provider = runtime_manager.configured_provider()
    try:
        if args:
            reference = " ".join(args).strip()
            try:
                provider, model, requested_level = parse_model_reference(reference, current_provider)
            except ValueError:
                # Custom gateways retain direct model-ID support for the active provider.
                if "/" in reference or ":" in reference:
                    raise
                validate_model(current_provider, reference)
                provider, model, requested_level = current_provider, reference, None
        else:
            provider, model = _select_authenticated_model()
            requested_level = None
        thinking_level = _effective_thinking_level(provider, model, requested_level)
    except (ValueError, KeyboardInterrupt) as error:
        if not isinstance(error, KeyboardInterrupt):
            ui.print_error(str(error))
        return

    try:
        if provider == current_provider:
            runtime_manager.set_model(model)
            runtime_manager.set_thinking_level(thinking_level)
            set_provider_model(provider, model)
            if thinking_level is not None:
                set_provider_thinking_level(provider, thinking_level)
        else:
            _apply_provider_selection(provider, model, thinking_level)
    except (ValueError, RuntimeError) as error:
        ui.print_error(str(error))
        return
    suffix = f" · thinking {thinking_level}" if thinking_level else ""
    ui.print_info(f"model: {provider}/{model}{suffix}")

def handle_thinking_command(args: list[str], context: Session | None = None):
    provider = runtime_manager.configured_provider()
    model = runtime_model()
    levels = model_thinking_levels(provider, model)
    if not levels:
        ui.print_error(f"{provider}/{model} does not expose configurable thinking levels")
        return
    try:
        level = args[0].lower() if args else ui.prompt_select(
            "Choose a thinking level",
            tuple((item, item + ("  (current)" if item == get_provider_thinking_level(provider) else "")) for item in levels),
        )
        if level not in levels:
            raise ValueError(f"Unsupported thinking level: {level}; choose {', '.join(levels)}")
    except (ValueError, KeyboardInterrupt) as error:
        ui.print_error("thinking selection cancelled" if isinstance(error, KeyboardInterrupt) else str(error))
        return
    runtime_manager.set_thinking_level(level)
    set_provider_thinking_level(provider, level)
    ui.print_info(f"thinking: {level}")

def _apply_provider_selection(provider: str, model: str, thinking_level: str | None = None) -> None:
    runtime_manager.switch_provider(provider, model)
    level = _effective_thinking_level(provider, model, thinking_level)
    runtime_manager.set_thinking_level(level)
    set_active_provider(provider)
    set_provider_model(provider, model)
    if level is not None:
        set_provider_thinking_level(provider, level)

def handle_circuit_command(args: list[str], context: Session | None = None):
    try:
        runtime = runtime_manager.current()
    except RuntimeError as error:
        ui.print_error(str(error))
        return

    ui.print_json(
        {
            "main": circuit_status(runtime.circuit_breaker),
            "compact": circuit_status(runtime.compact_circuit_breaker),
        }
    )

def circuit_status(breaker):
    if breaker is None:
        return {"enabled": False}

    status = {"enabled": True}
    status.update(breaker.snapshot())
    return status


COMMANDS = (
    CommandSpec("/status", "Show session and runtime status", handle_status_command),
    CommandSpec("/model", "Select a model", handle_model_command),
    CommandSpec("/thinking", "Select model thinking level", handle_thinking_command),
    CommandSpec("/circuit", "Show circuit breaker status", handle_circuit_command),
)
