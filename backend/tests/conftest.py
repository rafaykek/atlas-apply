"""Shared pytest fixtures.

Every test gets an isolated SQLite database in a temp dir and a seeded knowledge base. No test may
contact Anthropic or submit/send anything real: the LLM is replaced by ``FakeLLM`` where needed and
network tests are marked ``live``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("ENVIRONMENT", "test")
os.environ["ANTHROPIC_API_KEY"] = ""  # never call the real API from tests


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    data_dir = tmp_path / "data"
    (data_dir / "candidate").mkdir(parents=True)
    # the fictional example person's CV (app/profile/example_profile.py); never a real person's file
    src = Path(__file__).resolve().parent / "fixtures" / "example_cv.pdf"
    (data_dir / "candidate" / "master_cv_v1.pdf").write_bytes(src.read_bytes())
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{data_dir / 'test.db'}")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-pytest-only-0123456789")
    monkeypatch.setenv("SUBMISSION_DRY_RUN", "true")
    monkeypatch.setenv("ENVIRONMENT", "test")
    # Never let real credentials (from .env, the shell, or an `ant auth login` profile) reach tests.
    monkeypatch.setenv("ATLAS_ENV_FILE", "")
    for var in (
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "SMTP_HOST", "SMTP_USERNAME",
        "SMTP_PASSWORD", "IMAP_HOST", "IMAP_USERNAME", "IMAP_PASSWORD", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
        "HUNTER_API_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD", "SETUP_TOKEN", "ENCRYPTION_KEY", "EMBEDDED_WORKER",
        "LLM_BACKEND", "CLAUDE_CODE_PATH",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("app.llm.client._profile_available", lambda: False)
    # Never reach the developer's real Claude Code (it would use their sign-in and plan usage).
    monkeypatch.setattr("app.llm.claude_code.find_cli", lambda: None)
    # The SSRF guard resolves host names; offline tests must not depend on real DNS (some made-up test domains
    # really resolve to 127.0.0.1). Every name resolves to a public address (example.com's) unless a test says
    # otherwise; IP literals and local names are still checked as written.
    import socket

    from app.core import netguard

    netguard.clear_cache()
    monkeypatch.setattr(netguard, "_getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))])
    from app.config import reset_settings_cache
    from app.db import init_db, reset_engine

    reset_settings_cache()
    reset_engine()
    init_db()
    from app.profile import service as profile_service

    profile_service._profile_block_cached.cache_clear()
    from app.bootstrap import bootstrap

    bootstrap()
    yield
    reset_engine()
    reset_settings_cache()


@pytest.fixture
def db():
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    """Authenticated TestClient (owner) that sends the CSRF header automatically."""
    from fastapi.testclient import TestClient

    from app.config import reset_settings_cache
    from app.main import create_app

    monkeypatch.setenv("SETUP_TOKEN", "test-setup-token")  # TestClient isn't a direct local browser
    reset_settings_cache()
    app = create_app()
    with TestClient(app) as c:
        c.headers.update({"X-Atlas-CSRF": "1"})
        r = c.post("/api/auth/setup", json={"email": "owner@example.com", "password": "correct-horse-battery",
                                            "setup_token": "test-setup-token"})
        assert r.status_code == 200, r.text
        yield c


class FakeLLM:
    """Deterministic stand-in for app.llm.client.LLM in tests.

    ``responses`` maps a purpose prefix to either a Pydantic instance / dict (structured) or a
    (text, sources) tuple (text/research). Calls are recorded in ``calls``.
    """

    def __init__(self, responses: dict[str, Any] | None = None):
        self.responses = responses or {}
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def available() -> bool:
        return True

    def _lookup(self, purpose: str) -> Any:
        for prefix, value in self.responses.items():
            if purpose.startswith(prefix):
                return value
        raise AssertionError(f"FakeLLM has no response for purpose={purpose!r}")

    def structured(self, *, purpose: str, schema: Any, **kwargs: Any) -> Any:
        self.calls.append({"purpose": purpose, "schema": schema, **kwargs})
        value = self._lookup(purpose)
        if callable(value):
            value = value(**kwargs)
        return value if isinstance(value, schema) else schema.model_validate(value)

    def text(self, *, purpose: str, **kwargs: Any) -> tuple[str, list[dict[str, str]]]:
        self.calls.append({"purpose": purpose, **kwargs})
        return self._lookup(purpose)

    def research(self, *, purpose: str, schema: Any, **kwargs: Any) -> tuple[Any, list[dict[str, str]], str]:
        self.calls.append({"purpose": purpose, "schema": schema, **kwargs})
        value = self._lookup(purpose)
        structured, sources, notes = value
        if not isinstance(structured, schema):
            structured = schema.model_validate(structured)
        return structured, sources, notes

    def remaining_web_searches(self) -> int:
        return 50

    def check_budget(self) -> None:
        return None


@pytest.fixture
def fake_llm():
    return FakeLLM


def make_ctx(kind: str = "test.task", agent: str = "test", payload: dict | None = None, llm: Any = None):
    """Build a TaskContext for calling handlers directly in unit tests."""
    from app.orchestrator.context import TaskContext
    from app.orchestrator.queue import enqueue

    task_id = enqueue(kind, payload or {}, agent=agent)
    ctx = TaskContext(task_id=task_id, kind=kind, agent=agent, payload=payload or {}, attempt=1, worker_id="test")
    if llm is not None:
        ctx._llm = llm
    return ctx
