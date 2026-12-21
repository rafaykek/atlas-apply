"""Agent activity feed (+ SSE live stream), task queue, per-agent status and schedules."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.db import SessionLocal
from app.models import AgentEvent, LLMCall, Schedule, Task, TaskStatus
from app.orchestrator import queue
from app.orchestrator.kinds import AGENTS
from app.orchestrator.scheduler import Scheduler
from app.schemas.common import Paged, TaskRef, split_csv
from app.schemas.inputs import EnabledIn
from app.schemas.ops import ActivityOut, AgentEventOut, AgentStatus, ScheduleOut, TaskOut

router = APIRouter(prefix="/api", tags=["activity"])

POLL_SECONDS = 1.0
PING_SECONDS = 15.0
STREAM_BATCH = 200


# --- activity feed -----------------------------------------------------------------------------------------------------


@router.get("/activity", response_model=ActivityOut)
def activity(
    db: DB,
    user: CurrentUser,
    agent: str | None = None,
    level: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    after_id: int | None = None,
    before_id: int | None = None,  # page back through history
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ActivityOut:
    # Snapshot the cursor first so events inserted while we query are delivered by the next poll/stream.
    last_id = int(db.scalar(select(func.max(AgentEvent.id))) or 0)
    conds = [AgentEvent.id <= last_id]
    if agents := split_csv(agent):
        conds.append(AgentEvent.agent.in_(agents))
    if levels := split_csv(level):
        conds.append(AgentEvent.level.in_(levels))
    if entity_type:
        conds.append(AgentEvent.entity_type == entity_type)
    if entity_id is not None:
        conds.append(AgentEvent.entity_id == entity_id)
    if after_id is not None:
        conds.append(AgentEvent.id > after_id)
    if before_id is not None:
        conds.append(AgentEvent.id < before_id)
    rows = db.scalars(select(AgentEvent).where(*conds).order_by(AgentEvent.id.desc()).limit(limit)).all()
    return ActivityOut(items=[AgentEventOut.model_validate(r) for r in rows], last_id=last_id)


def _events_after(cursor: int, limit: int = STREAM_BATCH) -> list[dict[str, Any]]:
    """Runs in a worker thread with its own short-lived session (never the request's)."""
    with SessionLocal() as s:
        rows = s.scalars(select(AgentEvent).where(AgentEvent.id > cursor).order_by(AgentEvent.id).limit(limit)).all()
        return [AgentEventOut.model_validate(r).model_dump(mode="json") for r in rows]


class _Disconnectable(Protocol):
    async def is_disconnected(self) -> bool: ...


async def agent_event_stream(
    request: _Disconnectable,
    after_id: int,
    *,
    poll_seconds: float = POLL_SECONDS,
    ping_seconds: float = PING_SECONDS,
) -> AsyncIterator[str]:
    """SSE body: ``event: agent_event`` per new AgentEvent, a ``: ping`` comment every ``ping_seconds``;
    ends when the client disconnects."""
    cursor = after_id
    last_ping = time.monotonic()
    yield "retry: 3000\n\n"
    while not await request.is_disconnected():
        events = await run_in_threadpool(_events_after, cursor)
        for event in events:
            cursor = event["id"]
            yield f"id: {cursor}\nevent: agent_event\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"
        if time.monotonic() - last_ping >= ping_seconds:
            last_ping = time.monotonic()
            yield ": ping\n\n"
        if len(events) < STREAM_BATCH:
            await asyncio.sleep(poll_seconds)


@router.get("/activity/stream")
def activity_stream(
    request: Request,
    db: DB,
    user: CurrentUser,
    after_id: int | None = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    cursor = after_id
    if cursor is None and last_event_id and last_event_id.isdigit():
        cursor = int(last_event_id)  # EventSource reconnect
    if cursor is None:
        cursor = int(db.scalar(select(func.max(AgentEvent.id))) or 0)  # only new events
    db.close()  # don't hold a pooled connection for the lifetime of the stream
    return StreamingResponse(
        agent_event_stream(request, cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- tasks -------------------------------------------------------------------------------------------------------------------


def _task(db: DB, task_id: int) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    return task


@router.get("/tasks", response_model=Paged[TaskOut])
def tasks(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    agent: str | None = None,
    kind: str | None = None,
) -> Paged[TaskOut]:
    conds = []
    for column, raw in ((Task.status, status_filter), (Task.agent, agent), (Task.kind, kind)):
        if values := split_csv(raw):
            conds.append(column.in_(values))
    total = db.scalar(select(func.count(Task.id)).where(*conds)) or 0
    rows = db.scalars(select(Task).where(*conds).order_by(Task.id.desc()).offset(paging.offset).limit(paging.page_size)).all()
    return Paged[TaskOut](items=[TaskOut.model_validate(t) for t in rows], total=total, page=paging.page,
                          page_size=paging.page_size)


def _queue_action(db: DB, task_id: int, fn, verb: str, request: Request, user) -> TaskOut:  # noqa: ANN001
    _task(db, task_id)
    db.commit()  # the queue helpers use their own transaction
    if not fn(task_id):
        db.expire_all()
        current = _task(db, task_id)
        raise HTTPException(status.HTTP_409_CONFLICT, f"Task can't be {verb} (status: {current.status})")
    audit(actor(user), f"task.{verb}", "task", task_id, {}, client_ip(request), db=db)
    db.commit()
    db.expire_all()
    return TaskOut.model_validate(_task(db, task_id))


@router.post("/tasks/{task_id}/retry", response_model=TaskOut)
def retry_task(task_id: int, request: Request, db: DB, user: OwnerUser) -> TaskOut:
    return _queue_action(db, task_id, queue.retry, "retried", request, user)


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
def cancel_task(task_id: int, request: Request, db: DB, user: OwnerUser) -> TaskOut:
    return _queue_action(db, task_id, queue.cancel, "cancelled", request, user)


# --- agents --------------------------------------------------------------------------------------------------------------------


def agents_status(db: Session) -> list[AgentStatus]:
    """Per-agent counters with five GROUP BY queries (independent of the number of tasks/agents)."""
    now = datetime.now(UTC)
    since = now - timedelta(hours=24)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    active: dict[tuple[str, str], int] = {
        (a, s): n for a, s, n in db.execute(
            select(Task.agent, Task.status, func.count(Task.id))
            .where(Task.status.in_((TaskStatus.QUEUED.value, TaskStatus.RUNNING.value)))
            .group_by(Task.agent, Task.status))
    }
    finished: dict[tuple[str, str], int] = {
        (a, s): n for a, s, n in db.execute(
            select(Task.agent, Task.status, func.count(Task.id))
            .where(Task.finished_at >= since, Task.status.in_((TaskStatus.SUCCEEDED.value, TaskStatus.DEAD.value)))
            .group_by(Task.agent, Task.status))
    }
    last_event = dict(db.execute(select(AgentEvent.agent, func.max(AgentEvent.ts)).group_by(AgentEvent.agent)).all())
    cost = dict(db.execute(select(LLMCall.agent, func.sum(LLMCall.cost_usd)).where(LLMCall.ts >= today)
                           .group_by(LLMCall.agent)).all())
    current: dict[str, list[dict[str, Any]]] = {}
    for tid, title, kind, agent in db.execute(
            select(Task.id, Task.title, Task.kind, Task.agent).where(Task.status == TaskStatus.RUNNING.value)
            .order_by(Task.started_at)):
        current.setdefault(agent, []).append({"task_id": tid, "title": title, "kind": kind})
    return [
        AgentStatus(
            agent=agent,
            label=label,
            running=active.get((agent, TaskStatus.RUNNING.value), 0),
            queued=active.get((agent, TaskStatus.QUEUED.value), 0),
            failed_24h=finished.get((agent, TaskStatus.DEAD.value), 0),
            succeeded_24h=finished.get((agent, TaskStatus.SUCCEEDED.value), 0),
            last_activity_at=last_event.get(agent),
            cost_today_usd=round(float(cost.get(agent) or 0.0), 6),
            current=current.get(agent, []),
        )
        for agent, label in AGENTS.items()
    ]


@router.get("/agents", response_model=list[AgentStatus])
def agents(db: DB, user: CurrentUser) -> list[AgentStatus]:
    return agents_status(db)


# --- schedules ------------------------------------------------------------------------------------------------------------------


def _schedule(db: DB, name: str) -> Schedule:
    db.commit()
    Scheduler().sync()  # creates the default schedules on first use
    db.expire_all()
    sch = db.scalar(select(Schedule).where(Schedule.name == name))
    if sch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Schedule not found")
    return sch


@router.get("/schedules", response_model=list[ScheduleOut])
def schedules(db: DB, user: CurrentUser) -> list[ScheduleOut]:
    db.commit()
    Scheduler().sync()
    db.expire_all()
    return [ScheduleOut.model_validate(s) for s in db.scalars(select(Schedule).order_by(Schedule.name))]


@router.patch("/schedules/{name}", response_model=ScheduleOut)
def patch_schedule(name: str, body: EnabledIn, request: Request, db: DB, user: OwnerUser) -> ScheduleOut:
    sch = _schedule(db, name)
    if sch.enabled != body.enabled:
        sch.enabled = body.enabled
        if body.enabled and (sch.next_run_at is None or sch.next_run_at < datetime.now(UTC)):
            sch.next_run_at = datetime.now(UTC) + timedelta(seconds=60)
        audit(actor(user), "schedule.updated", "schedule", sch.id, {"name": name, "enabled": body.enabled},
              client_ip(request), db=db)
    db.commit()
    return ScheduleOut.model_validate(sch)


@router.post("/schedules/{name}/run", response_model=TaskRef)
def run_schedule(name: str, request: Request, db: DB, user: OwnerUser) -> TaskRef:
    sch = _schedule(db, name)
    now = datetime.now(UTC)
    task_id = queue.enqueue(sch.task_kind, dict(sch.payload or {}), dedupe_key=f"schedule:{sch.name}",
                            title=sch.description, db=db)
    sch.last_run_at = now
    sch.next_run_at = now + timedelta(seconds=sch.interval_seconds)
    audit(actor(user), "schedule.run", "schedule", sch.id, {"name": name, "task_id": task_id}, client_ip(request), db=db)
    db.commit()
    return TaskRef(task_id=task_id)
