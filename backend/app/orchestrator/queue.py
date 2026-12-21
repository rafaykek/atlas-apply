"""Durable, DB-backed task queue (works on SQLite and PostgreSQL).

Guarantees
* At-least-once execution with leases: a crashed worker's tasks are re-queued when the lease expires.
* No duplicate active work: ``dedupe_key`` + partial unique index => at most one queued/running task per key.
* Retries with exponential backoff + jitter; tasks that exhaust attempts become ``dead`` (visible in UI).
* Fencing: completion is only recorded by the worker/attempt that currently holds the lease.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Task, TaskStatus

log = logging.getLogger("atlas.queue")

ACTIVE = (TaskStatus.QUEUED.value, TaskStatus.RUNNING.value)
DEFERRED_PREFIX = "deferred:"  # ``defer`` stores the reason in ``Task.error`` behind this prefix
USER_PRIORITY = 10  # work the user asked for runs before background work that is due at the same time


def _now() -> datetime:
    return datetime.now(UTC)


def enqueue(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    agent: str | None = None,
    dedupe_key: str | None = None,
    priority: int | None = None,
    run_at: datetime | None = None,
    max_attempts: int | None = None,
    timeout_s: int | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    title: str | None = None,
    db: Session | None = None,
) -> int:
    """Queue a task and return its id. If an active task with the same ``dedupe_key`` exists,
    its id is returned instead and nothing new is created."""
    from app.orchestrator.registry import TASKS  # late import (registry imports agents)

    spec = TASKS.get(kind)
    values = dict(
        kind=kind,
        agent=agent or (spec.agent if spec else kind.split(".")[0]),
        payload=payload or {},
        priority=priority if priority is not None else (spec.priority if spec else 0),
        run_at=run_at or _now(),
        max_attempts=max_attempts or (spec.max_attempts if spec else 3),
        timeout_s=timeout_s or (spec.timeout_s if spec else 600),
        dedupe_key=dedupe_key,
        entity_type=entity_type,
        entity_id=entity_id,
        title=title,
    )

    def _do(s: Session) -> int:
        if dedupe_key:
            existing = s.scalar(select(Task.id).where(Task.dedupe_key == dedupe_key, Task.status.in_(ACTIVE)))
            if existing:
                return existing
        task = Task(**values)
        try:
            with s.begin_nested():
                s.add(task)
                s.flush()
        except IntegrityError:
            existing = s.scalar(select(Task.id).where(Task.dedupe_key == dedupe_key, Task.status.in_(ACTIVE)))
            if existing:
                return existing
            raise
        return task.id

    if db is not None:
        return _do(db)
    with session_scope() as s:
        return _do(s)


def expedite(
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
    *,
    now: bool = True,
    title: str | None = None,
    priority: int | None = None,
    drop_progress: Iterable[str] = (),
    db: Session | None = None,
) -> int | None:
    """Fold an explicit request into the task already queued under ``dedupe_key``.

    ``enqueue`` returns that task and ignores the new payload; a request the user makes on purpose must not be
    lost that way. Here the request's ``payload`` is merged into the queued task's (the request's values win),
    the ``drop_progress`` checkpoints are forgotten so the work is redone, and with ``now`` the task is due
    immediately (a deferred task stops waiting). Returns the task id, or None when no task with that key is
    queued; a running task is left alone, as its handler already has its payload."""

    def _do(s: Session) -> int | None:
        row = s.execute(
            select(Task.id, Task.payload, Task.progress, Task.error, Task.priority)
            .where(Task.dedupe_key == dedupe_key, Task.status == TaskStatus.QUEUED.value)
            .limit(1)
        ).first()
        if row is None:
            return None
        values: dict[str, Any] = {"payload": {**(row.payload or {}), **(payload or {})}}
        drop = set(drop_progress)
        if drop & set(row.progress or {}):
            values["progress"] = {k: v for k, v in (row.progress or {}).items() if k not in drop}
        if title:
            values["title"] = title
        if priority is not None and priority > (row.priority or 0):
            values["priority"] = priority
        if now:
            values["run_at"] = _now()
            if (row.error or "").startswith(DEFERRED_PREFIX):
                values["error"] = None
        res = s.execute(
            update(Task).where(Task.id == row.id, Task.status == TaskStatus.QUEUED.value).values(**values)
        )
        return row.id if res.rowcount == 1 else None  # claimed meanwhile: it is running now

    if db is not None:
        return _do(db)
    with session_scope() as s:
        return _do(s)


def wake_deferred(reason_contains: str, db: Session | None = None) -> int:
    """Make queued tasks that are waiting for a reason containing ``reason_contains`` due now (e.g. "budget" once
    the budgets are raised). A task whose reason still holds just defers again. Returns how many were woken."""

    def _do(s: Session) -> int:
        res = s.execute(
            update(Task)
            .where(Task.status == TaskStatus.QUEUED.value, Task.run_at > _now(),
                   Task.error.like(f"{DEFERRED_PREFIX}%{reason_contains}%"))
            .values(run_at=_now(), error=None)
        )
        return res.rowcount or 0

    if db is not None:
        return _do(db)
    with session_scope() as s:
        return _do(s)


def deferral_reason(task: Task) -> str | None:
    """Why a queued task is waiting on purpose (budget, plan usage limit, Claude busy…), or None."""
    error = task.error or ""
    if task.status != TaskStatus.QUEUED.value or not error.startswith(DEFERRED_PREFIX):
        return None
    return error[len(DEFERRED_PREFIX):].strip() or None


def claim(worker_id: str, kinds: set[str], now: datetime | None = None) -> Task | None:
    """Atomically claim the highest-priority due task among ``kinds`` (optimistic update)."""
    if not kinds:
        return None
    now = now or _now()
    with session_scope() as s:
        candidate_ids = s.scalars(
            select(Task.id)
            .where(Task.status == TaskStatus.QUEUED.value, Task.run_at <= now, Task.kind.in_(kinds))
            .order_by(Task.priority.desc(), Task.run_at.asc(), Task.id.asc())
            .limit(10)
        ).all()
        for tid in candidate_ids:
            task = s.get(Task, tid)
            if task is None:
                continue
            res = s.execute(
                update(Task)
                .where(Task.id == tid, Task.status == TaskStatus.QUEUED.value)
                .values(
                    status=TaskStatus.RUNNING.value,
                    worker_id=worker_id,
                    attempts=Task.attempts + 1,
                    started_at=now,
                    lease_until=now + timedelta(seconds=max(60, task.timeout_s + 60)),
                    error=None,
                )
            )
            if res.rowcount == 1:
                s.commit()
                claimed = s.get(Task, tid)
                s.refresh(claimed)
                s.expunge(claimed)
                return claimed
        return None


def _fenced(s: Session, task_id: int, worker_id: str, attempt: int):
    return update(Task).where(
        Task.id == task_id,
        Task.status == TaskStatus.RUNNING.value,
        Task.worker_id == worker_id,
        Task.attempts == attempt,
    )


def complete(task_id: int, worker_id: str, attempt: int, result: dict[str, Any] | None, cost_usd: float = 0) -> bool:
    with session_scope() as s:
        res = s.execute(
            _fenced(s, task_id, worker_id, attempt).values(
                status=TaskStatus.SUCCEEDED.value,
                result=result or {},
                finished_at=_now(),
                lease_until=None,
                cost_usd=Task.cost_usd + cost_usd,
            )
        )
        return res.rowcount == 1


def backoff_delay(attempt: int) -> timedelta:
    base = 30 * (2 ** max(0, attempt - 1))
    return timedelta(seconds=min(3600, base) + random.uniform(0, 15))


def fail(
    task_id: int, worker_id: str, attempt: int, error: str, *, retryable: bool, cost_usd: float = 0
) -> str:
    """Record a failure. Returns the resulting status ('queued' for retry or 'dead')."""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            return "missing"
        will_retry = retryable and task.attempts < task.max_attempts
        status = TaskStatus.QUEUED.value if will_retry else TaskStatus.DEAD.value
        values: dict[str, Any] = dict(
            status=status, error=error[:8000], lease_until=None, cost_usd=Task.cost_usd + cost_usd
        )
        if will_retry:
            values["run_at"] = _now() + backoff_delay(task.attempts)
        else:
            values["finished_at"] = _now()
        res = s.execute(_fenced(s, task_id, worker_id, attempt).values(**values))
        return status if res.rowcount == 1 else "stale"


def defer(task_id: int, worker_id: str, attempt: int, run_at: datetime, reason: str) -> bool:
    """Put a task back without consuming an attempt."""
    with session_scope() as s:
        res = s.execute(
            _fenced(s, task_id, worker_id, attempt).values(
                status=TaskStatus.QUEUED.value,
                run_at=run_at,
                attempts=Task.attempts - 1,
                lease_until=None,
                error=f"deferred: {reason}"[:2000],
            )
        )
        return res.rowcount == 1


def heartbeat(task_ids: list[int], worker_id: str, extend_s: int = 180) -> None:
    if not task_ids:
        return
    with session_scope() as s:
        s.execute(
            update(Task)
            .where(Task.id.in_(task_ids), Task.worker_id == worker_id, Task.status == TaskStatus.RUNNING.value)
            .values(lease_until=_now() + timedelta(seconds=extend_s))
        )


def save_progress(task_id: int, progress: dict[str, Any]) -> None:
    """Persist a resumable checkpoint (survives crashes; next attempt sees it in ctx.progress)."""
    with session_scope() as s:
        s.execute(update(Task).where(Task.id == task_id).values(progress=progress))


def recover_expired(now: datetime | None = None, skip_ids: set[int] | None = None) -> int:
    """Re-queue tasks whose lease expired (worker crashed / killed). Returns count recovered.

    ``skip_ids``: tasks the calling worker is still running (their lease is renewed by its heartbeat)."""
    now = now or _now()
    recovered = 0
    with session_scope() as s:
        expired = s.scalars(
            select(Task).where(Task.status == TaskStatus.RUNNING.value, Task.lease_until < now)
        ).all()
        for task in expired:
            if skip_ids and task.id in skip_ids:
                continue
            if task.attempts < task.max_attempts:
                task.status = TaskStatus.QUEUED.value
                task.run_at = now + backoff_delay(task.attempts)
                task.error = f"lease expired (worker {task.worker_id} stopped responding); retrying"
            else:
                task.status = TaskStatus.DEAD.value
                task.finished_at = now
                task.error = f"lease expired after {task.attempts} attempts"
            task.lease_until = None
            recovered += 1
    if recovered:
        log.warning("recovered %d expired task lease(s)", recovered)
    return recovered


def cancel(task_id: int) -> bool:
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None:
            return False
        if task.status == TaskStatus.QUEUED.value:
            task.status = TaskStatus.CANCELLED.value
            task.finished_at = _now()
            return True
        if task.status == TaskStatus.RUNNING.value:
            task.progress = {**(task.progress or {}), "cancel_requested": True}
            return True
        return False


def retry(task_id: int) -> bool:
    """Manually re-queue a dead/cancelled task (from the Agent Activity page)."""
    with session_scope() as s:
        task = s.get(Task, task_id)
        if task is None or task.status in ACTIVE:
            return False
        if task.dedupe_key and s.scalar(
            select(Task.id).where(Task.dedupe_key == task.dedupe_key, Task.status.in_(ACTIVE))
        ):
            return False
        task.status = TaskStatus.QUEUED.value
        task.run_at = _now()
        task.max_attempts = task.attempts + max(1, task.max_attempts - task.attempts, 2)
        task.error = None
        task.finished_at = None
        return True


def is_cancel_requested(task_id: int) -> bool:
    with session_scope() as s:
        task = s.get(Task, task_id)
        return bool(task and (task.progress or {}).get("cancel_requested"))
