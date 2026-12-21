"""Audit log, agent activity events and notifications.

These helpers write in their *own* short transaction (``session_scope``) unless a
session is passed, so that activity is recorded even if the caller later rolls back.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import in_session_scope, run_outside_transaction, session_scope
from app.models import AgentEvent, AuditLog, Notification, Severity

log = logging.getLogger("atlas.activity")


def audit(
    actor: str,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    details: dict[str, Any] | None = None,
    ip: str | None = None,
    db: Session | None = None,
) -> None:
    """Append-only audit record (logins, approvals, submissions, sends, settings changes)."""
    row = AuditLog(
        actor=actor, action=action, entity_type=entity_type, entity_id=entity_id, details=details or {}, ip=ip
    )
    if db is not None:
        db.add(row)
        db.flush()
        return

    def _write() -> None:
        with session_scope() as s:
            s.add(row)

    run_outside_transaction(_write)


def emit(
    agent: str,
    message: str,
    *,
    level: str = "info",
    task_id: int | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Record an agent activity event (streamed live to the Agent Activity page)."""
    log.log(logging.WARNING if level in ("warn", "error") else logging.INFO, "[%s] %s", agent, message)

    def _write() -> None:
        try:
            with session_scope() as s:
                s.add(
                    AgentEvent(
                        agent=agent,
                        message=message[:2000],
                        level=level,
                        task_id=task_id,
                        entity_type=entity_type,
                        entity_id=entity_id,
                        data=data or {},
                    )
                )
        except Exception:  # pragma: no cover - activity logging must never break a task
            log.exception("failed to record agent event")

    run_outside_transaction(_write)


def notify(
    kind: str,
    title: str,
    body: str = "",
    *,
    severity: Severity | str = Severity.INFO,
    entity_type: str | None = None,
    entity_id: int | None = None,
    action_url: str | None = None,
    dedupe_key: str | None = None,
    dedupe_hours: float = 24,
    db: Session | None = None,
) -> Notification | None:
    """Create an in-app notification and enqueue external delivery (Telegram/email) per preferences.

    ``dedupe_key`` suppresses repeats of the same notification within ``dedupe_hours``.
    """

    def _create(s: Session) -> Notification | None:
        if dedupe_key:
            since = datetime.now(UTC) - timedelta(hours=dedupe_hours)
            exists = s.scalar(
                select(Notification.id).where(Notification.dedupe_key == dedupe_key, Notification.ts >= since)
            )
            if exists:
                return None
        n = Notification(
            kind=kind,
            title=title[:300],
            body=body,
            severity=str(severity),
            entity_type=entity_type,
            entity_id=entity_id,
            action_url=action_url,
            dedupe_key=dedupe_key,
        )
        s.add(n)
        s.flush()
        return n

    if db is not None:
        n = _create(db)
    elif in_session_scope():
        # Inside another write transaction: create it right after that transaction ends (see run_outside_transaction).
        run_outside_transaction(lambda: notify(
            kind, title, body, severity=severity, entity_type=entity_type, entity_id=entity_id,
            action_url=action_url, dedupe_key=dedupe_key, dedupe_hours=dedupe_hours,
        ))
        return None
    else:
        with session_scope() as s:
            n = _create(s)
    if n is not None and str(severity) != Severity.INFO.value:
        # External delivery happens in the worker so the caller never blocks on network I/O.
        from app.orchestrator.queue import enqueue  # local import: avoid cycle

        try:
            enqueue(
                "notifications.deliver",
                {"notification_id": n.id},
                agent="notifier",
                dedupe_key=f"notify:{n.id}",
                db=db,
            )
        except Exception:  # pragma: no cover
            log.exception("could not enqueue notification delivery")
    return n
