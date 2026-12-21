"""Pipeline transitions + the self-healing sweep.

Agents call these helpers instead of enqueueing downstream work ad hoc, so the flow is defined in one
place:

    discovered ──qualify.job──▶ (filtered_out | researching) ──match.job──▶ qualified | high_priority
    high_priority ──▶ company.research + contacts.discover (if priority ≥ research_min)
                  ──▶ application.prepare (if auto-prepare, priority ≥ auto_prepare_min, match ≥ auto_prepare_min_match,
                       daily cap, at most max_auto_prepare_per_company open applications per company, at most
                       max_high_competition_per_day for high-competition jobs)
    application.prepare ──▶ cv.tailor / documents / answers ──▶ qa.application ──▶ needs_review
    user approves ──▶ application.submit ──▶ submitted (with evidence) ──▶ follow-up schedule
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.settings_store import AutomationPrefs, ScoringPrefs, get_section
from app.db import session_scope
from app.models import Application, ApplicationStatus, Company, Job, JobStage, Task, TaskStatus
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.queue import enqueue
from app.orchestrator.registry import task
from app.schemas.common import TaskRef

log = logging.getLogger("atlas.pipeline")

RESEARCH_FRESH_DAYS = 21


def on_job_discovered(job_id: int, db: Session | None = None) -> None:
    enqueue(kinds.QUALIFY_JOB, {"job_id": job_id}, dedupe_key=f"qualify:{job_id}", entity_type="job",
            entity_id=job_id, db=db)


def on_job_qualified(job_id: int, db: Session | None = None) -> None:
    enqueue(kinds.MATCH_JOB, {"job_id": job_id}, dedupe_key=f"match:{job_id}", entity_type="job",
            entity_id=job_id, db=db)


def on_job_scored(job_id: int) -> None:
    """Called by the matching agent after priority_score/stage are set. Triggers research & prep."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        if job is None or not job.is_active or job.stage not in (JobStage.QUALIFIED, JobStage.HIGH_PRIORITY):
            return
        scoring = get_section(s, "scoring", ScoringPrefs)
        automation = get_section(s, "automation", AutomationPrefs)
        priority = job.priority_score or 0
        if job.company_id and automation.auto_research and priority >= scoring.research_min:
            company = s.get(Company, job.company_id)
            fresh = (
                company is not None
                and company.last_researched_at is not None
                and company.last_researched_at > datetime.now(UTC) - timedelta(days=RESEARCH_FRESH_DAYS)
            )
            if not fresh:
                enqueue(kinds.COMPANY_RESEARCH, {"company_id": job.company_id, "job_id": job.id},
                        dedupe_key=f"research:{job.company_id}", entity_type="company",
                        entity_id=job.company_id, title=f"Researching {job.company_name}", db=s)
            enqueue(kinds.CONTACTS_DISCOVER, {"company_id": job.company_id, "job_id": job.id},
                    dedupe_key=f"contacts:{job.company_id}", entity_type="company", entity_id=job.company_id,
                    title=f"Finding decision-makers at {job.company_name}", db=s)
        if (
            automation.auto_prepare_applications
            and priority >= scoring.auto_prepare_min
            and (job.match_score or 0) >= scoring.auto_prepare_min_match
            and job.application is None
            and job.duplicate_of_id is None
            and prepared_today(s) < automation.max_applications_prepared_per_day
            and (not job.company_id
                 or open_applications_at(s, job.company_id) < automation.max_auto_prepare_per_company)
            and (not is_high_competition(job)
                 or high_competition_prepared_today(s) < automation.max_high_competition_per_day)
        ):
            request_application(job.id, db=s)


def request_application(job_id: int, db: Session | None = None, *, requested_by_user: bool = False) -> int:
    """Queue application preparation. Automatic requests count against ``max_applications_prepared_per_day``;
    a request the user makes explicitly (dashboard button) is never held back by the cap."""
    payload: dict = {"job_id": job_id}
    if requested_by_user:
        payload["requested_by_user"] = True
        if db is not None:
            return request_now(kinds.APPLICATION_PREPARE, payload, agent="application", dedupe_key=f"prepare:{job_id}",
                               entity_type="job", entity_id=job_id, title="Preparing application", db=db)
    return enqueue(kinds.APPLICATION_PREPARE, payload, dedupe_key=f"prepare:{job_id}",
                   entity_type="job", entity_id=job_id, title="Preparing application", db=db)


def request_now(kind: str, payload: dict, *, agent: str, dedupe_key: str, entity_type: str, entity_id: int,
                title: str, db: Session, drop_progress: tuple[str, ...] = ()) -> int:
    """Queue work the user asked for on purpose; returns the task id.

    It runs ahead of background work. When the same work is already queued — often deferred, e.g. an automatic
    preparation waiting for tomorrow's budget — the request is folded into that task rather than dropped (a plain
    ``enqueue`` would return the old task and ignore the new payload), and the task is made due now, unless
    ``agent``'s Claude budget is used up: then it keeps waiting for the reset, as running it would only defer it
    again. ``drop_progress`` names checkpoints to forget so their step is redone."""
    from app.llm.client import budget_block
    from app.orchestrator.queue import USER_PRIORITY, expedite

    task_id = expedite(dedupe_key, payload, now=budget_block(agent) is None, title=title, priority=USER_PRIORITY,
                       drop_progress=drop_progress, db=db)
    if task_id is not None:
        return task_id
    return enqueue(kind, payload, agent=agent, dedupe_key=dedupe_key, priority=USER_PRIORITY,
                   entity_type=entity_type, entity_id=entity_id, title=title, db=db)


def task_ref(db: Session, task_id: int, agent: str) -> TaskRef:
    """A ``TaskRef`` that also says what the user should expect of the task they just asked for: already running,
    or waiting — deferred, or bound to defer because ``agent``'s Claude budget is used up — and until when."""
    from app.llm.client import budget_block
    from app.orchestrator.queue import deferral_reason

    task = db.get(Task, task_id, populate_existing=True)
    if task is None:
        return TaskRef(task_id=task_id)
    ref = TaskRef(task_id=task.id, status=task.status, run_at=task.run_at)
    if task.status == TaskStatus.QUEUED.value:
        # The budget as it stands now beats the reason stored when the task was deferred (budgets may have changed
        # since, and it names every cap in the way).
        if (block := budget_block(agent)) is not None:
            due = task.run_at if task.run_at.tzinfo else task.run_at.replace(tzinfo=UTC)  # SQLite: naive UTC
            ref.waiting_reason, ref.run_at = block.reason, max(due, block.run_at)  # not before either
        elif reason := deferral_reason(task):
            ref.waiting_reason = reason
    return ref


def on_application_approved(application_id: int, db: Session | None = None) -> int:
    return enqueue(kinds.APPLICATION_SUBMIT, {"application_id": application_id},
                   dedupe_key=f"submit:{application_id}", entity_type="application", entity_id=application_id,
                   title="Submitting approved application", db=db)


def on_outreach_approved(outreach_id: int, db: Session | None = None) -> int:
    return enqueue(kinds.OUTREACH_SEND, {"outreach_id": outreach_id}, dedupe_key=f"send:{outreach_id}",
                   entity_type="outreach", entity_id=outreach_id, title="Sending approved message", db=db)


OPEN_APPLICATION_STATUSES = (
    ApplicationStatus.DRAFTING.value, ApplicationStatus.NEEDS_REVIEW.value, ApplicationStatus.NEEDS_HUMAN.value,
    ApplicationStatus.APPROVED.value, ApplicationStatus.SUBMITTING.value, ApplicationStatus.PAUSED.value,
)


def open_applications_at(db: Session, company_id: int, *, include_pending: bool = True) -> int:
    """Applications at a company that are being prepared or waiting for review/submission, plus (optionally)
    preparation tasks still queued for its jobs."""
    n = int(db.scalar(select(func.count(Application.id)).join(Job, Job.id == Application.job_id).where(
        Job.company_id == company_id, Application.status.in_(OPEN_APPLICATION_STATUSES))) or 0)
    if include_pending:
        n += int(db.scalar(select(func.count(Task.id)).join(Job, Job.id == Task.entity_id).where(
            Task.kind == kinds.APPLICATION_PREPARE, Task.status == TaskStatus.QUEUED.value,
            Task.entity_type == "job", Job.company_id == company_id, ~Job.application.has())) or 0)
    return n


def is_high_competition(job: Job) -> bool:
    from app.intel.competition import HIGH_COMPETITION_BELOW

    return job.competition_score is not None and job.competition_score < HIGH_COMPETITION_BELOW


def high_competition_prepared_today(db: Session, *, include_pending: bool = True) -> int:
    """Applications started today (plus queued preparations) for high / very-high competition jobs."""
    from app.intel.competition import HIGH_COMPETITION_BELOW

    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    crowded = Job.competition_score < HIGH_COMPETITION_BELOW
    n = int(db.scalar(select(func.count(Application.id)).join(Job, Job.id == Application.job_id).where(
        Application.created_at >= start, crowded)) or 0)
    if include_pending:
        n += int(db.scalar(select(func.count(Task.id)).join(Job, Job.id == Task.entity_id).where(
            Task.kind == kinds.APPLICATION_PREPARE, Task.status == TaskStatus.QUEUED.value,
            Task.entity_type == "job", crowded, ~Job.application.has())) or 0)
    return n


def prepared_today(db: Session, *, include_pending: bool = True) -> int:
    """Applications started today, plus preparation tasks still waiting to run (so a burst of scoring tasks
    cannot overshoot the daily cap before any preparation has created its row)."""
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    n = int(db.scalar(select(func.count(Application.id)).where(Application.created_at >= start)) or 0)
    if include_pending:
        n += int(db.scalar(select(func.count(Task.id)).where(
            Task.kind == kinds.APPLICATION_PREPARE, Task.status == TaskStatus.QUEUED.value)) or 0)
    return n


def _has_task(db: Session, kind: str, entity_id: int, since: datetime | None = None) -> bool:
    q = select(Task.id).where(Task.kind == kind, Task.entity_id == entity_id)
    if since is not None:
        q = q.where(Task.created_at >= since)
    else:
        q = q.where(Task.status.in_((TaskStatus.QUEUED.value, TaskStatus.RUNNING.value)))
    return db.scalar(q.limit(1)) is not None


@task(kinds.PIPELINE_SWEEP, agent="orchestrator", concurrency=1, timeout_s=300, max_attempts=2)
def sweep(ctx: TaskContext, payload: dict) -> dict:
    """Self-healing: re-enqueue work for items that are stuck (e.g. a crash between steps)."""
    now = datetime.now(UTC)
    stale = now - timedelta(minutes=30)
    requeued = {"qualify": 0, "match": 0, "submit": 0}
    with ctx.session() as s:
        stuck_discovered = s.scalars(
            select(Job.id).where(Job.stage == JobStage.DISCOVERED.value, Job.is_active.is_(True),
                                 Job.discovered_at < stale).limit(300)
        ).all()
        for jid in stuck_discovered:
            if not _has_task(s, kinds.QUALIFY_JOB, jid, since=now - timedelta(hours=6)):
                on_job_discovered(jid, db=s)
                requeued["qualify"] += 1
        stuck_researching = s.scalars(
            select(Job.id).where(Job.stage == JobStage.RESEARCHING.value, Job.is_active.is_(True),
                                 Job.updated_at < stale).limit(300)
        ).all()
        for jid in stuck_researching:
            if not _has_task(s, kinds.MATCH_JOB, jid, since=now - timedelta(hours=6)):
                on_job_qualified(jid, db=s)
                requeued["match"] += 1
        approved = s.scalars(
            select(Application.id).where(Application.status == ApplicationStatus.APPROVED.value)
        ).all()
        for aid in approved:
            if not _has_task(s, kinds.APPLICATION_SUBMIT, aid):
                on_application_approved(aid, db=s)
                requeued["submit"] += 1
    if any(requeued.values()):
        ctx.log(f"Pipeline sweep re-queued stalled work: {requeued}")
    return requeued
