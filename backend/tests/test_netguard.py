"""SSRF guard: untrusted links may only reach public internet addresses (app/core/netguard.py)."""

from __future__ import annotations

import socket

import httpx
import pytest
import respx

from app.config import reset_settings_cache
from app.core import netguard
from app.core.http import BlockedDestination, PoliteHttp


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOW_PRIVATE_NETWORK", raising=False)
    reset_settings_cache()
    netguard.clear_cache()


def _resolve_to(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, str]) -> None:
    def fake(host: str, port: int, *a: object, **k: object) -> list:
        if host not in mapping:
            raise socket.gaierror("unknown host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], port))]

    monkeypatch.setattr(netguard, "_getaddrinfo", fake)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:5432/",
    "http://localhost:8000/api/settings",
    "http://printer.local/",
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata endpoint
    "http://10.0.0.1/",
    "http://192.168.1.1/admin",
    "http://172.16.5.4/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://0.0.0.0/",
    "file:///etc/passwd",
    "ftp://example.com/",
    "http:///nohost",
])
def test_blocks_local_and_non_http(url: str) -> None:
    assert netguard.blocked_reason(url)


def test_allows_public_ip_and_names(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, {"jobs.example-employer.com": "93.184.215.14"})
    assert netguard.blocked_reason("https://93.184.215.14/careers") is None
    assert netguard.blocked_reason("https://jobs.example-employer.com/apply/42") is None


def test_blocks_names_that_resolve_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, {"innocent-looking.example.com": "10.1.2.3"})
    reason = netguard.blocked_reason("https://innocent-looking.example.com/job")
    assert reason and "private" in reason


def test_unresolvable_names_pass_because_nothing_can_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, {})
    assert netguard.blocked_reason("https://no-such-host.invalid/") is None


def test_opt_in_allows_private_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "true")
    reset_settings_cache()
    assert netguard.blocked_reason("http://127.0.0.1:8123/") is None
    assert netguard.blocked_reason("file:///etc/passwd")  # never a non-http scheme


def test_http_client_refuses_internal_targets() -> None:
    http = PoliteHttp()
    with respx.mock(assert_all_called=False) as router:
        route = router.get("http://127.0.0.1:9/secret").respond(200, text="internal")
        with pytest.raises(BlockedDestination):
            http.get("http://127.0.0.1:9/secret", retries=0)
        assert not route.called


def test_http_client_checks_every_redirect_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, {"jobs.example-employer.com": "93.184.215.14"})
    http = PoliteHttp()
    monkeypatch.setattr(http, "_throttle", lambda host: None)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://jobs.example-employer.com/apply").respond(
            302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        inner = router.get("http://169.254.169.254/latest/meta-data/").respond(200, text="credentials")
        with pytest.raises(BlockedDestination):
            http.get("https://jobs.example-employer.com/apply", retries=0)
        assert not inner.called


def test_form_extraction_refuses_internal_links() -> None:
    from app.automation.forms import extract_form

    schema = extract_form("http://127.0.0.1:8000/api/settings", "assisted")
    assert schema.fields == []
    assert any("won't open this link" in n for n in schema.notes)


def test_httpx_hook_is_installed() -> None:
    assert PoliteHttp().client.event_hooks["request"], "every request must pass the destination guard"
    assert isinstance(PoliteHttp().client, httpx.Client)
