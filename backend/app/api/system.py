"""Health and system status."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter
from sqlalchemy import func, select, text

from app.api.deps import DB, CurrentUser
from app.config import get_settings
from app.llm.client import llm_available
from app.models import IntegrationCredential, Setting, Task, TaskStatus
from app.orchestrator.queue import DEFERRED_PREFIX

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def health(db: DB) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "ts": datetime.now(UTC).isoformat()}


@router.get("/system/status")
def system_status(db: DB, user: CurrentUser) -> dict:
    from app.main import ROUTER_ERRORS
    from app.orchestrator.registry import IMPORT_ERRORS

    settings = get_settings()
    worker = db.get(Setting, "_worker")
    worker_info = dict(worker.value) if worker else None
    worker_alive = False
    if worker_info and not worker_info.get("stopping"):
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(worker_info["ts"])).total_seconds()
            worker_alive = age < 120
            worker_info["age_seconds"] = int(age)
        except (KeyError, ValueError):
            pass
    counts = dict(db.execute(select(Task.status, func.count(Task.id)).group_by(Task.status)).all())
    # Queued tasks deferred on purpose (budget used up, plan usage limit, Claude busy) and not due yet: the worker
    # is idle because of them, which "Agents idle" alone doesn't say.
    deferred = (Task.status == TaskStatus.QUEUED.value, Task.run_at > datetime.now(UTC),
                Task.error.like(f"{DEFERRED_PREFIX}%"))
    waiting, resumes_at = db.execute(select(func.count(Task.id), func.min(Task.run_at)).where(*deferred)).one()
    for_budget = db.scalar(select(func.count(Task.id)).where(*deferred, Task.error.like("%budget%"))) or 0
    creds = {c.provider: c.status for c in db.scalars(select(IntegrationCredential)).all()}
    return {
        "environment": settings.environment,
        "database": "postgresql" if not settings.is_sqlite else "sqlite",
        "worker": {"alive": worker_alive, **(worker_info or {})},
        "queue": {s.value: int(counts.get(s.value, 0)) for s in TaskStatus},
        "waiting": {"count": int(waiting or 0), "for_budget": int(for_budget),
                    "resumes_at": (resumes_at if resumes_at.tzinfo else resumes_at.replace(tzinfo=UTC)).isoformat()
                    if resumes_at else None},  # SQLite hands back naive UTC
        "llm_configured": llm_available(),
        "integrations": creds,
        "submission_dry_run": settings.submission_dry_run,
        "module_errors": {**IMPORT_ERRORS, **ROUTER_ERRORS},
    }
