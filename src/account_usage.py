"""Read the selected provider account independently of model execution and local totals."""

from penhin import AuthenticationRequired
from penhin.auth import CredentialStoreUnavailable, provider_auth_ids, provider_key_name

from penhin_code.auth import auth_resolver
from penhin_code.balance import api_balance, supports_balance
from penhin_code.models import configured_provider, provider_connection, setting_source
from penhin_code.subscription import refresh_subscription


def account_usage(provider: str | None = None) -> dict:
    """Use the loaded connection scope, without starting a session or refreshing OAuth."""
    provider = provider or configured_provider()
    if provider not in provider_auth_ids():
        return {"status": "unconfigured"}
    result = dict(provider=provider, kind="subscription" if provider == "openai-codex" else "api")
    try:
        connection = provider_connection(provider)
        url = connection.options.get("base_url", "")
        # AuthService.resolve() can rotate an expiring OAuth token. The read-only
        # resolver also works when the selected gateway has an isolated store.
        resolver = connection.project_auth.resolver if connection.project_auth else auth_resolver()
        resolved = resolver.resolve(provider)
        if not resolved:
            return dict(result, status="unconfigured")

        credential = resolved.credential
        if credential.type == "oauth":
            result["kind"] = "subscription"
            if url:
                return dict(result, status="unsupported", custom=True)
            return refresh_subscription(provider, credential, base_url=url)

        if not supports_balance(provider, url):
            return dict(result, status="unsupported", custom=bool(url))
        key = provider_key_name(provider)
        if (key and resolved.source == "environment" and setting_source(key) == "Project env"
                and "${" in credential.key):
            return dict(result, status="unsupported", custom=True)
        return {**result, **api_balance(provider, credential.key, url)}
    except (AuthenticationRequired, CredentialStoreUnavailable, OSError, ValueError):
        return dict(result, status="unavailable")
