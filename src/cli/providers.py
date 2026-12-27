"""Provider authentication, model selection, and runtime status in the terminal."""

import os
import time

from penhin.auth import (
    AuthInteraction,
    CredentialStoreUnavailable,
    open_browser,
    provider_auth,
    provider_auth_ids,
    provider_display_name,
    provider_key_name,
)
from penhin.models import model_profiles

from penhin_code.agent.session import Session
from penhin_code.auth import auth_resolver, credential_store
from penhin_code.cli import ui
from penhin_code.cli.ui import tr
from penhin_code.config import (
    get_provider_model,
    set_credential_backend,
)
from penhin_code.models import (
    effective_thinking_level,
    model_thinking_levels,
    parse_model_reference,
    provider_connection,
    ProjectConnectionError,
    setting_source,
    supports_custom_model,
    validate_model,
)


def _select_provider_model(provider: str) -> str:
    current = get_provider_model(provider)
    options = tuple(
        (
            profile.model,
            profile.model + (tr("  (current)", "  （当前）") if profile.model == current else ""),
        )
        for profile in model_profiles(provider)
    )
    if supports_custom_model(provider):
        options += (("__custom__", tr("Custom model ID", "自定义模型 ID")),)
    if not options:
        raise ValueError(tr("No model catalog is available for {provider}", "{provider} 没有可用的模型目录", provider=provider))
    while True:
        selected = ui.prompt_select(tr("Choose a model for {provider}", "选择 {provider} 的模型", provider=provider_display_name(provider)), options, group_by_prefix=False)
        if selected == "__custom__":
            try:
                selected = ui.prompt_text(tr("Custom model ID for {provider}", "{provider} 的自定义模型 ID", provider=provider_display_name(provider)))
            except ui.PromptBack:
                continue
        validate_model(provider, selected)
        return selected

def _select_authenticated_model() -> tuple[str, str]:
    """Choose one model from authenticated providers in a single command surface."""
    choices: list[tuple[str, str]] = []
    for provider in provider_auth_ids():
        try:
            scoped = provider_connection(provider).project_auth
            if not (scoped or auth_resolver()).status(provider).get("configured"):
                continue
        except (CredentialStoreUnavailable, ProjectConnectionError):
            continue
        choices.extend(
            (f"{provider}/{profile.model}", f"{provider_display_name(provider)}  {profile.model}")
            for profile in model_profiles(provider)
        )
        if supports_custom_model(provider):
            choices.append((f"{provider}/__custom__", tr(
                "{provider}  Custom model ID", "{provider}  自定义模型 ID",
                provider=provider_display_name(provider),
            )))
    if not choices:
        raise ValueError(tr("No authenticated provider is available. Use /login first.", "没有已登录的服务商，请先使用 /login 登录。"))
    while True:
        provider, model = ui.prompt_select(tr("Choose a model", "选择模型"), tuple(choices)).split("/", 1)
        if model == "__custom__":
            try:
                model = ui.prompt_text(tr(
                    "Custom model ID for {provider}", "{provider} 的自定义模型 ID",
                    provider=provider_display_name(provider),
                ))
            except ui.PromptBack:
                continue
            validate_model(provider, model)
        return provider, model

def _effective_thinking_level(provider: str, model: str, requested: str | None = None) -> str | None:
    levels = model_thinking_levels(provider, model)
    if not levels:
        return None
    try:
        return effective_thinking_level(provider, levels, requested)
    except ValueError:
        raise ValueError(tr(
            "Thinking level {level!r} is not supported; choose {levels}",
            "不支持推理级别 {level!r}；可选：{levels}", level=requested, levels=", ".join(levels),
        )) from None

def _model_description(provider, model, level=None):
    name = provider_display_name(provider) if provider in provider_auth_ids() else provider
    reasoning = tr("Reasoning {level}", "推理强度 {level}", level=level) if level else ""
    return " · ".join(filter(None, (name, model, reasoning)))


def build_status_lines(context: Session | None = None) -> list[str]:
    if context is None:
        return [tr("No active conversation.", "没有活动会话。")]
    # The interactive command can run while the model holds the session lock.
    # Refreshing the projection there would also block approvals and Escape.
    if ui.active_terminal is None:
        context.refresh_context_usage()
    view = context.status()
    title = " · ".join(filter(None, (context.mode.title(), view.name, view.session_id)))
    lines = [
        tr("Session: {title}", "会话：{title}", title=title),
        tr("Workspace: {path}", "工作区：{path}", path=context.workspace.root),
    ]
    if context.model is None:
        lines.append(tr(
            "No model connected. Use /login or /model.", "尚未连接模型，请用 /login 登录或用 /model 选择模型。",
        ))
    else:
        model = _model_description(view.provider, view.model, view.thinking_level)
        lines.append(tr("Model: {model}", "模型：{model}", model=model))
    if context.mode == "coordinator" and (worker := context.project.settings.worker_model):
        lines.append(tr("Worker model: {model}", "子 Agent 模型：{model}", model=_model_description(*worker)))
    lines.append(tr(
        "Permissions: {mode} · Commands run locally without a sandbox",
        "权限：{mode} · 命令在本机执行，无沙箱隔离", mode=ui.permission_label(view.permission_mode),
    ))
    tokens = f"{view.estimated_input_tokens:,}"
    if view.context_window:
        tokens += f" / {view.context_window:,}"
    lines.append(tr("Context: ~{tokens} tokens", "上下文：约 {tokens} token", tokens=tokens))
    report = context.report.summary()
    if report.get("usage"):
        latest = report["usage"][-1]
        lines.append(tr(
            "Last model usage: {input_tokens:,} input / {output_tokens:,} output tokens.",
            "最近模型用量：输入 {input_tokens:,} / 输出 {output_tokens:,} token。",
            input_tokens=latest["input_tokens"], output_tokens=latest["output_tokens"],
        ))
    if report.get("compactions"):
        latest = report["compactions"][-1]
        lines.append(tr(
            "Last compaction: ~{before:,} → ~{after:,} input tokens.",
            "最近压缩：输入 token 约 {before:,} → {after:,}。",
            before=latest["before_tokens"], after=latest["after_tokens"],
        ))
    return lines


def handle_status_command(args: list[str], context: Session | None = None):
    if args:
        ui.print_error(tr("Usage: /status", "用法：/status"))
        return
    ui.print_info_lines(build_status_lines(context))


def _model_setting(selection):
    if not selection:
        return tr("Foreground model", "跟随主对话")
    provider, model, level = selection
    if model == "not configured":
        return tr("Not configured", "未配置")
    label = ui.runtime_identity(provider, model)
    return f"{label} ({level})" if level else label


def handle_model_command(args: list[str], context: Session | None = None):
    if context is None:
        ui.print_error(tr("No active coding session.", "没有活动的编码会话。"))
        return
    status = context.status()
    current_provider = status.provider
    previous = (current_provider, status.model, status.thinking_level)
    worker = bool(context.project and args and args[0] == "worker")
    if worker:
        previous = context.project.settings.worker_model
        args = args[1:]
    try:
        if worker and args == ["default"]:
            context.project.set_worker_model(None)
            ui.print_setting_change("worker_model", _model_setting(previous), _model_setting(None))
            return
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
            while True:
                provider, model = _select_authenticated_model()
                requested_level = _effective_thinking_level(provider, model)
                try:
                    if requested_level is not None:
                        requested_level = ui.prompt_select(
                            tr("Choose a thinking level", "选择推理级别"),
                            tuple((level, level) for level in model_thinking_levels(provider, model)),
                            initial_value=requested_level,
                            group_by_prefix=False,
                        )
                except ui.PromptBack:
                    continue
                break
        thinking_level = _effective_thinking_level(provider, model, requested_level)
    except (ValueError, RuntimeError, OSError, EOFError, KeyboardInterrupt) as error:
        if isinstance(error, (ValueError, RuntimeError, OSError)):
            ui.print_error(str(error))
        return

    try:
        if worker:
            context.project.set_worker_model((provider, model, thinking_level))
        else:
            _apply_provider_selection(provider, model, thinking_level, context=context)
    except (ValueError, RuntimeError, OSError) as error:
        ui.print_error(str(error))
        return
    ui.print_setting_change(
        "worker_model" if worker else "model", _model_setting(previous),
        _model_setting((provider, model, thinking_level)),
    )

def _apply_provider_selection(
    provider: str, model: str, thinking_level: str | None = None,
    *, context: Session | None = None,
) -> None:
    level = _effective_thinking_level(provider, model, thinking_level)
    if context is None:
        raise ValueError("No active coding session")
    context.switch_model(provider, model, thinking_level=level)


class _AuthPromptBack(Exception):
    """Carry Esc through asyncio without its KeyboardInterrupt shutdown path."""


class _AuthPromptAborted(Exception):
    """Carry terminal shutdown through an asynchronous auth prompt."""


class TerminalAuthInteraction(AuthInteraction):
    def wait(self, seconds: float) -> None:
        if ui.active_terminal is not None:
            ui.active_terminal.wait_temporary(seconds)
        else:
            time.sleep(seconds)

    def prompt(self, kind: str, message: str, options: tuple[tuple[str, str], ...] = ()) -> str:
        if kind == "secret":
            return ui.prompt_secret(message)
        if kind == "select":
            return ui.prompt_select(message, options, group_by_prefix=False)
        return ui.prompt_text(message)

    async def prompt_async(self, kind: str, message: str, options: tuple[tuple[str, str], ...] = ()) -> str:
        if kind != "manual_code":
            raise ValueError(f"unsupported asynchronous auth prompt: {kind}")
        try:
            return await ui.prompt_text_async(message)
        except ui.PromptBack:
            raise _AuthPromptBack from None
        except KeyboardInterrupt:
            raise _AuthPromptAborted from None

    def notify(self, kind: str, **payload: object) -> None:
        if kind == "auth_url":
            url = str(payload.get("url", ""))
            ui.print_auth_url(url, str(payload.get("instructions", "")))
            if url:
                open_browser(url)
        elif kind == "device_code":
            ui.print_device_code(str(payload.get("verification_uri", "")), str(payload.get("user_code", "")))
        elif kind == "progress":
            ui.print_info(str(payload.get("message", "")))

def _file_fallback(error: CredentialStoreUnavailable):
    ui.print_info(
        tr(
            "The system keyring is unavailable. Penhin can use ~/.penhin/auth.json instead; "
            "the file is not encrypted, but its directory and file are restricted to your user.",
            "系统密钥环不可用。Penhin 可改用 ~/.penhin/auth.json；"
            "此文件未加密，但目录和文件仅允许当前用户访问。",
        )
    )
    if not ui.prompt_confirm(tr("Use the protected file credential store (mode 0600)?", "使用受保护的文件凭据存储（权限 0600）？")):
        raise CredentialStoreUnavailable(tr("login cancelled: no credential storage backend was selected", "登录已取消：未选择凭据存储方式")) from error
    set_credential_backend("file")
    return credential_store("file")

def _writable_store():
    try:
        return credential_store()
    except CredentialStoreUnavailable as error:
        return _file_fallback(error)

def _save_login(provider: str, credential, store=None, *, context: Session | None = None) -> None:
    store = store or _writable_store()
    model = _select_provider_model(provider)
    try:
        from penhin import AuthService
        AuthService(store=store).save(provider, credential)
    except CredentialStoreUnavailable as error:
        if store.backend_name != "keyring":
            raise
        store = _file_fallback(error)
        from penhin import AuthService
        AuthService(store=store).save(provider, credential)
    try:
        _apply_provider_selection(provider, model, context=context)
    except ProjectConnectionError as error:
        ui.print_warning(tr("Credential saved. Connection blocked.", "已保存凭据，连接被阻止。"))
        ui.print_error(str(error))
        return
    ui.clear_temporary_surface()
    ui.print_info(tr("Signed in to {model}", "已登录 {model}", model=_model_description(provider, model)))

def _login_api_key(provider: str, *, context: Session | None = None) -> None:
    key_name = provider_key_name(provider)
    if key_name is None:
        ui.print_error(tr("{provider} does not support API key login", "{provider} 不支持 API 密钥登录", provider=provider_display_name(provider)))
        return
    try:
        store = _writable_store()
        while True:
            credential = provider_auth(provider).login("api_key", TerminalAuthInteraction())
            try:
                _save_login(provider, credential, store, context=context)
                return
            except ui.PromptBack:
                # Return to the credential input without persisting a model choice.
                continue
    except ui.PromptBack:
        raise
    except (Exception, KeyboardInterrupt) as error:
        if not isinstance(error, (KeyboardInterrupt, EOFError)):
            ui.print_error(str(error))


def _login_provider_options(auth_type: str) -> tuple[tuple[str, str], ...]:
    return tuple(
        (provider, provider_display_name(provider))
        for provider in provider_auth_ids()
        if auth_type in provider_auth(provider).methods()
    )

def _choose_login_auth_type(provider: str = "") -> str:
    methods = provider_auth(provider).methods() if provider else ("api_key", "oauth")
    options = tuple(
        option for option in (
            ("oauth", tr("Sign in with an account", "使用账号登录")),
            ("api_key", tr("Sign in with an API key", "使用 API 密钥登录")),
        )
        if option[0] in methods
    )
    if len(options) == 1:
        return options[0][0]
    title = (
        tr("Choose how to sign in to {provider}", "选择 {provider} 的登录方式", provider=provider_display_name(provider))
        if provider else tr("Choose how to sign in", "选择登录方式")
    )
    return ui.prompt_select(title, options, group_by_prefix=False)

def _login_oauth(provider: str, *, context: Session | None = None) -> None:
    interaction = TerminalAuthInteraction()
    credential = None
    credential_method = None
    try:
        store = _writable_store()
        while True:
            method = "browser"
            if provider == "openai-codex":
                method = ui.prompt_select(
                    tr("Choose account login method", "选择账号登录方式"),
                    (("browser", tr("Browser login", "浏览器登录")), ("device_code", tr("Device code login (headless)", "设备码登录（无浏览器）"))),
                    group_by_prefix=False,
                )
            try:
                if credential is None or credential_method != method:
                    credential = provider_auth(provider).login("oauth", interaction, oauth_method=method)
                    if ui.temporary_surface_cancelled():
                        credential = None
                        raise ui.PromptBack
                    credential_method = method
                _save_login(provider, credential, store, context=context)
                return
            except (ui.PromptBack, _AuthPromptBack):
                ui.clear_temporary_surface()
                if provider != "openai-codex":
                    raise ui.PromptBack from None
                # A completed OAuth exchange can be reused after revisiting its
                # method page. Browsing back never starts another exchange.
    except ui.PromptBack:
        raise
    except _AuthPromptAborted:
        ui.clear_temporary_surface()
    except (Exception, KeyboardInterrupt) as error:
        ui.clear_temporary_surface()
        if not isinstance(error, (KeyboardInterrupt, EOFError)):
            ui.print_error(str(error))


def handle_login_command(args: list[str], context: Session | None = None):
    if len(args) > 1:
        ui.print_error(tr("Usage: /login [provider]", "用法：/login [服务商]"))
        return
    requested_provider = args[0].lower() if args else ""
    if requested_provider and requested_provider not in provider_auth_ids():
        ui.print_error(tr("Unsupported provider: {provider}", "不支持的服务商：{provider}", provider=requested_provider))
        return
    try:
        while True:
            auth_type = _choose_login_auth_type(requested_provider)
            while True:
                try:
                    provider = requested_provider or ui.prompt_select(
                        tr("Choose a provider", "选择服务商"), _login_provider_options(auth_type),
                        group_by_prefix=False,
                    )
                except ui.PromptBack:
                    break
                try:
                    if auth_type == "api_key":
                        _login_api_key(provider, context=context)
                    else:
                        _login_oauth(provider, context=context)
                    return
                except ui.PromptBack:
                    if requested_provider:
                        if len(provider_auth(provider).methods()) == 1:
                            return
                        break
                    # The selected provider was an actual page; revisit it.
    except (ValueError, EOFError, KeyboardInterrupt) as error:
        ui.clear_temporary_surface()
        if isinstance(error, ValueError):
            ui.print_error(str(error))

def handle_logout_command(args: list[str], context: Session | None = None):
    if len(args) > 1:
        ui.print_error(tr("Usage: /logout [provider]", "用法：/logout [服务商]"))
        return
    try:
        store = credential_store()
        values = store.list()
        provider = args[0].lower() if args else ""
        if not provider:
            if not values:
                ui.print_info(tr("No saved credentials.", "没有已保存的凭据。"))
                return
            provider = ui.prompt_select(
                tr("Choose a provider to log out", "选择要退出登录的服务商"),
                tuple((item, provider_display_name(item)) for item in values), group_by_prefix=False,
            )
        if provider not in provider_auth_ids():
            ui.print_error(tr("Unsupported provider: {provider}", "不支持的服务商：{provider}", provider=provider))
            return
        name = provider_display_name(provider)
        if provider not in values:
            ui.print_info(tr("No saved credential for {name}.", "没有已保存的 {name} 凭据。", name=name))
            return
        from penhin import AuthService
        AuthService(store=store).logout(provider)
        ui.print_info(tr("Removed the saved {name} credential.", "已移除本地保存的 {name} 凭据。", name=name))
        if context is not None and provider == context.status().provider:
            context.reload_model()
        key_name = provider_key_name(provider)
        if key_name and os.getenv(key_name):
            ui.print_warning(tr("{key_name} is still configured in {source}.", "{source} 中仍配置了 {key_name}。", key_name=key_name, source=setting_source(key_name)))
    except (EOFError, KeyboardInterrupt):
        return
    except Exception as error:
        ui.print_error(str(error))
