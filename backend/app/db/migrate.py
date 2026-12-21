"""Schema management: Alembic migrations in dev/prod, plain create_all for the test suite.

``upgrade_to_head`` is safe to call from both the API and the worker on every start:
- no migration scripts yet          -> create_all (early development)
- fresh database                     -> alembic upgrade head
- tables exist but no alembic stamp  -> verify nothing is missing, then stamp head (databases created
                                        by create_all before migrations existed)
"""

from __future__ import annotations

import fcntl
import logging
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

log = logging.getLogger("atlas.db")
BACKEND_DIR = Path(__file__).resolve().parents[2]


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return cfg


def has_migrations(cfg: Config | None = None) -> bool:
    try:
        return ScriptDirectory.from_config(cfg or alembic_config()).get_current_head() is not None
    except Exception:  # pragma: no cover - missing/broken migrations dir
        return False


@contextmanager
def _migration_lock():
    """Serialise schema changes between the API and worker processes starting at the same time.

    A file lock covers processes sharing the data directory (local, docker volume); PostgreSQL additionally
    takes a transaction-level advisory lock inside ``upgrade_to_head``."""
    from app.config import get_settings

    path = Path(get_settings().data_dir) / ".migrate.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def upgrade_to_head(engine: Engine) -> None:
    with _migration_lock():
        _upgrade_to_head(engine)


def _upgrade_to_head(engine: Engine) -> None:
    from sqlalchemy import text

    from app.models import Base

    cfg = alembic_config()
    if not has_migrations(cfg):
        Base.metadata.create_all(engine)
        return
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(727274)"))  # arbitrary app-wide key
        existing = set(inspect(conn).get_table_names())
        cfg.attributes["connection"] = conn
        if existing and "alembic_version" not in existing:
            missing = set(Base.metadata.tables) - existing
            if missing:
                raise RuntimeError(
                    f"Database has tables but no migration history and is missing {sorted(missing)}. "
                    "Back it up and recreate it, or stamp it manually."
                )
            log.warning("database predates migrations; stamping it at head")
            command.stamp(cfg, "head")
        else:
            command.upgrade(cfg, "head")
