"""Read subscription quotas without creating model requests or refreshing credentials."""

import base64
import json
import os
import re
import time

from penhin.auth import OAuthCredential

from .balance import read_usage


_CODEX = "https://chatgpt.com/backend-api"
_PLANS = {name.lower().replace(" ", "_"): name for name in (
    "Free", "Go", "Plus", "Pro", "Pro Lite", "Pro Max", "Team", "Business", "Enterprise", "Edu",
)}


def _plan(value):
    return _PLANS.get(value.lower()) if isinstance(value, str) else None


def _plan_hint(token):
    # This hint is for display only. Never use a decoded claim to select an account or endpoint.
    if not isinstance(token, str):
        return None
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return _plan(claims["https://api.openai.com/auth"]["chatgpt_plan_type"])
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


def _snapshot(provider):
    return dict(kind="subscription", provider=provider, plan=None, windows=[],
                credits=None, unlimited=False, status="unavailable")


def subscription_info(provider: str, credential: OAuthCredential | None, *, base_url: str | None = None) -> dict:
    result = _snapshot(provider)
    endpoint = os.getenv("PENHIN_OPENAI_CODEX_BASE_URL") if base_url is None else base_url
    if provider != "openai-codex" or (endpoint and endpoint.rstrip("/") != _CODEX):
        result["status"] = "unsupported"
    elif (not isinstance(credential, OAuthCredential) or not credential.account_id
          or not credential.access_token or credential.expires_at <= time.time()):
        result["status"] = "unauthorized"
    else:
        result["plan"] = _plan_hint(credential.access_token)
    return result


def _number(value):
    if type(value) in (str, float, int):
        try:
            return float(value)
        except (ValueError, OverflowError):
            pass
    return None


def _window(result, minutes, used, reset):
    if (minutes is None or not 0 < minutes <= 525600 or not minutes.is_integer()
            or used is None or not 0 <= used <= 100):
        return
    stamp = _number(reset)
    reset_at = int(stamp) if stamp and 0 < stamp <= 253402300799 and stamp.is_integer() else None
    result["windows"].append({"minutes": int(minutes), "used": used, "resets_at": reset_at})
    result["status"] = "ok"


def _credits(result, balance, unlimited):
    result["unlimited"] = unlimited is True
    if type(balance) in (str, int, float) and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,24})?", str(balance)):
        result["credits"] = str(balance)
    if result["unlimited"] or result["credits"] is not None:
        result["status"] = "ok"


def refresh_subscription(provider: str, credential: OAuthCredential | None, *, base_url: str | None = None) -> dict:
    result = subscription_info(provider, credential, base_url=base_url)
    if result["status"] != "unavailable":
        return result

    # Same ChatGPT account, credentials and origin as Penhin's Codex transport.
    # See openai/codex, codex-rs/backend-client/src/client/rate_limit_resets.rs.
    status, payload = read_usage(_CODEX + "/wham/usage", {
        "Authorization": "Bearer " + credential.access_token,
        "ChatGPT-Account-Id": credential.account_id,
        "User-Agent": "penhin",
        "Originator": "penhin",
        "Accept": "application/json",
    })
    if payload is None:
        return {**result, "status": status}
    result["plan"] = _plan(payload.get("plan_type")) or result["plan"]
    limits = payload.get("rate_limit")
    if isinstance(limits, dict):
        for name in ("primary_window", "secondary_window"):
            window = limits.get(name)
            if isinstance(window, dict):
                seconds = _number(window.get("limit_window_seconds"))
                if seconds is not None:
                    _window(result, seconds / 60, _number(window.get("used_percent")), window.get("reset_at"))
    credits = payload.get("credits")
    if isinstance(credits, dict):
        _credits(result, credits.get("balance"), credits.get("unlimited"))
    return result


def _header_usage(provider, plan, response):
    if response.status_code not in (200, 429):
        return
    url = str(response.request.url).partition("?")[0]
    headers = response.headers
    result = _snapshot(provider)
    if provider == "openai-codex" and url == _CODEX + "/codex/responses":
        result["plan"] = plan
        for prefix in ("x-codex-primary-", "x-codex-secondary-"):
            _window(result, _number(headers.get(prefix + "window-minutes")),
                    _number(headers.get(prefix + "used-percent")), headers.get(prefix + "reset-at"))
        _credits(result, headers.get("x-codex-credits-balance"),
                 headers.get("x-codex-credits-unlimited", "").lower() in ("true", "1"))
    elif provider == "anthropic" and url == "https://api.anthropic.com/v1/messages":
        for duration, minutes in (("5h", 300.0), ("7d", 10080.0)):
            prefix = "anthropic-ratelimit-unified-" + duration
            fraction = _number(headers.get(prefix + "-utilization"))
            if fraction is not None and 0 <= fraction <= 1:
                _window(result, minutes, round(fraction * 100, 8), headers.get(prefix + "-reset"))
    return result if result["status"] == "ok" else None


def watch_subscription(model, on_usage):
    """Use quota headers on the existing signed-in transport, including on HTTP 429."""
    provider = getattr(model, "provider_id", None)
    if provider not in ("openai-codex", "anthropic"):
        return
    client = getattr(model.provider, "client", None)
    if provider == "anthropic":
        if not getattr(client, "auth_token", None):
            return
        # The SDK wraps its HTTP client. Skip this optional observation if its shape changes.
        client = getattr(client, "_client", None)
    hooks = (getattr(client, "event_hooks", None) or {}).get("response")
    if not isinstance(hooks, list):
        return

    plan = _plan_hint(getattr(model.provider, "access_token", "")) if provider == "openai-codex" else None

    def observe(response):
        # An optional usage indicator must never interrupt the provider's response stream.
        try:
            if usage := _header_usage(provider, plan, response):
                on_usage(usage)
        except Exception:
            pass

    hooks.append(observe)
