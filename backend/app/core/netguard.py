"""Outbound destination guard (SSRF protection).

Job posts, company pages and emails are untrusted, and the URLs in them are fetched by the HTTP client and
opened by the browser agent. Without a guard, a posting could point Atlas Apply at the machine it runs on or at
the local network (a router admin page, a cloud metadata endpoint, a database's HTTP port).

``blocked_reason(url)`` returns why a URL must not be fetched, or ``None`` when it may be. Only http(s) URLs
whose host resolves exclusively to public (globally routable) addresses pass. Set ``ALLOW_PRIVATE_NETWORK=true``
only to reach a service on your own network on purpose (the offline test suite does this for its mock ATS).

Limit: the check resolves the name before the connection does, so a DNS server that answers differently the
second time (DNS rebinding) could still slip through. Redirects are checked hop by hop by the HTTP client.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from urllib.parse import urlsplit

from app.config import get_settings

_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_CACHE_TTL = 300.0
_cache: dict[str, tuple[float, str | None]] = {}
_lock = threading.Lock()
_getaddrinfo = socket.getaddrinfo  # indirection so tests can stub name resolution for the guard alone


def _address_reason(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "a loopback address (this computer)"
    if ip.is_link_local:
        return "a link-local address (e.g. a cloud metadata endpoint)"
    if ip.is_private:
        return "a private-network address"
    if ip.is_multicast or ip.is_unspecified or ip.is_reserved or not ip.is_global:
        return "a non-public address"
    return None


def _resolve_reason(host: str, port: int) -> str | None:
    now = time.monotonic()
    key = f"{host}:{port}"
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]
    try:
        infos = _getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        reason = None  # unresolvable: the connection itself will fail, nothing can be reached
    else:
        reason = None
        for info in infos:
            r = _address_reason(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
            if r:
                reason = f"{host} resolves to {r}"
                break
    with _lock:
        _cache[key] = (now, reason)
    return reason


def blocked_reason(url: str) -> str | None:
    """Why ``url`` must not be fetched or opened, or ``None`` if it is a public http(s) destination."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "not a valid URL"
    if parts.scheme not in ("http", "https"):
        return f"only http and https links are opened (got {parts.scheme or 'no scheme'!r})"
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        return "the link has no host"
    if get_settings().allow_private_network:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        r = _address_reason(ip)
        return f"{host} is {r}" if r else None
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        return f"{host} is a local host name"
    return _resolve_reason(host, port or (443 if parts.scheme == "https" else 80))


def clear_cache() -> None:
    with _lock:
        _cache.clear()
