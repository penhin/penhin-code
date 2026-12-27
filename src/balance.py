"""Read a provider-reported balance without returning credentials or response bodies."""

import json
import re

import httpx


_DEEPSEEK = "https://api.deepseek.com"


def supports_balance(provider: str, base_url: str = "") -> bool:
    # A compatible gateway's key must never be sent to the upstream service.
    return provider == "deepseek" and (
        not base_url or base_url.rstrip("/") in (_DEEPSEEK, _DEEPSEEK + "/v1")
    )


def read_usage(url: str, headers: dict[str, str]) -> tuple[str, dict | None]:
    """GET one fixed provider URL. Callers must never pass a configured gateway."""
    if not url.startswith("https://"):
        return "unavailable", None
    # Don't inherit a workspace's .env proxy or CA bundle. Never follow a redirect.
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code in (401, 403):
                    return "unauthorized", None
                if response.status_code != 200:
                    return "unavailable", None
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > 65536:
                        return "unavailable", None
                    body.extend(chunk)
        payload = json.loads(body)
        if isinstance(payload, dict):
            return "ok", payload
    except (httpx.HTTPError, OSError, ValueError, RecursionError):
        pass
    return "unavailable", None


def _balances(payload):
    entries = payload.get("balance_infos")
    if not isinstance(entries, list):
        return []
    balances = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("currency") not in ("CNY", "USD"):
            return []
        # Keep the decimal text exact, including amounts below one cent and arrears.
        amount = entry.get("total_balance")
        if not isinstance(amount, str) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", amount):
            return []
        balances.append({"currency": entry["currency"], "amount": amount})
    return balances


def api_balance(provider: str, api_key: str | None, base_url: str = "") -> dict:
    result = {"kind": "api", "status": "unavailable", "balances": []}
    if not supports_balance(provider, base_url):
        return {**result, "status": "unsupported"}
    if not api_key or not api_key.strip():
        return {**result, "status": "unconfigured"}

    headers = {"Authorization": "Bearer " + api_key, "Accept": "application/json"}
    status, payload = read_usage(_DEEPSEEK + "/user/balance", headers)
    if payload is None:
        return {**result, "status": status}
    balances = _balances(payload)
    return {**result, "status": "ok", "balances": balances} if balances else result
