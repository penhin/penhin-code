"""Read the selected account and expose desktop usage fields independently of local totals."""

from penhin import AuthenticationRequired, providers
from penhin.auth import CredentialStoreUnavailable, ResolvedAuth, provider_auth_ids, provider_key_name

from penhin_code.auth import auth_resolver
from penhin_code.models import configured_provider, provider_connection, setting_source


def _subscription(usage) -> dict:
    return dict(
        kind="subscription", provider=usage.provider, status=usage.status, plan=usage.plan,
        windows=[dict(minutes=w.minutes, used=w.used_percent, resets_at=w.resets_at) for w in usage.windows],
        credits=usage.credits, unlimited=usage.unlimited,
    )


def watch_subscription(model, on_usage):
    """Expose optional quota updates from the current model without opening a new connection."""
    if watch := getattr(model, "watch_account_usage", None):
        watch(lambda usage: on_usage(_subscription(usage)))
    else:
        from penhin_code._legacy_account_usage import watch_subscription as legacy_watch

        legacy_watch(model, on_usage)


def _query(resolved: ResolvedAuth, url: str) -> dict:
    credential = resolved.credential
    if query := getattr(providers, "query_account_usage", None):
        usage = query(resolved, base_url=url)
        if credential.type == "oauth":
            return _subscription(usage)
        result = dict(status=usage.status, balances=[
            dict(currency=b.currency, amount=b.amount) for b in usage.balances
        ])
    else:
        from penhin_code._legacy_account_usage import api_balance, refresh_subscription

        if credential.type == "oauth":
            return refresh_subscription(resolved.provider, credential, url)
        result = api_balance(resolved.provider, credential.key, url)
    if result["status"] == "unsupported":
        return dict(status="unsupported", custom=bool(url))
    return result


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
        else:
            key = provider_key_name(provider)
            if (key and resolved.source == "environment" and setting_source(key) == "Project env"
                    and "${" in credential.key):
                return dict(result, status="unsupported", custom=True)
        return {**result, **_query(resolved, url)}
    except (AuthenticationRequired, CredentialStoreUnavailable, OSError, ValueError):
        return dict(result, status="unavailable")
