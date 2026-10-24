"""Application credential locations; authentication is implemented by Penhin."""

from penhin.auth import AuthService, AuthResolver
import os
from penhin.auth.providers import provider_auth_ids, provider_key_name
from penhin.auth.storage import (
    FileCredentialStore,
    KeyringCredentialStore,
    CredentialStoreUnavailable,
    InMemoryCredentialStore,
)

from penhin_code.infrastructure.config import CONFIG_DIR, get_credential_backend


def credential_store(backend=None):
    selected = backend or get_credential_backend()
    if selected == "file":
        return FileCredentialStore(CONFIG_DIR / "auth.json")
    if selected not in {"", "keyring"}:
        raise ValueError(f"unsupported credential backend: {selected}")
    return KeyringCredentialStore(CONFIG_DIR / "auth.lock", service="penhin-code")


def _read_store():
    try:
        return credential_store()
    except CredentialStoreUnavailable:
        if any(
            os.getenv(provider_key_name(provider) or "")
            for provider in provider_auth_ids()
        ):
            return InMemoryCredentialStore()
        raise


def auth_service():
    return AuthService(_read_store())


def auth_resolver():
    return AuthResolver(_read_store())
