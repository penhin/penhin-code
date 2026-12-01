"""Provider authentication, model selection, and runtime status in the terminal."""

import os
from pathlib import Path

from penhin.auth import (
    AuthInteraction,
    CredentialStoreUnavailable,
    open_browser,
    provider_auth,
    provider_auth_ids,
    provider_key_name,
)

from penhin_code.agent.session import Session
from penhin_code.auth import auth_resolver, credential_store
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.config import (
    CONFIG_FILE,
    ENV_FILE,
    get_permission_mode,
    get_provider_model,
    get_provider_thinking_level,
    get_version,
    set_credential_backend,
)
from penhin_code.runtime.models import (
    model_options,
    model_thinking_levels,
    parse_model_reference,
    runtime_manager,
    supports_custom_model,
    validate_model,
)
from penhin_code.tools.workspace import workspace_info

from . import CommandSpec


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
        "anthropic": ("ANTHROPIC_BASE_URL", tr("Anthropic base URL", "Anthropic 接口地址")),
        "openai": ("OPENAI_BASE_URL", tr("OpenAI base URL", "OpenAI 接口地址")),
        "openai-codex": ("PENHIN_OPENAI_CODEX_BASE_URL", tr("OpenAI Codex base URL", "OpenAI Codex 接口地址")),
        "deepseek": ("DEEPSEEK_BASE_URL", tr("DeepSeek base URL", "DeepSeek 接口地址")),
    }
    env_name, label = env_names.get(
        provider,
        (f"{provider.upper()}_BASE_URL", tr("{provider} base URL", "{provider} 接口地址", provider=provider)),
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
        sources.append(tr("User config", "用户配置"))
    if ENV_FILE.exists():
        sources.append(tr("User env", "用户环境变量"))
    if Path(".env").exists():
        sources.append(tr("Project env", "项目环境变量"))
    return ", ".join(sources) if sources else "-"

def session_id(context: Session | None) -> str:
    return context.core.id if context is not None else "-"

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
            f"{item.name}  ·  {item.id}" + (tr("  (current)", "  （当前）") if item.id == current else ""),
        )
        for item in model_options(provider)
    )
    if supports_custom_model(provider):
        options += (("__custom__", tr("Custom model ID", "自定义模型 ID")),)
    if not options:
        raise ValueError(tr("No model catalog is available for {provider}", "{provider} 没有可用的模型目录", provider=provider))
    selected = ui.prompt_select(tr("Choose a model for {provider}", "选择 {provider} 的模型", provider=provider), options)
    if selected == "__custom__":
        selected = ui.prompt_text(tr("Custom model ID for {provider}", "{provider} 的自定义模型 ID", provider=provider))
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
        raise ValueError(tr("No authenticated provider is available. Use /login first.", "没有已登录的服务商，请先使用 /login 登录。"))
    provider, model = ui.prompt_select(tr("Choose a model", "选择模型"), tuple(choices)).split("/", 1)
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
    provider = runtime_manager.configured_provider()
    base_url = provider_base_url(provider)
    try:
        auth_status = auth_resolver().status(provider)
    except CredentialStoreUnavailable as error:
        auth_status = {"configured": False, "type": None, "source": str(error), "backend": None}
    session_name = context.core.state.metadata.get("name", "") if context is not None else ""
    configured_label = tr("configured", "已配置") if auth_status["configured"] else tr("not configured", "未配置")
    lines = [
        tr("Version: {version}", "版本：{version}", version=get_version()),
        tr("Session name: {name}", "会话名称：{name}", name=session_name or tr("/rename to add a name", "使用 /rename 设置名称")),
        tr("Session ID: {id}", "会话 ID：{id}", id=session_id(context)),
        tr("cwd: {path}", "工作目录：{path}", path=workspace_info().get("cwd", "-")),
        tr("API provider: {provider}", "API 服务商：{provider}", provider=provider_label(provider)),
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
        tr("Model: {model}", "模型：{model}", model=runtime_model()),
        tr("Thinking: {level}", "推理级别：{level}", level=get_provider_thinking_level(provider) or "-"),
        model_compatibility_line(provider),
        tr("Permission mode: {mode}", "权限模式：{mode}", mode=get_permission_mode()),
        tr("Setting sources: {sources}", "配置来源：{sources}", sources=setting_sources()),
    ])
    if context is not None:
        view = context.core.inspect()
        lines.extend([
            tr("Session status: {status}", "会话状态：{status}", status=view.status),
            tr("Checkpoint: {revision}", "检查点：{revision}", revision=view.revision),
        ])
    configured = []
    for candidate in provider_auth_ids():
        try:
            status = auth_status if candidate == provider else auth_resolver().status(candidate)
        except CredentialStoreUnavailable:
            continue
        if status.get("configured"):
            configured.append(provider_label(candidate))
    lines.append(tr("Authenticated providers: {providers}", "已登录服务商：{providers}", providers=", ".join(configured) or tr("none", "无")))
    if context is not None and context.runner is not None:
        lines.extend(_context_status_lines(context))
    return lines

def _context_status_lines(context: Session) -> list[str]:
    usage = context.runner.refresh_context_usage()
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
        ) if context.messages else tr(
            "No conversation history yet; the estimate includes instructions and tool definitions.",
            "暂无对话历史；估算已包含指令和工具定义。",
        ),
    ]
    report = context.runner.report.summary()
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

def model_compatibility_line(provider: str) -> str:
    try:
        validate_model(provider, runtime_model())
    except ValueError as error:
        return tr("Model compatibility: incompatible ({error})", "模型兼容性：不兼容（{error}）", error=error)
    return tr("Model compatibility: compatible", "模型兼容性：兼容")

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
            requested_level = _effective_thinking_level(provider, model)
            if requested_level is not None:
                requested_level = ui.prompt_select(
                    tr("Choose a thinking level", "选择推理级别"),
                    tuple((level, level) for level in model_thinking_levels(provider, model)),
                    initial_value=requested_level,
                    group_by_prefix=False,
                )
        thinking_level = _effective_thinking_level(provider, model, requested_level)
    except (ValueError, EOFError, KeyboardInterrupt) as error:
        if isinstance(error, ValueError):
            ui.print_error(str(error))
        return

    try:
        _apply_provider_selection(provider, model, thinking_level)
    except (ValueError, RuntimeError, OSError) as error:
        ui.print_error(str(error))
        return
    suffix = tr(" · thinking {level}", " · 推理 {level}", level=thinking_level) if thinking_level else ""
    ui.print_info(tr("model: {provider}/{model}{suffix}", "模型：{provider}/{model}{suffix}", provider=provider, model=model, suffix=suffix))

def _apply_provider_selection(provider: str, model: str, thinking_level: str | None = None) -> None:
    level = _effective_thinking_level(provider, model, thinking_level)
    runtime_manager.switch_provider(provider, model, thinking_level=level, persist=True)


class TerminalAuthInteraction(AuthInteraction):
    def prompt(self, kind: str, message: str, options: tuple[tuple[str, str], ...] = ()) -> str:
        if kind == "secret":
            return ui.prompt_secret(message)
        if kind == "select":
            return ui.prompt_select(message, options)
        return ui.prompt_text(message)

    async def prompt_async(self, kind: str, message: str, options: tuple[tuple[str, str], ...] = ()) -> str:
        if kind != "manual_code":
            raise ValueError(f"unsupported asynchronous auth prompt: {kind}")
        return await ui.prompt_text_async(message)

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

def _save_login(provider: str, credential, store=None) -> None:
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
    _apply_provider_selection(provider, model)
    ui.clear_temporary_surface()
    ui.print_info(tr("login: {provider} authenticated via {kind}", "登录：{provider} 已通过 {kind} 认证", provider=provider, kind=credential.type))

def _login_api_key(provider: str) -> None:
    key_name = provider_key_name(provider)
    if key_name is None:
        ui.print_error(tr("{provider} does not support API key login", "{provider} 不支持 API 密钥登录", provider=provider))
        return
    try:
        store = _writable_store()
        credential = provider_auth(provider).login("api_key", TerminalAuthInteraction())
        _save_login(provider, credential, store)
    except (Exception, KeyboardInterrupt) as error:
        if not isinstance(error, KeyboardInterrupt):
            ui.print_error(str(error))

_LOGIN_PROVIDER_LABELS = {
    "api_key": {
        "anthropic": ("Anthropic API key", "Anthropic API 密钥"),
        "openai": ("OpenAI API key", "OpenAI API 密钥"),
        "gemini": ("Google Gemini API key", "Google Gemini API 密钥"),
        "deepseek": ("DeepSeek API key", "DeepSeek API 密钥"),
    },
    "oauth": {
        "anthropic": ("Claude Pro/Max account", "Claude Pro/Max 账号"),
        "openai-codex": ("ChatGPT Plus/Pro account", "ChatGPT Plus/Pro 账号"),
    },
}

def _login_provider_options(auth_type: str) -> tuple[tuple[str, str], ...]:
    labels = _LOGIN_PROVIDER_LABELS[auth_type]
    return tuple(
        (provider, tr(*labels[provider]) if provider in labels else provider_label(provider))
        for provider in provider_auth_ids()
        if auth_type in provider_auth(provider).methods()
    )

def _choose_login_auth_type(provider: str = "") -> str:
    methods = provider_auth(provider).methods() if provider else ("api_key", "oauth")
    options = tuple(
        option for option in (
            ("oauth", tr("Account", "账号")),
            ("api_key", tr("API key", "API 密钥")),
        )
        if option[0] in methods
    )
    if len(options) == 1:
        return options[0][0]
    return ui.prompt_select(tr("Choose authentication type", "选择认证方式"), options)

def _login_oauth(provider: str) -> None:

    interaction = TerminalAuthInteraction()
    method = "browser"
    try:
        store = _writable_store()
        if provider == "openai-codex":
            method = ui.prompt_select(
                tr("Choose account login method", "选择账号登录方式"),
                (("browser", tr("Browser login", "浏览器登录")), ("device_code", tr("Device code login (headless)", "设备码登录（无浏览器）"))),
            )
        credential = provider_auth(provider).login("oauth", interaction, oauth_method=method)
        if ui.temporary_surface_cancelled():
            raise KeyboardInterrupt
        _save_login(provider, credential, store)
    except (Exception, KeyboardInterrupt) as error:
        ui.clear_temporary_surface()
        if not isinstance(error, KeyboardInterrupt):
            ui.print_error(str(error))

def handle_login_command(args: list[str], context: Session | None = None):
    if len(args) > 1:
        ui.print_error(tr("Usage: /login [provider]", "用法：/login [服务商]"))
        return
    provider = args[0].lower() if args else ""
    if provider and provider not in provider_auth_ids():
        ui.print_error(tr("Unsupported provider: {provider}", "不支持的服务商：{provider}", provider=provider))
        return
    try:
        auth_type = _choose_login_auth_type(provider)
        if not provider:
            provider = ui.prompt_select(tr("Choose a provider", "选择服务商"), _login_provider_options(auth_type))
    except (ValueError, KeyboardInterrupt) as error:
        if not isinstance(error, KeyboardInterrupt):
            ui.print_error(str(error))
        return

    try:
        if auth_type == "api_key":
            _login_api_key(provider)
        else:
            _login_oauth(provider)
    except KeyboardInterrupt:
        # A command surface cancellation must restore chat without an error card.
        ui.clear_temporary_surface()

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
            provider = ui.prompt_select(tr("Choose a provider to log out", "选择要退出登录的服务商"), tuple((item, provider_label(item)) for item in values))
        if provider not in provider_auth_ids():
            ui.print_error(tr("Unsupported provider: {provider}", "不支持的服务商：{provider}", provider=provider))
            return
        if provider not in values:
            ui.print_info(tr("logout: no stored credential for {provider}", "退出登录：没有 {provider} 的已保存凭据", provider=provider))
            return
        from penhin import AuthService
        AuthService(store=store).logout(provider)
        runtime_manager.close()
        runtime_manager.initialize(required=False)
        ui.print_info(tr("logout: removed local {provider} credential", "退出登录：已移除本地 {provider} 凭据", provider=provider))
        key_name = provider_key_name(provider)
        if key_name and os.getenv(key_name):
            ui.print_info(tr("warning: {key_name} is still configured in {source}", "提示：{source} 中仍配置了 {key_name}", key_name=key_name, source=runtime_manager.setting_source(key_name)))
    except Exception as error:
        ui.print_error(str(error))


COMMANDS = (
    CommandSpec("/status", "Show session, runtime and context status", handle_status_command, description_zh="查看会话、运行和上下文状态"),
    CommandSpec("/model", "Select model and thinking level", handle_model_command, description_zh="选择模型和推理级别"),
    CommandSpec("/login", "Configure provider authentication", handle_login_command, description_zh="配置服务商登录凭据"),
    CommandSpec("/logout", "Remove a stored provider credential", handle_logout_command, description_zh="移除已保存的服务商凭据"),
)
