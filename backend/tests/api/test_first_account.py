"""First-account setup: without SETUP_TOKEN, only a browser on this computer may create the owner account."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import reset_settings_cache
from app.main import create_app

BODY = {"email": "owner@example.com", "password": "correct-horse-battery"}
CSRF = {"X-Atlas-CSRF": "1"}


@pytest.fixture
def no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SETUP_TOKEN", "")
    reset_settings_cache()


def _client(peer: str, base_url: str) -> TestClient:
    return TestClient(create_app(), client=(peer, 50123), base_url=base_url)


def test_local_browser_can_set_up_without_token(no_token: None) -> None:
    with _client("127.0.0.1", "http://127.0.0.1:8000") as c:
        assert c.get("/api/auth/setup-status").json() == {"needs_setup": True, "setup_token_required": False}
        assert c.post("/api/auth/setup", json=BODY, headers=CSRF).status_code == 200


@pytest.mark.parametrize(("peer", "base_url", "extra"), [
    ("203.0.113.7", "http://atlas.example.com", {}),                  # exposed directly to the internet
    ("172.18.0.1", "http://localhost:8000", {}),                       # Docker bridge network
    ("127.0.0.1", "https://atlas.example.com", {}),                    # reverse proxy keeping the public Host
    ("127.0.0.1", "http://127.0.0.1:8000", {"X-Forwarded-For": "203.0.113.7"}),  # proxy on this machine
    ("127.0.0.1", "http://127.0.0.1:8000", {"X-Real-IP": "203.0.113.7"}),
    ("127.0.0.1", "http://127.0.0.1:8000", {"Forwarded": "for=203.0.113.7"}),
])
def test_remote_visitor_cannot_claim_owner_without_token(no_token: None, peer: str, base_url: str,
                                                         extra: dict[str, str]) -> None:
    with _client(peer, base_url) as c:
        assert c.get("/api/auth/setup-status", headers=extra).json()["setup_token_required"] is True
        r = c.post("/api/auth/setup", json=BODY, headers={**CSRF, **extra})
        assert r.status_code == 403
        assert "SETUP_TOKEN" in r.json()["detail"]


def test_token_lets_a_remote_owner_set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SETUP_TOKEN", "s3cret-setup-token")
    reset_settings_cache()
    with _client("203.0.113.7", "https://atlas.example.com") as c:
        assert c.post("/api/auth/setup", json=BODY, headers=CSRF).status_code == 403
        ok = c.post("/api/auth/setup", json={**BODY, "setup_token": "s3cret-setup-token"}, headers=CSRF)
        assert ok.status_code == 200
