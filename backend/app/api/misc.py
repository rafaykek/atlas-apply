"""Job sources, source runs, LLM costs, audit log, strategy reports, conversations and inbox sync."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.core.settings_store import BudgetPrefs, SourcePrefs, get_section, update_section
from app.models import AuditLog, Correspondence, Job, JobStage, LLMCall, SourceRun, StrategyReport
from app.orchestrator import kinds
from app.orchestrator.queue import enqueue
from app.schemas.builders import correspondence_out
from app.schemas.common import Paged, TaskRef, split_csv
from app.schemas.entities import CorrespondenceOut
from app.schemas.inputs import EnabledIn
from app.schemas.ops import AuditOut, CostsOut, SourceOut, SourceRunOut, StrategyReportOut

log = logging.getLogger("atlas.api.misc")
router = APIRouter(prefix="/api", tags=["misc"])

SOURCE_KINDS = {"ats", "aggregator", "feed", "email", "directory"}
RELEVANT_STAGES = (JobStage.QUALIFIED.value, JobStage.HIGH_PRIORITY.value)


# --- sources -------------------------------------------------------------------------------------------------------------


def _registry() -> list[dict[str, Any]]:
    """Source connectors from the discovery workstream (``[]`` until that module exists)."""
    try:
        from app.sources.registry import list_sources
    except ImportError:
        return []
    out = []
    for item in list_sources() or []:
        get = item.get if isinstance(item, dict) else (lambda k, d=None, _i=item: getattr(_i, k, d))
        name = get("name")
        if not name:
            continue
        kind = str(get("kind") or "feed")
        out.append({
            "name": str(name),
            "label": str(get("label") or name),
            "kind": kind if kind in SOURCE_KINDS else "feed",
            "description": str(get("description") or ""),
            "default_enabled": bool(get("default_enabled", True)),
            "requires": get("requires"),
            "compliance_note": get("compliance_note"),
        })
    return out


def _source_rows(db: DB, sources: list[dict[str, Any]]) -> list[SourceOut]:
    names = [s["name"] for s in sources]
    prefs = get_section(db, "sources", SourcePrefs)
    latest_ids = select(func.max(SourceRun.id)).where(SourceRun.source.in_(names)).group_by(SourceRun.source)
    last_runs = {r.source: r for r in db.scalars(select(SourceRun).where(SourceRun.id.in_(latest_ids)))} if names else {}
    totals = dict(db.execute(select(Job.source, func.count(Job.id)).where(Job.source.in_(names))
                             .group_by(Job.source)).all()) if names else {}
    relevant = dict(db.execute(select(Job.source, func.count(Job.id))
                               .where(Job.source.in_(names), Job.stage.in_(RELEVANT_STAGES))
                               .group_by(Job.source)).all()) if names else {}
    return [
        SourceOut(
            name=s["name"], label=s["label"], kind=s["kind"],
            enabled=prefs.enabled.get(s["name"], s["default_enabled"]),
            description=s["description"],
            requires=None if s["requires"] is None else str(s["requires"]),
            compliance_note=None if s["compliance_note"] is None else str(s["compliance_note"]),
            last_run=SourceRunOut.model_validate(last_runs[s["name"]]) if s["name"] in last_runs else None,
            jobs_total=int(totals.get(s["name"], 0)),
            jobs_relevant=int(relevant.get(s["name"], 0)),
        )
        for s in sources
    ]


def _source(name: str) -> dict[str, Any]:
    source = next((s for s in _registry() if s["name"] == name), None)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown source {name!r}")
    return source


@router.get("/sources", response_model=list[SourceOut])
def sources(db: DB, user: CurrentUser) -> list[SourceOut]:
    return _source_rows(db, _registry())


@router.patch("/sources/{name}", response_model=SourceOut)
def patch_source(name: str, body: EnabledIn, request: Request, db: DB, user: OwnerUser) -> SourceOut:
    source = _source(name)
    prefs = get_section(db, "sources", SourcePrefs)
    update_section(db, "sources", {"enabled": {**prefs.enabled, name: body.enabled}})
    audit(actor(user), "source.updated", "source", None, {"source": name, "enabled": body.enabled},
          client_ip(request), db=db)
    db.commit()
    return _source_rows(db, [source])[0]


@router.post("/sources/{name}/run", response_model=TaskRef)
def run_source(name: str, db: DB, user: OwnerUser) -> TaskRef:
    source = _source(name)
    task_id = enqueue(kinds.DISCOVERY_SOURCE, {"source": name}, dedupe_key=f"source:{name}",
                      title=f"Searching {source['label']}"[:300], db=db)
    db.commit()
    return TaskRef(task_id=task_id)


@router.get("/source-runs", response_model=Paged[SourceRunOut])
def source_runs(db: DB, user: CurrentUser, paging: Paging, source: str | None = None) -> Paged[SourceRunOut]:
    conds = [SourceRun.source.in_(names)] if (names := split_csv(source)) else []
    total = db.scalar(select(func.count(SourceRun.id)).where(*conds)) or 0
    rows = db.scalars(select(SourceRun).where(*conds).order_by(SourceRun.started_at.desc(), SourceRun.id.desc())
                      .offset(paging.offset).limit(paging.page_size)).all()
    return Paged[SourceRunOut](items=[SourceRunOut.model_validate(r) for r in rows], total=total, page=paging.page,
                               page_size=paging.page_size)


# --- costs ---------------------------------------------------------------------------------------------------------------


def spend_since(db: DB, since: datetime) -> float:
    return round(float(db.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0)).where(LLMCall.ts >= since))
                       or 0.0), 6)


def day_start(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)


def last_days(days: int, now: datetime | None = None) -> list[date]:
    today = day_start(now).date()
    return [today - timedelta(days=i) for i in range(days - 1, -1, -1)]


@router.get("/costs", response_model=CostsOut)
def costs(db: DB, user: CurrentUser, days: Annotated[int, Query(ge=1, le=366)] = 30) -> CostsOut:
    now = datetime.now(UTC)
    since = day_start(now) - timedelta(days=days - 1)
    per_day: dict[date, float] = defaultdict(float)
    for ts, usd in db.execute(select(LLMCall.ts, LLMCall.cost_usd).where(LLMCall.ts >= since)):
        per_day[ts.astimezone(UTC).date()] += usd or 0.0
    by_agent = db.execute(
        select(LLMCall.agent, func.sum(LLMCall.cost_usd), func.count(LLMCall.id)).where(LLMCall.ts >= since)
        .group_by(LLMCall.agent).order_by(func.sum(LLMCall.cost_usd).desc())).all()
    by_model = db.execute(
        select(LLMCall.model, func.sum(LLMCall.cost_usd), func.sum(LLMCall.input_tokens), func.sum(LLMCall.output_tokens))
        .where(LLMCall.ts >= since).group_by(LLMCall.model).order_by(func.sum(LLMCall.cost_usd).desc())).all()
    return CostsOut(
        by_day=[{"date": d.isoformat(), "usd": round(per_day.get(d, 0.0), 6)} for d in last_days(days, now)],
        by_agent=[{"agent": a, "usd": round(float(u or 0), 6), "calls": int(n)} for a, u, n in by_agent],
        by_model=[{"model": m, "usd": round(float(u or 0), 6), "input_tokens": int(i or 0), "output_tokens": int(o or 0)}
                  for m, u, i, o in by_model],
        today_usd=spend_since(db, day_start(now)),
        month_usd=spend_since(db, day_start(now).replace(day=1)),
        budgets=get_section(db, "budgets", BudgetPrefs).model_dump(mode="json"),
    )


# --- audit & strategy -------------------------------------------------------------------------------------------------------


@router.get("/audit", response_model=Paged[AuditOut])
def audit_log(db: DB, user: CurrentUser, paging: Paging, action: str | None = None,
              actor_filter: Annotated[str | None, Query(alias="actor")] = None) -> Paged[AuditOut]:
    conds = []
    if actions := split_csv(action):
        conds.append(AuditLog.action.in_(actions))
    if actors := split_csv(actor_filter):
        conds.append(AuditLog.actor.in_(actors))
    total = db.scalar(select(func.count(AuditLog.id)).where(*conds)) or 0
    rows = db.scalars(select(AuditLog).where(*conds).order_by(AuditLog.id.desc()).offset(paging.offset)
                      .limit(paging.page_size)).all()
    return Paged[AuditOut](items=[AuditOut.model_validate(r) for r in rows], total=total, page=paging.page,
                           page_size=paging.page_size)


@router.get("/strategy/reports", response_model=list[StrategyReportOut])
def strategy_reports(db: DB, user: CurrentUser) -> list[StrategyReportOut]:
    rows = db.scalars(select(StrategyReport).order_by(StrategyReport.created_at.desc(), StrategyReport.id.desc())
                      .limit(52)).all()
    return [StrategyReportOut.model_validate(r) for r in rows]


@router.post("/strategy/run", response_model=TaskRef)
def run_strategy(db: DB, user: OwnerUser) -> TaskRef:
    task_id = enqueue(kinds.STRATEGY_WEEKLY, {}, dedupe_key="strategy:manual", title="Career strategy analysis", db=db)
    db.commit()
    return TaskRef(task_id=task_id)


# --- conversations & inbox -----------------------------------------------------------------------------------------------------


@router.get("/conversations", response_model=Paged[CorrespondenceOut])
def conversations(db: DB, user: CurrentUser, paging: Paging, application_id: int | None = None,
                  contact_id: int | None = None, company_id: int | None = None) -> Paged[CorrespondenceOut]:
    conds = []
    if application_id is not None:
        conds.append(Correspondence.application_id == application_id)
    if contact_id is not None:
        conds.append(Correspondence.contact_id == contact_id)
    if company_id is not None:
        conds.append(Correspondence.company_id == company_id)
    total = db.scalar(select(func.count(Correspondence.id)).where(*conds)) or 0
    rows = db.scalars(select(Correspondence).where(*conds)
                      .order_by(Correspondence.occurred_at.desc(), Correspondence.id.desc())
                      .offset(paging.offset).limit(paging.page_size)).all()
    return Paged[CorrespondenceOut](items=correspondence_out(rows), total=total, page=paging.page,
                                    page_size=paging.page_size)


@router.post("/inbox/sync", response_model=TaskRef)
def inbox_sync(db: DB, user: OwnerUser) -> TaskRef:
    task_id = enqueue(kinds.INBOX_SYNC, {}, dedupe_key="inbox:sync", title="Syncing mailbox", db=db)
    db.commit()
    return TaskRef(task_id=task_id)
