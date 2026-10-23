"""Auth commands and their terminal interaction."""
import os
from penhin_code.cli import ui
from penhin_code.infrastructure.config import set_credential_backend
from penhin_code.auth import auth_resolver, credential_store, provider_auth, provider_auth_ids, provider_key_name
from penhin_code.auth.browser import open_browser
from penhin_code.auth.interaction import AuthInteraction
from penhin_code.auth.storage import CredentialStoreUnavailable, FileCredentialStore
from penhin_code.agent.session import Session
from penhin_code.runtime import runtime_manager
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
        "The system keyring is unavailable. Penhin can use ~/.penhin/auth.json instead; "
        "the file is not encrypted, but its directory and file are restricted to your user."
    )
    if not ui.prompt_confirm("Use the protected file credential store (mode 0600)?"):
        raise CredentialStoreUnavailable("login cancelled: no credential storage backend was selected") from error
    set_credential_backend("file")
    return FileCredentialStore()

def _writable_store():
    try:
        return credential_store()
    except CredentialStoreUnavailable as error:
        return _file_fallback(error)

def _save_login(provider: str, credential, store=None) -> None:
    store = store or _writable_store()
    model = _select_provider_model(provider)
    try:
        from penhin_code.auth.service import AuthService
        AuthService(store=store).save(provider, credential)
    except CredentialStoreUnavailable as error:
        if store.backend_name != "keyring":
            raise
        store = _file_fallback(error)
        from penhin_code.auth.service import AuthService
        AuthService(store=store).save(provider, credential)
    _apply_provider_selection(provider, model)
    ui.clear_temporary_surface()
    ui.print_info(f"login: {provider} authenticated via {credential.type}")

def _login_api_key(provider: str) -> None:
    key_name = provider_key_name(provider)
    if key_name is None:
        ui.print_error(f"{provider} does not support API key login")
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
        "anthropic": "Anthropic API key",
        "openai": "OpenAI API key",
        "gemini": "Google Gemini API key",
        "deepseek": "DeepSeek API key",
    },
    "oauth": {
        "anthropic": "Claude Pro/Max account",
        "openai-codex": "ChatGPT Plus/Pro account",
    },
}

def _login_provider_options(auth_type: str) -> tuple[tuple[str, str], ...]:
    labels = _LOGIN_PROVIDER_LABELS[auth_type]
    return tuple(
        (provider, labels.get(provider, provider_label(provider)))
        for provider in provider_auth_ids()
        if auth_type in provider_auth(provider).methods()
    )

def _choose_login_auth_type(provider: str = "") -> str:
    methods = provider_auth(provider).methods() if provider else ("api_key", "oauth")
    options = tuple(
        option for option in (
            ("oauth", "Account"),
            ("api_key", "API key"),
        )
        if option[0] in methods
    )
    if len(options) == 1:
        return options[0][0]
    return ui.prompt_select("Choose authentication type", options)

def _login_oauth(provider: str) -> None:

    interaction = TerminalAuthInteraction()
    method = "browser"
    try:
        store = _writable_store()
        if provider == "openai-codex":
            method = ui.prompt_select(
                "Choose account login method",
                (("browser", "Browser login"), ("device_code", "Device code login (headless)")),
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
        ui.print_error("Usage: /login [provider]")
        return
    provider = args[0].lower() if args else ""
    if provider and provider not in provider_auth_ids():
        ui.print_error(f"Unsupported provider: {provider}")
        return
    try:
        auth_type = _choose_login_auth_type(provider)
        if not provider:
            provider = ui.prompt_select("Choose a provider", _login_provider_options(auth_type))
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
        ui.print_error("Usage: /logout [provider]")
        return
    try:
        store = credential_store()
        values = store.list()
        provider = args[0].lower() if args else ""
        if not provider:
            if not values:
                ui.print_info("logout: no stored credentials")
                return
            provider = ui.prompt_select("Choose a provider to log out", tuple((item, provider_label(item)) for item in values))
        if provider not in provider_auth_ids():
            ui.print_error(f"Unsupported provider: {provider}")
            return
        if provider not in values:
            ui.print_info(f"logout: no stored credential for {provider}")
            return
        from penhin_code.auth.service import AuthService
        AuthService(store=store).logout(provider)
        runtime_manager.initialize(required=False)
        ui.print_info(f"logout: removed local {provider} credential")
        key_name = provider_key_name(provider)
        if key_name and os.getenv(key_name):
            ui.print_info(f"warning: {key_name} is still configured in {runtime_manager.setting_source(key_name)}")
    except Exception as error:
        ui.print_error(str(error))

def _auth_status() -> None:
    for provider in provider_auth_ids():
        try:
            status = auth_resolver().status(provider)
        except CredentialStoreUnavailable as error:
            status = {"provider": provider, "configured": False, "type": None, "source": str(error), "backend": None, "expired": None}
        ui.print_json(status)

def handle_auth_command(args: list[str], context: Session | None = None):
    if not args or args == ["status"]:
        _auth_status()
    else:
        ui.print_error(f"Unknown auth command: {' '.join(args)}")


COMMANDS = (
    CommandSpec("/login", "Configure provider authentication", handle_login_command),
    CommandSpec("/logout", "Remove a stored provider credential", handle_logout_command),
    CommandSpec("/auth", "Show authentication status", handle_auth_command),
)
