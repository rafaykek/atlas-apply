"""Database engine + session management (synchronous SQLAlchemy 2.0).

Sync sessions are used everywhere (API runs `def` endpoints in a threadpool, the
worker runs handlers in threads). See DECISIONS.md (ADR-004).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        url = settings.resolved_database_url
        if url.startswith("sqlite"):
            _engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})
            _configure_sqlite(_engine)
        else:
            _engine = create_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)
    return _engine


def SessionLocal() -> Session:  # noqa: N802 - factory mimics sessionmaker
    if _SessionLocal is None:
        get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


_scope = threading.local()


def in_session_scope() -> bool:
    """True while this thread is inside ``session_scope`` (possibly holding a write transaction)."""
    return getattr(_scope, "depth", 0) > 0


def run_outside_transaction(fn: Callable[[], None]) -> None:
    """Run ``fn`` now, or — if this thread is inside ``session_scope`` — right after the outermost scope ends.

    Side writes (activity events, audit rows, notifications) open their own session. Inside another open write
    transaction that would block on SQLite's single-writer lock until ``busy_timeout``; deferring avoids it and
    still records the event when the surrounding work fails (it runs after commit *or* rollback).
    """
    if in_session_scope():
        _scope.deferred = [*getattr(_scope, "deferred", []), fn]
    else:
        fn()


def _run_deferred() -> None:
    while pending := getattr(_scope, "deferred", []):
        _scope.deferred = []
        for fn in pending:
            try:
                fn()
            except Exception:  # pragma: no cover - side writes must never break the caller
                logging.getLogger("atlas.db").exception("deferred write failed")


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commits on success, rolls back on error."""
    _scope.depth = getattr(_scope, "depth", 0) + 1
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        _scope.depth -= 1
        if _scope.depth == 0:
            _run_deferred()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def reset_engine() -> None:
    """Used by tests to point at a fresh database."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def init_db() -> None:
    """Bring the schema up to date. Tests (ENVIRONMENT=test) use create_all for speed; everything else runs
    Alembic migrations (see app.db.migrate)."""
    from app.models import Base  # noqa: WPS433 - import registers all models

    if get_settings().environment == "test":
        Base.metadata.create_all(get_engine())
        return
    from app.db.migrate import upgrade_to_head

    upgrade_to_head(get_engine())
