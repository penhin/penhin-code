"""Auth commands and their terminal interaction."""
import os
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.config import set_credential_backend
from penhin_code.auth import credential_store
from penhin.auth import (
    provider_auth, provider_auth_ids, provider_key_name, open_browser,
    AuthInteraction, CredentialStoreUnavailable,
)
from penhin_code.agent.session import Session
from penhin_code.runtime.manager import runtime_manager
from .runtime import _apply_provider_selection, _select_provider_model, provider_label
from .types import CommandSpec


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
    CommandSpec("/login", "Configure provider authentication", handle_login_command, description_zh="配置服务商登录凭据"),
    CommandSpec("/logout", "Remove a stored provider credential", handle_logout_command, description_zh="移除已保存的服务商凭据"),
)
