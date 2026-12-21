"""Shared outbound HTTP client: polite (per-host rate limits, robots.txt), resilient (retries with
exponential backoff + jitter on 429/5xx/network errors), and observable.

Use ``get_http()`` everywhere instead of constructing httpx clients ad hoc.
"""

from __future__ import annotations

import logging
import random
import ssl
import threading
import time
import urllib.robotparser
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings

log = logging.getLogger("atlas.http")

# Minimum seconds between requests to the same host. Unlisted hosts use DEFAULT_INTERVAL.
DEFAULT_INTERVAL = 1.0
HOST_INTERVALS: dict[str, float] = {
    "boards-api.greenhouse.io": 0.25,
    "api.lever.co": 0.25,
    "api.ashbyhq.com": 0.25,
    "remoteok.com": 5.0,
    "remotive.com": 5.0,
    "himalayas.app": 1.0,
    "hn.algolia.com": 0.25,
    "www.arbeitnow.com": 2.0,
    "www.arbeitnow.co.uk": 2.0,
    "www.arbeitnow.de": 2.0,
    "jobicy.com": 3.0,
    "api.github.com": 1.0,
    "apply.workable.com": 3.0,  # rate-limits bursts (HTTP 429)
    "www.workable.com": 3.0,
    "api.smartrecruiters.com": 1.0,
    "www.ecb.europa.eu": 2.0,
    "assets.publishing.service.gov.uk": 2.0,
    "ind.nl": 2.0,
}


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RobotsDisallowed(HttpError):
    pass


class BlockedDestination(HttpError):
    """The URL (or a redirect hop) points at this computer, the local network or a non-http scheme."""


def _guard_request(request: httpx.Request) -> None:
    """httpx request hook: runs before every request, including each redirect hop."""
    from app.core.netguard import blocked_reason

    reason = blocked_reason(str(request.url))
    if reason:
        raise BlockedDestination(f"Blocked request to {request.url.host}: {reason}")


GUARD_HOOKS = {"request": [_guard_request]}


def _tls_context() -> ssl.SSLContext | bool:
    """Verify TLS against the operating system's trust store (macOS Keychain / Linux CA bundle) when the
    ``truststore`` package is available — some sites (e.g. ecb.europa.eu) chain to CAs missing from certifi.
    Verification is never disabled."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # pragma: no cover - fall back to httpx's certifi bundle
        return True


class PoliteHttp:
    def __init__(self) -> None:
        settings = get_settings()
        self.client = httpx.Client(
            headers={"User-Agent": settings.http_user_agent, "Accept-Language": "en"},
            verify=_tls_context(),
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
            event_hooks=GUARD_HOOKS,
        )
        self._lock = threading.Lock()
        self._next_allowed: dict[str, float] = {}
        self._robots: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}

    # -- politeness ---------------------------------------------------------------
    def _throttle(self, host: str) -> None:
        interval = HOST_INTERVALS.get(host, DEFAULT_INTERVAL)
        with self._lock:
            now = time.monotonic()
            ready_at = max(now, self._next_allowed.get(host, 0.0))
            self._next_allowed[host] = ready_at + interval
        delay = ready_at - now
        if delay > 0:
            time.sleep(delay)

    def robots_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        cached = self._robots.get(base)
        if cached is None or time.time() - cached[0] > 6 * 3600:
            rp: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                resp = self.client.get(base + "/robots.txt", timeout=10)
                if resp.status_code >= 400:
                    rp = None  # no robots.txt -> allowed
                else:
                    assert rp is not None
                    rp.parse(resp.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self._robots[base] = (time.time(), rp)
            cached = self._robots[base]
        rp = cached[1]
        return True if rp is None else rp.can_fetch(get_settings().http_user_agent, url)

    # -- requests ---------------------------------------------------------------------
    def request(
        self,
        method: str,
        url: str,
        *,
        respect_robots: bool = False,
        retries: int = 3,
        expected: tuple[int, ...] = (200,),
        **kwargs: Any,
    ) -> httpx.Response:
        """Perform a request. ``respect_robots`` should be True for crawling arbitrary websites
        (career pages, team pages); official APIs/feeds intended for programmatic use don't need it."""
        if respect_robots and not self.robots_allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        host = urlparse(url).netloc
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            self._throttle(host)
            try:
                resp = self.client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:  # network error / timeout
                last_exc = exc
                log.warning("http %s %s failed (%s), attempt %d", method, url, exc, attempt + 1)
            else:
                if resp.status_code in expected:
                    return resp
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    retry_after = resp.headers.get("retry-after")
                    wait = float(retry_after) if retry_after and retry_after.isdigit() else None
                    self._sleep_backoff(attempt, wait)
                    continue
                raise HttpError(f"{method} {url} -> HTTP {resp.status_code}", status=resp.status_code)
            if attempt < retries:
                self._sleep_backoff(attempt)
        raise HttpError(f"{method} {url} failed after {retries + 1} attempts: {last_exc}")

    @staticmethod
    def _sleep_backoff(attempt: int, retry_after: float | None = None) -> None:
        delay = retry_after if retry_after is not None else min(60.0, (2**attempt) + random.uniform(0, 1))
        time.sleep(min(delay, 120.0))

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        return self.request("GET", url, **kwargs).json()

    def post_json(self, url: str, json: Any, **kwargs: Any) -> Any:
        return self.request("POST", url, json=json, **kwargs).json()


_http: PoliteHttp | None = None
_http_lock = threading.Lock()


def get_http() -> PoliteHttp:
    global _http
    with _http_lock:
        if _http is None:
            _http = PoliteHttp()
        return _http
