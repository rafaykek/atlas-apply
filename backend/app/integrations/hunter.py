"""Hunter.io v2 (optional): domain search and email verification for recruiter contacts.

Budget-conscious by design:
* results are cached in-process (7 days; "no result" answers too) so the same domain/address is never
  paid for twice by one worker;
* the remaining monthly quota is read from the free ``/account`` endpoint (at most hourly) and calls are
  skipped when it is exhausted; usage-limit / rate-limit responses pause calls for an hour;
* the API key travels in the ``X-API-KEY`` header (never in URLs/logs).

Every function returns ``None`` when Hunter is not configured or unavailable — callers treat that as
"no data". A Hunter "valid" result does not by itself make an address ``verified_email``: that label is
reserved for addresses published by the person/company (see ARCHITECTURE.md rule 5).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

from app.core.http import HttpError, get_http
from app.integrations import get_credentials, record_status

log = logging.getLogger("atlas.integrations.hunter")

API_BASE = "https://api.hunter.io/v2"
CACHE_TTL_S = 7 * 86400
QUOTA_TTL_S = 3600
PAUSE_S = 3600

_lock = threading.Lock()
_cache: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
_quota: dict[str, Any] = {}  # {"checked": monotonic, "searches": int|None, "verifications": int|None}
_paused_until: float = 0.0


def clear_cache() -> None:
    global _paused_until
    with _lock:
        _cache.clear()
        _quota.clear()
        _paused_until = 0.0


def _api_key() -> str | None:
    key = get_credentials("hunter").get("api_key")
    return str(key) if key else None


def normalize_domain(value: str) -> str:
    d = (value or "").strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.-]*://", "", d)
    d = d.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    d = d.rsplit("@", 1)[-1].split(":", 1)[0]
    return d[4:] if d.startswith("www.") else d


def _cached(kind: str, key: str) -> tuple[bool, dict[str, Any] | None]:
    with _lock:
        hit = _cache.get((kind, key))
        if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
            return True, hit[1]
    return False, None


def _store(kind: str, key: str, value: dict[str, Any] | None) -> None:
    with _lock:
        _cache[(kind, key)] = (time.monotonic(), value)


def _request(path: str, params: dict[str, Any], api_key: str) -> tuple[int, dict[str, Any] | None]:
    """Returns (status, data). Status 0 = network/unexpected failure."""
    global _paused_until
    try:
        resp = get_http().request(
            "GET",
            f"{API_BASE}/{path}",
            params=params,
            headers={"X-API-KEY": api_key},
            retries=1,
            expected=(200, 202),
        )
    except HttpError as exc:
        if exc.status == 401:
            record_status("hunter", False, "Hunter API key rejected")
        elif exc.status in (403, 429):  # 403 = rate limit, 429 = monthly usage limit
            with _lock:
                _paused_until = time.monotonic() + PAUSE_S
            log.warning("Hunter limit reached (HTTP %s); pausing Hunter calls for an hour", exc.status)
        else:
            log.warning("Hunter %s failed: %s", path, exc)
        return exc.status or 0, None
    try:
        body = resp.json()
    except ValueError:
        return 0, None
    return resp.status_code, body.get("data") if isinstance(body, dict) else None


def _remaining(kind: str, api_key: str) -> int | None:
    """Remaining monthly allowance for ``kind`` ("searches" | "verifications"); None if unknown."""
    with _lock:
        fresh = _quota and time.monotonic() - _quota.get("checked", 0) < QUOTA_TTL_S
        if fresh:
            return _quota.get(kind)
    status, data = _request("account", {}, api_key)
    remaining: dict[str, int | None] = {"searches": None, "verifications": None}
    if status == 200 and data:
        requests = data.get("requests") or {}
        for k in remaining:
            info = requests.get(k) or {}
            if "available" in info:
                remaining[k] = max(0, int(info.get("available", 0)) - int(info.get("used", 0)))
    with _lock:
        _quota.update({"checked": time.monotonic(), **remaining})
    return remaining[kind]


def _consume(kind: str) -> None:
    with _lock:
        if isinstance(_quota.get(kind), int):
            _quota[kind] = max(0, _quota[kind] - 1)


def _allowed(kind: str, api_key: str) -> bool:
    with _lock:
        if time.monotonic() < _paused_until:
            return False
    left = _remaining(kind, api_key)
    if left is not None and left <= 0:
        log.info("Hunter %s quota exhausted for this period; skipping", kind)
        return False
    return True


def domain_search(domain: str, *, limit: int = 10) -> dict[str, Any] | None:
    """Hunter domain search: ``{"domain", "organization", "pattern", "emails": [{"value", "type",
    "confidence", "first_name", "last_name", "position", "linkedin", "sources": [...]}, ...], ...}``."""
    api_key = _api_key()
    d = normalize_domain(domain)
    if not api_key or not d or "." not in d:
        return None
    hit, value = _cached("domain", d)
    if hit:
        return value
    if not _allowed("searches", api_key):
        return None
    status, data = _request("domain-search", {"domain": d, "limit": max(1, min(limit, 100))}, api_key)
    if status != 200:
        return None
    _consume("searches")
    _store("domain", d, data)
    return data


def email_verifier(email: str) -> dict[str, Any] | None:
    """Hunter email verifier: ``{"status": valid|invalid|accept_all|webmail|disposable|unknown,
    "result": deliverable|undeliverable|risky, "score", "email", "sources": [...], ...}``.
    Returns None while Hunter is still verifying (HTTP 202) — try again later."""
    api_key = _api_key()
    address = (email or "").strip().lower()
    if not api_key or "@" not in address:
        return None
    hit, value = _cached("verify", address)
    if hit:
        return value
    if not _allowed("verifications", api_key):
        return None
    status, data = _request("email-verifier", {"email": address}, api_key)
    if status == 202:
        _consume("verifications")
        return None
    if status != 200:
        return None
    _consume("verifications")
    _store("verify", address, data)
    return data


def test_connection() -> tuple[bool, str]:
    """``/account`` is free: shows the plan and remaining quota."""
    api_key = _api_key()
    if not api_key:
        return False, "Hunter is not configured (API key required)"
    status, data = _request("account", {}, api_key)
    if status == 401:
        return False, "Hunter API key rejected"
    if status != 200 or not data:
        return False, f"Could not reach Hunter (status {status or 'network error'})"
    requests = data.get("requests") or {}

    def left(k: str) -> str:
        info = requests.get(k) or {}
        if "available" not in info:
            return "?"
        return str(max(0, int(info.get("available", 0)) - int(info.get("used", 0))))

    plan = data.get("plan_name") or "plan"
    return True, f"Connected ({plan}) — {left('searches')} searches and {left('verifications')} verifications left"
