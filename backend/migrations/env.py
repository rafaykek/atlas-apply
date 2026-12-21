"""Alembic environment: uses Atlas Apply' engine and model metadata. SQLite uses batch mode for ALTERs."""

from __future__ import annotations

from alembic import context

from app.db import get_engine
from app.models import Base

config = context.config
target_metadata = Base.metadata


def _configure(connection=None, url=None) -> None:
    is_sqlite = (connection.dialect.name if connection is not None else str(url)).startswith("sqlite")
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        render_as_batch=is_sqlite,
        compare_type=True,
        literal_binds=connection is None,
    )


def run_migrations_offline() -> None:
    from app.config import get_settings

    _configure(url=get_settings().resolved_database_url)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:  # called programmatically from app.db.migrate with an open connection
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
        return
    with get_engine().connect() as conn:
        _configure(connection=conn)
        with context.begin_transaction():
            context.run_migrations()
        conn.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
