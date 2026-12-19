"""Provider authentication, model selection, and runtime status in the terminal."""

import os
import time
from pathlib import Path

from penhin.auth import (
    AuthInteraction,
    CredentialStoreUnavailable,
    open_browser,
    provider_auth,
    provider_auth_ids,
    provider_display_name,
    provider_key_name,
)

from penhin_code.agent.session import Session
from penhin_code.auth import auth_resolver, credential_store
from penhin_code.cli import ui
from penhin_code.cli.ui import tr
from penhin_code.config import (
    CONFIG_FILE,
    ENV_FILE,
    get_permission_mode,
    get_provider_model,
    get_provider_thinking_level,
    get_version,
    set_credential_backend,
)
from penhin_code.models import (
    ModelOption,
    model_options,
    model_thinking_levels,
    parse_model_reference,
    configured_provider,
    configured_model,
    setting_source,
    supports_custom_model,
    validate_model,
)
from penhin_code.tools.workspace import workspace_info



def provider_base_url(provider: str) -> tuple[str, str] | None:
    env_names = {
        "anthropic": "ANTHROPIC_BASE_URL",
        "openai": "OPENAI_BASE_URL",
        "openai-codex": "PENHIN_OPENAI_CODEX_BASE_URL",
        "deepseek": "DEEPSEEK_BASE_URL",
    }
    env_name = env_names.get(provider, f"{provider.upper()}_BASE_URL")
    value = os.getenv(env_name, "")
    if not value:
        return None
    name = provider_display_name(provider) if provider in provider_auth_ids() else provider
    return tr("{provider} base URL", "{provider} 接口地址", provider=name), value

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
        sources.append(tr("User config", "用户配置"))
    if ENV_FILE.exists():
        sources.append(tr("User env", "用户环境变量"))
    if Path(".env").exists():
        sources.append(tr("Project env", "项目环境变量"))
    return ", ".join(sources) if sources else "-"

def runtime_model(context: Session | None = None) -> str:
    return context.status().model if context is not None else configured_model(configured_provider()) or "-"


def _model_label(item: ModelOption) -> str:
    return item.name if item.name == item.id else f"{item.name} ({item.id})"


def _select_provider_model(provider: str) -> str:
    current = get_provider_model(provider)
    options = tuple(
        (
            item.id,
            _model_label(item) + (tr("  (current)", "  （当前）") if item.id == current else ""),
        )
        for item in model_options(provider)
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
            if not auth_resolver().status(provider).get("configured"):
                continue
        except CredentialStoreUnavailable:
            continue
        choices.extend(
            (f"{provider}/{item.id}", f"{provider_display_name(provider)}  {_model_label(item)}")
            for item in model_options(provider)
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
    saved = get_provider_thinking_level(provider)
    level = requested or (saved if saved in levels else "high" if "high" in levels else levels[0])
    if level not in levels:
        raise ValueError(tr("Thinking level {level!r} is not supported; choose {levels}", "不支持推理级别 {level!r}；可选：{levels}", level=level, levels=", ".join(levels)))
    return level

def build_status_lines(context: Session | None = None) -> list[str]:
    view = context.status() if context is not None else None
    provider = view.provider if view is not None else configured_provider()
    model = view.model if view is not None else runtime_model()
    base_url = provider_base_url(provider)
    try:
        auth_status = auth_resolver().status(provider) if provider in provider_auth_ids() else {"configured": False}
    except CredentialStoreUnavailable as error:
        auth_status = {"configured": False, "type": None, "source": str(error), "backend": None}
    session_name = view.name if view is not None else ""
    configured_label = tr("configured", "已配置") if auth_status["configured"] else tr("not configured", "未配置")
    lines = [
        tr("Version: {version}", "版本：{version}", version=get_version()),
        tr("Session name: {name}", "会话名称：{name}", name=session_name or tr("/rename to add a name", "使用 /rename 设置名称")),
        tr("Session ID: {id}", "会话 ID：{id}", id=view.session_id if view is not None else "-"),
        tr("cwd: {path}", "工作目录：{path}", path=workspace_info().get("cwd", "-")),
        tr("API provider: {provider}", "API 服务商：{provider}", provider=provider_display_name(provider) if provider in provider_auth_ids() else provider),
        tr(
            "Authentication: {configured} ({kind}; {source})",
            "认证：{configured}（{kind}；{source}）",
            configured=configured_label,
            kind=auth_status.get("type") or "-",
            source=auth_status.get("source") or tr("not set", "未设置"),
        ),
    ]
    if base_url:
        label, value = base_url
        lines.append(f"{label}: {value}")
    lines.extend([
        tr("Proxy: {url}", "代理：{url}", url=proxy_url()),
        "",
        tr("Model: {model}", "模型：{model}", model=model),
        tr("Thinking: {level}", "推理级别：{level}", level=(view.thinking_level if view is not None else get_provider_thinking_level(provider)) or "-"),
        model_compatibility_line(provider, model),
        tr("Permission mode: {mode}", "权限模式：{mode}", mode=view.permission_mode if view is not None else get_permission_mode()),
        tr("Setting sources: {sources}", "配置来源：{sources}", sources=setting_sources()),
    ])
    if context is not None:
        lines.extend([
            tr("Session status: {status}", "会话状态：{status}", status=view.status),
            tr("Checkpoint: {revision}", "检查点：{revision}", revision=view.revision),
        ])
        if context.project:
            lines.append(tr("Work mode: {mode}", "工作模式：{mode}", mode=context.mode.title()))
            selection = context.project.settings.worker_model
            target = (f"{selection[0]}/{selection[1]}" if selection else tr("same as foreground", "跟随主对话"))
            lines.append(tr("Worker model: {model}", "子 Agent 模型：{model}", model=target))
    configured = []
    for candidate in provider_auth_ids():
        try:
            status = auth_status if candidate == provider else auth_resolver().status(candidate)
        except CredentialStoreUnavailable:
            continue
        if status.get("configured"):
            configured.append(provider_display_name(candidate))
    lines.append(tr("Authenticated providers: {providers}", "已登录服务商：{providers}", providers=", ".join(configured) or tr("none", "无")))
    if context is not None:
        lines.extend(_context_status_lines(context))
    return lines

def _context_status_lines(context: Session) -> list[str]:
    usage = context.refresh_context_usage()
    window = usage["context_window"]
    lines = [
        tr(
            "Context: ~{input_tokens:,} input tokens + {output_tokens:,} reserved for output; window: {window} tokens.",
            "上下文：输入约 {input_tokens:,} token，预留输出 {output_tokens:,} token；窗口：{window} token。",
            input_tokens=usage["estimated_input_tokens"],
            output_tokens=usage["reserve_output_tokens"],
            window=window if window is not None else tr("unknown", "未知"),
        ),
        tr(
            "Use /compact [hint] to summarize history. Plugin instructions may add context.",
            "使用 /compact [提示] 压缩历史。插件指令可能增加上下文用量。",
        ) if context.status().has_messages else tr(
            "No conversation history yet; the estimate includes instructions and tool definitions.",
            "暂无对话历史；估算已包含指令和工具定义。",
        ),
    ]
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

def model_compatibility_line(provider: str, model: str) -> str:
    try:
        validate_model(provider, model)
    except ValueError as error:
        return tr("Model compatibility: incompatible ({error})", "模型兼容性：不兼容（{error}）", error=error)
    return tr("Model compatibility: compatible", "模型兼容性：兼容")

def handle_status_command(args: list[str], context: Session | None = None):
    ui.print_info_lines(build_status_lines(context))

def handle_model_command(args: list[str], context: Session | None = None):
    if context is None:
        ui.print_error(tr("No active coding session.", "没有活动的编码会话。"))
        return
    current_provider = context.status().provider
    worker = bool(context.project and args and args[0] == "worker")
    if worker:
        args = args[1:]
        if args == ["default"]:
            context.project.set_worker_model(None)
            ui.print_info(tr("Workers will use the foreground model.", "子 Agent 将跟随主对话的模型。"))
            return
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
    except (ValueError, EOFError, KeyboardInterrupt) as error:
        if isinstance(error, ValueError):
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
    suffix = tr("  (thinking {level})", "（推理 {level}）", level=thinking_level) if thinking_level else ""
    label = tr("Worker model", "子 Agent 模型") if worker else tr("model", "模型")
    ui.print_info(f"{label}: {provider}/{model}{suffix}")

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
    _apply_provider_selection(provider, model, context=context)
    ui.clear_temporary_surface()
    ui.print_info(tr("login: {provider} authenticated via {kind}", "登录：{provider} 已通过 {kind} 认证", provider=provider, kind=credential.type))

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
                ui.print_info(tr("logout: no stored credentials", "退出登录：没有已保存的凭据"))
                return
            provider = ui.prompt_select(tr("Choose a provider to log out", "选择要退出登录的服务商"), tuple((item, provider_display_name(item)) for item in values))
        if provider not in provider_auth_ids():
            ui.print_error(tr("Unsupported provider: {provider}", "不支持的服务商：{provider}", provider=provider))
            return
        if provider not in values:
            ui.print_info(tr("logout: no stored credential for {provider}", "退出登录：没有 {provider} 的已保存凭据", provider=provider))
            return
        from penhin import AuthService
        AuthService(store=store).logout(provider)
        if context is not None and provider == context.status().provider:
            context.reload_model()
        ui.print_info(tr("logout: removed local {provider} credential", "退出登录：已移除本地 {provider} 凭据", provider=provider))
        key_name = provider_key_name(provider)
        if key_name and os.getenv(key_name):
            ui.print_info(tr("warning: {key_name} is still configured in {source}", "提示：{source} 中仍配置了 {key_name}", key_name=key_name, source=setting_source(key_name)))
    except (EOFError, KeyboardInterrupt):
        return
    except Exception as error:
        ui.print_error(str(error))
