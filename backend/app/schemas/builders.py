"""ORM rows → response models.

Every ``*_summaries`` builder takes a list of rows and resolves the related data it needs with a fixed
number of ``IN (...)`` queries (no per-row lazy loads), so list endpoints stay O(1) in queries.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.intel.competition import level_for
from app.models import (
    AgentEvent,
    Application,
    ApplicationStatus,
    AuditLog,
    BrowserHandoff,
    Company,
    CompanyResearch,
    Contact,
    Correspondence,
    Document,
    DocumentStatus,
    HumanRequest,
    Job,
    JobStage,
    MasterCVVersion,
    OutreachMessage,
    Task,
    TaskStatus,
)
from app.orchestrator import kinds
from app.orchestrator.kinds import AGENTS
from app.orchestrator.queue import ACTIVE, deferral_reason
from app.schemas.common import coerce, humanize
from app.schemas.entities import (
    ApplicationDetail,
    ApplicationSummary,
    ApplicationTask,
    ApprovalApplication,
    ApprovalJob,
    CompanyDetail,
    CompanySummary,
    ContactDetail,
    ContactSummary,
    CorrespondenceOut,
    Dimension,
    DocumentDetail,
    DocumentFiles,
    DocumentSummary,
    EvidenceScreenshot,
    HandoffOut,
    HumanRequestOut,
    JobDetail,
    JobSummary,
    MasterCVOut,
    MatchExplanation,
    OutreachDetail,
    OutreachSummary,
    PreparedAnswerOut,
    Research,
    ResearchRef,
    SubmissionEvidence,
    TimelineItem,
)

# Jobs hidden from default listings / counts (rule-rejected or merged into a canonical posting).
HIDDEN_STAGES = (JobStage.FILTERED_OUT.value, JobStage.DUPLICATE.value)
DOC_FORMATS = ("pdf", "docx", "md")
_MISSING = object()


def build[M: BaseModel](model: type[M], obj: Any, **extra: Any) -> M:
    """Instantiate ``model`` from ORM attributes named like its fields, overridden by ``extra``."""
    data: dict[str, Any] = {}
    for name in model.model_fields:
        if name in extra:
            data[name] = extra[name]
            continue
        value = getattr(obj, name, _MISSING)
        if value is not _MISSING:
            data[name] = value
    return model.model_validate(data)


def nulls_last(column: Any, descending: bool = True) -> tuple[ColumnElement, ColumnElement]:
    """Portable ``ORDER BY col [DESC] NULLS LAST`` (SQLite and PostgreSQL disagree on the default)."""
    return case((column.is_(None), 1), else_=0), column.desc() if descending else column.asc()


def _ids(values: Iterable[int | None]) -> set[int]:
    return {v for v in values if v is not None}


# --- jobs -------------------------------------------------------------------------------------------------------

DIMENSION_LABELS = {
    "technical": "Technical skills",
    "experience": "Experience",
    "seniority": "Seniority",
    "projects": "Projects",
    "industry": "Industry",
    "education": "Education",
    "language_location": "Language & location",
    "role_fit": "Role fit",
}


def application_refs(db: Session, job_ids: Iterable[int]) -> dict[int, tuple[int, str]]:
    ids = _ids(job_ids)
    if not ids:
        return {}
    rows = db.execute(select(Application.job_id, Application.id, Application.status).where(Application.job_id.in_(ids)))
    return {job_id: (app_id, status) for job_id, app_id, status in rows}


def job_summary(job: Job, ref: tuple[int, str] | None = None, sponsor_status: dict | None = None) -> JobSummary:
    app_id, app_status = ref or (None, None)
    level = level_for(job.competition_score) if job.competition_score is not None else None
    return build(JobSummary, job, application_id=app_id, application_status=app_status,
                 sponsor_status=sponsor_status or {}, competition_level=level)


def sponsor_statuses(db: Session, company_ids: Iterable[int | None]) -> dict[int, dict]:
    ids = _ids(company_ids)
    if not ids:
        return {}
    rows = db.execute(select(Company.id, Company.sponsor_status).where(Company.id.in_(ids)))
    return {cid: status for cid, status in rows if isinstance(status, dict) and status}


def job_summaries(db: Session, jobs: Sequence[Job], refs: dict[int, tuple[int, str]] | None = None) -> list[JobSummary]:
    refs = refs if refs is not None else application_refs(db, (j.id for j in jobs))
    sponsors = sponsor_statuses(db, (j.company_id for j in jobs))
    return [job_summary(j, refs.get(j.id), sponsors.get(j.company_id) if j.company_id else None) for j in jobs]


def _dimensions_from_breakdown(breakdown: Any, notes: Any) -> list[Dimension] | None:
    if not isinstance(breakdown, dict):
        return None
    notes = notes if isinstance(notes, dict) else {}
    for source in (breakdown.get("dimensions"), breakdown.get("match"), breakdown):
        if not isinstance(source, dict):
            continue
        dims = []
        for key, label in DIMENSION_LABELS.items():
            value = source.get(key)
            if isinstance(value, dict):
                value = value.get("score")
            if isinstance(value, int | float) and not isinstance(value, bool):
                note = notes.get(key)
                dims.append(Dimension(key=key, label=label, score=float(value), note=note if isinstance(note, str) else None))
        if dims:
            return dims
    return None


def match_explanation(job: Job) -> MatchExplanation:
    raw = job.match_explanation if isinstance(job.match_explanation, dict) else {}
    explanation = coerce(MatchExplanation, raw) or MatchExplanation()
    if explanation.dimensions is None:
        dims = _dimensions_from_breakdown(job.score_breakdown, raw.get("dimension_notes"))
        if dims:
            explanation = explanation.model_copy(update={"dimensions": dims})
    return explanation


def related_contacts(db: Session, job: Job, limit: int = 25) -> list[Contact]:
    """Contacts tied to the job first, then other people at the same company."""
    cond = Contact.job_id == job.id
    if job.company_id:
        cond = or_(cond, Contact.company_id == job.company_id)
    return list(
        db.scalars(
            select(Contact)
            .where(cond)
            .order_by(case((Contact.job_id == job.id, 0), else_=1), *nulls_last(Contact.confidence), Contact.id)
            .limit(limit)
        ).all()
    )


def job_detail(db: Session, job: Job) -> JobDetail:
    app = db.scalar(select(Application).where(Application.job_id == job.id))
    company = db.get(Company, job.company_id) if job.company_id else None
    return build(
        JobDetail,
        job,
        application_id=app.id if app else None,
        application_status=app.status if app else None,
        sponsor_status=(company.sponsor_status or {}) if company else {},
        competition_level=level_for(job.competition_score) if job.competition_score is not None else None,
        match_explanation=match_explanation(job),
        company=company_summaries(db, [company])[0] if company else None,
        contacts=contact_summaries(db, related_contacts(db, job)),
        application=application_summaries(db, [app], jobs={job.id: job})[0] if app else None,
    )


# --- companies ------------------------------------------------------------------------------------------------------


def company_stats(db: Session, company_ids: Iterable[int]) -> dict[int, tuple[int, float | None, int]]:
    """company_id → (open relevant jobs, top priority, contacts) with two GROUP BY queries."""
    ids = _ids(company_ids)
    if not ids:
        return {}
    jobs = {
        cid: (int(n), top)
        for cid, n, top in db.execute(
            select(Job.company_id, func.count(Job.id), func.max(Job.priority_score))
            .where(Job.company_id.in_(ids), Job.is_active.is_(True), Job.stage.notin_(HIDDEN_STAGES))
            .group_by(Job.company_id)
        )
    }
    contacts = dict(
        db.execute(
            select(Contact.company_id, func.count(Contact.id)).where(Contact.company_id.in_(ids)).group_by(Contact.company_id)
        ).all()
    )
    return {cid: (*jobs.get(cid, (0, None)), int(contacts.get(cid, 0))) for cid in ids}


def company_summary(company: Company, stats: tuple[int, float | None, int] | None) -> CompanySummary:
    open_jobs, top_priority, contacts_count = stats or (0, None, 0)
    return build(CompanySummary, company, open_jobs=open_jobs, top_priority=top_priority, contacts_count=contacts_count)


def company_summaries(db: Session, companies: Sequence[Company]) -> list[CompanySummary]:
    stats = company_stats(db, (c.id for c in companies))
    return [company_summary(c, stats.get(c.id)) for c in companies]


def company_detail(db: Session, company: Company) -> CompanyDetail:
    stats = company_stats(db, [company.id]).get(company.id) or (0, None, 0)
    history = db.execute(
        select(CompanyResearch.id, CompanyResearch.created_at, CompanyResearch.method)
        .where(CompanyResearch.company_id == company.id)
        .order_by(CompanyResearch.created_at.desc(), CompanyResearch.id.desc())
    ).all()
    latest = db.get(CompanyResearch, history[0][0]) if history else None
    jobs = db.scalars(
        select(Job)
        .where(Job.company_id == company.id, Job.stage != JobStage.DUPLICATE.value)
        .order_by(Job.is_active.desc(), *nulls_last(Job.priority_score), Job.discovered_at.desc())
        .limit(100)
    ).all()
    contacts = db.scalars(
        select(Contact).where(Contact.company_id == company.id).order_by(*nulls_last(Contact.confidence), Contact.id).limit(100)
    ).all()
    outreach = db.scalars(
        select(OutreachMessage)
        .where(OutreachMessage.company_id == company.id)
        .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
        .limit(50)
    ).all()
    return build(
        CompanyDetail,
        company,
        open_jobs=stats[0],
        top_priority=stats[1],
        contacts_count=stats[2],
        research=build(Research, latest) if latest else None,
        research_history=[ResearchRef(id=i, created_at=ts, method=m) for i, ts, m in history],
        jobs=job_summaries(db, jobs),
        contacts=contact_summaries(db, contacts, names={company.id: company.name}),
        outreach=outreach_summaries(db, outreach),
    )


# --- contacts & correspondence -------------------------------------------------------------------------------------


def company_names(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    wanted = _ids(ids)
    if not wanted:
        return {}
    return dict(db.execute(select(Company.id, Company.name).where(Company.id.in_(wanted))).all())


def contact_summary(contact: Contact, company_name: str | None) -> ContactSummary:
    return build(ContactSummary, contact, company_name=company_name)


def contact_summaries(db: Session, contacts: Sequence[Contact], names: dict[int, str] | None = None) -> list[ContactSummary]:
    missing = [c.company_id for c in contacts if c.company_id and (names is None or c.company_id not in names)]
    lookup = {**(names or {}), **company_names(db, missing)}
    return [contact_summary(c, lookup.get(c.company_id) if c.company_id else None) for c in contacts]


def correspondence_out(rows: Iterable[Correspondence]) -> list[CorrespondenceOut]:
    return [build(CorrespondenceOut, r) for r in rows]


def thread(db: Session, condition: ColumnElement, limit: int = 100) -> list[Correspondence]:
    """Latest ``limit`` messages matching ``condition``, oldest first (conversation order)."""
    rows = db.scalars(
        select(Correspondence).where(condition).order_by(Correspondence.occurred_at.desc(), Correspondence.id.desc()).limit(limit)
    ).all()
    return list(reversed(rows))


def contact_detail(db: Session, contact: Contact) -> ContactDetail:
    names = company_names(db, [contact.company_id])
    outreach = db.scalars(
        select(OutreachMessage)
        .where(OutreachMessage.contact_id == contact.id)
        .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
        .limit(100)
    ).all()
    return build(
        ContactDetail,
        contact,
        company_name=names.get(contact.company_id) if contact.company_id else None,
        outreach=outreach_summaries(db, outreach),
        correspondence=correspondence_out(thread(db, Correspondence.contact_id == contact.id)),
    )


# --- outreach ------------------------------------------------------------------------------------------------------------


class _OutreachContext:
    def __init__(self, db: Session, rows: Sequence[OutreachMessage]):
        contact_ids = _ids(r.contact_id for r in rows)
        self.contacts: dict[int, Contact] = (
            {c.id: c for c in db.scalars(select(Contact).where(Contact.id.in_(contact_ids)))} if contact_ids else {}
        )
        self.names = company_names(
            db, [r.company_id for r in rows] + [c.company_id for c in self.contacts.values()]
        )
        job_ids = _ids(r.job_id for r in rows)
        self.jobs: dict[int, str] = (
            dict(db.execute(select(Job.id, Job.title).where(Job.id.in_(job_ids))).all()) if job_ids else {}
        )

    def fields(self, row: OutreachMessage) -> dict[str, Any]:
        contact = self.contacts.get(row.contact_id) if row.contact_id else None
        company_id = row.company_id or (contact.company_id if contact else None)
        return {
            "contact_name": contact.name if contact else None,
            "contact_title": contact.title if contact else None,
            "company_id": company_id,
            "company_name": self.names.get(company_id) if company_id else None,
            "job_title": self.jobs.get(row.job_id) if row.job_id else None,
        }


def outreach_summaries(db: Session, rows: Sequence[OutreachMessage]) -> list[OutreachSummary]:
    ctx = _OutreachContext(db, rows)
    return [build(OutreachSummary, r, **ctx.fields(r)) for r in rows]


def outreach_details(db: Session, rows: Sequence[OutreachMessage]) -> list[OutreachDetail]:
    ctx = _OutreachContext(db, rows)
    out = []
    for r in rows:
        contact = ctx.contacts.get(r.contact_id) if r.contact_id else None
        out.append(
            build(
                OutreachDetail,
                r,
                **ctx.fields(r),
                contact=contact_summary(contact, ctx.names.get(contact.company_id)) if contact else None,
                contact_status=contact.contact_status if contact else None,
            )
        )
    return out


# --- documents ------------------------------------------------------------------------------------------------------------


def document_files(doc: Document) -> DocumentFiles:
    files = doc.files if isinstance(doc.files, dict) else {}
    urls = {fmt: f"/api/documents/{doc.id}/file?format={fmt}" for fmt in DOC_FORMATS if files.get(fmt)}
    if "md" not in urls and (doc.text or "").strip():
        urls["md"] = f"/api/documents/{doc.id}/file?format=md"  # served from the stored text
    return DocumentFiles(**urls)


def document_summary(doc: Document) -> DocumentSummary:
    return build(DocumentSummary, doc, files=document_files(doc))


def document_detail(doc: Document) -> DocumentDetail:
    return build(DocumentDetail, doc, files=document_files(doc))


def master_cv_out(version: MasterCVVersion) -> MasterCVOut:
    return build(MasterCVOut, version, file_url=f"/api/master-cv/{version.id}/file")


def human_request_out(hr: HumanRequest) -> HumanRequestOut:
    return build(HumanRequestOut, hr)


# --- applications ------------------------------------------------------------------------------------------------------------


def _job_fields(job: Job | None) -> dict[str, Any]:
    if job is None:  # pragma: no cover - job_id is a non-null FK with cascade
        return {"company_name": "", "job_title": "", "category": "unclassified"}
    return {
        "company_name": job.company_name,
        "job_title": job.title,
        "location": job.location_raw,
        "category": job.category,
        "priority_score": job.priority_score,
        "match_score": job.match_score,
        "salary_min": job.salary_min,
        "salary_max": job.salary_max,
        "salary_currency": job.salary_currency,
        "salary_period": job.salary_period,
        "salary_usd_annual_min": job.salary_usd_annual_min,
        "salary_usd_annual_max": job.salary_usd_annual_max,
    }


def jobs_by_id(db: Session, ids: Iterable[int]) -> dict[int, Job]:
    wanted = _ids(ids)
    return {j.id: j for j in db.scalars(select(Job).where(Job.id.in_(wanted)))} if wanted else {}


def application_summaries(
    db: Session, apps: Sequence[Application], jobs: dict[int, Job] | None = None
) -> list[ApplicationSummary]:
    missing = [a.job_id for a in apps if jobs is None or a.job_id not in jobs]
    lookup = {**(jobs or {}), **jobs_by_id(db, missing)}
    return [build(ApplicationSummary, a, **_job_fields(lookup.get(a.job_id))) for a in apps]


def prepared_answers(app: Application) -> list[PreparedAnswerOut]:
    return [q for item in (app.questions or []) if (q := coerce(PreparedAnswerOut, item)) is not None]


def unresolved(app: Application) -> list[dict[str, Any]]:
    """Raw question dicts that still need the user's input."""
    return [q for q in (app.questions or []) if isinstance(q, dict) and q.get("needs_user_input")]


def submission_evidence(app: Application) -> SubmissionEvidence:
    raw = app.submission_evidence if isinstance(app.submission_evidence, dict) else {}
    data = {k: raw.get(k) for k in ("type", "text", "url", "detected_at")}
    if raw.get("screenshot_path"):
        data["screenshot_url"] = f"/api/applications/{app.id}/evidence/screenshot"
    elif raw.get("screenshot_url"):
        data["screenshot_url"] = raw.get("screenshot_url")
    return coerce(SubmissionEvidence, data) or SubmissionEvidence()



# Files written by app.automation.browser.capture: "<UTC stamp>-<label>.png" (an .html snapshot sits beside each).
EVIDENCE_FILE_RE = re.compile(r"^(\d{8}T\d{9}Z)-([a-z0-9-]{1,40})\.png$")


def submission_screenshots(app: Application) -> list[EvidenceScreenshot]:
    """Screenshots from every submission attempt, oldest first. The HTML snapshots stay on disk only: they are
    third-party pages with scripts and must not be served from the dashboard's origin."""
    from app.config import get_settings

    folder = get_settings().artifacts_dir / str(app.id)
    if not folder.is_dir():
        return []
    out: list[EvidenceScreenshot] = []
    for path in sorted(folder.iterdir()):
        m = EVIDENCE_FILE_RE.match(path.name)
        if not m or not path.is_file():
            continue
        try:
            taken = datetime.strptime(m.group(1), "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
        except ValueError:
            taken = None
        out.append(EvidenceScreenshot(name=path.name, label=m.group(2), captured_at=taken,
                                      url=f"/api/applications/{app.id}/evidence/files/{path.name}"))
    return out


_AUDIT_TITLES = {
    "application.approved": "Approved for submission",
    "application.rejected": "Draft rejected",
    "application.paused": "Paused",
    "application.resumed": "Resumed",
    "application.status_changed": "Status changed",
    "application.answers_updated": "Answers edited",
    "application.marked_submitted": "Marked as submitted",
    "application.retry_submit": "Submission retried",
    "application.regenerate_requested": "Regeneration requested",
    "application.submitted": "Submitted",
}


def _audit_item(row: AuditLog) -> TimelineItem:
    details = row.details if isinstance(row.details, dict) else {}
    title = _AUDIT_TITLES.get(row.action) or humanize(row.action.rsplit(".", 1)[-1])
    if "from" in details and "to" in details:
        detail = f"{humanize(str(details['from']))} → {humanize(str(details['to']))}"
    elif details.get("reason"):
        detail = str(details["reason"])
    else:
        detail = "by you" if row.actor.startswith("user:") else row.actor
    return TimelineItem(ts=row.ts, kind="action", title=title, detail=detail)


def application_timeline(
    db: Session, app: Application, correspondence: Sequence[Correspondence]
) -> list[TimelineItem]:
    items = [TimelineItem(ts=app.created_at, kind="milestone", title="Application created")]
    if app.prepared_at:
        items.append(TimelineItem(ts=app.prepared_at, kind="milestone", title="Prepared for review"))
    audits = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "application", AuditLog.entity_id == app.id)
        .order_by(AuditLog.id.desc())
        .limit(200)
    ).all()
    items += [_audit_item(a) for a in audits]
    if app.submitted_at and not any(a.action.endswith("submitted") for a in audits):
        evidence = (app.submission_evidence or {}).get("type") if isinstance(app.submission_evidence, dict) else None
        items.append(TimelineItem(ts=app.submitted_at, kind="milestone", title="Submitted",
                                  detail=humanize(evidence) if evidence else None))
    events = db.scalars(
        select(AgentEvent)
        .where(
            or_(
                and_(AgentEvent.entity_type == "application", AgentEvent.entity_id == app.id),
                and_(AgentEvent.entity_type == "job", AgentEvent.entity_id == app.job_id),
            )
        )
        .order_by(AgentEvent.id.desc())
        .limit(200)
    ).all()
    items += [TimelineItem(ts=e.ts, kind="agent", title=e.message, detail=AGENTS.get(e.agent, e.agent)) for e in events]
    for c in correspondence:
        inbound = c.direction == "inbound"
        who = c.from_address if inbound else c.to_address
        title = f"{'Email from' if inbound else 'Email to'} {who or 'unknown'}"
        if c.subject:
            title += f": {c.subject}"
        items.append(TimelineItem(ts=c.occurred_at, kind="correspondence", title=title[:300],
                                  detail=c.summary or humanize(c.classification)))
    items.sort(key=lambda i: i.ts)
    return items


_PREPARATION_KINDS = (kinds.APPLICATION_PREPARE, kinds.CV_TAILOR, kinds.DOCUMENT_GENERATE)


def application_tasks(db: Session, app: Application) -> list[ApplicationTask]:
    """What is being done for an application in the background: its queued and running tasks, including a task that
    waits on purpose (budget used up…). A draft is "Preparing" only while one of these exists, so when there is none
    the last preparation task is returned too: it says why preparing stopped."""
    mine = or_(
        and_(Task.entity_type == "application", Task.entity_id == app.id),
        and_(Task.entity_type == "job", Task.entity_id == app.job_id, Task.kind == kinds.APPLICATION_PREPARE),
    )
    rows = list(db.scalars(select(Task).where(mine, Task.status.in_(ACTIVE)).order_by(Task.id)).all())
    if not rows and app.status == ApplicationStatus.DRAFTING.value:
        last = db.scalar(select(Task).where(mine, Task.kind.in_(_PREPARATION_KINDS)).order_by(Task.id.desc()).limit(1))
        if last is not None:
            rows.append(last)
    return [application_task(t) for t in rows]


def application_task(t: Task) -> ApplicationTask:
    waiting = deferral_reason(t)
    error = None
    if not waiting and t.error and t.status not in (TaskStatus.RUNNING.value, TaskStatus.SUCCEEDED.value):
        error = (t.error.strip().splitlines() or [""])[0][:500] or None  # the message, without the traceback
    return build(ApplicationTask, t, waiting_reason=waiting, error=error,
                 run_at=t.run_at if t.status == TaskStatus.QUEUED.value else None)


def application_documents(db: Session, app: Application) -> dict[int, Document]:
    linked = _ids([app.cv_document_id, app.cover_letter_document_id])
    cond = Document.application_id == app.id
    if linked:
        cond = or_(cond, Document.id.in_(linked))
    return {d.id: d for d in db.scalars(select(Document).where(cond).order_by(Document.created_at.desc(), Document.id.desc()))}


def application_detail(db: Session, app: Application) -> ApplicationDetail:
    job = db.get(Job, app.job_id)
    docs = application_documents(db, app)
    cv = docs.get(app.cv_document_id) if app.cv_document_id else None
    letter = docs.get(app.cover_letter_document_id) if app.cover_letter_document_id else None
    others = [
        d for d in docs.values()
        if d.id not in (app.cv_document_id, app.cover_letter_document_id) and d.status != DocumentStatus.SUPERSEDED.value
    ]
    outreach = db.scalars(
        select(OutreachMessage)
        .where(or_(OutreachMessage.application_id == app.id, OutreachMessage.job_id == app.job_id))
        .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
        .limit(50)
    ).all()
    correspondence = thread(db, Correspondence.application_id == app.id)
    return build(
        ApplicationDetail,
        app,
        **_job_fields(job),
        submission_evidence=submission_evidence(app),
        screenshots=submission_screenshots(app),
        cv_document=document_summary(cv) if cv else None,
        cover_letter_document=document_summary(letter) if letter else None,
        other_documents=[document_summary(d) for d in others],
        job=job_detail(db, job) if job else None,
        contacts=contact_summaries(db, related_contacts(db, job)) if job else [],
        outreach=outreach_summaries(db, outreach),
        correspondence=correspondence_out(correspondence),
        timeline=application_timeline(db, app, correspondence),
        tasks=application_tasks(db, app),
        handoff=next(iter(active_handoffs(db, app.id)), None),
    )


# --- browser hand-offs -----------------------------------------------------------------------------------------------------

HANDOFF_ACTIVE = ("waiting", "checking_code")
HANDOFF_GRACE_S = 30  # the worker closes a hand-off at its deadline; past this it died with the page


def active_handoffs(db: Session, application_id: int | None = None) -> list[HandoffOut]:
    """Pages waiting for the user right now, newest first. A row whose worker is gone (Atlas Apply restarted, the task
    ended) is not shown: there is no page behind it any more."""
    now = datetime.now(UTC)
    q = select(BrowserHandoff).where(BrowserHandoff.status.in_(HANDOFF_ACTIVE))
    if application_id is not None:
        q = q.where(BrowserHandoff.application_id == application_id)
    out: list[HandoffOut] = []
    for row in db.scalars(q.order_by(BrowserHandoff.id.desc()).limit(20)):
        deadline = row.deadline if row.deadline.tzinfo else row.deadline.replace(tzinfo=UTC)
        if (now - deadline).total_seconds() > HANDOFF_GRACE_S:
            continue
        if row.task_id is not None and db.scalar(select(Task.status).where(Task.id == row.task_id)) not in (
                None, TaskStatus.RUNNING.value):
            continue
        out.append(handoff_out(db, row))
    return out


def handoff_out(db: Session, row: BrowserHandoff) -> HandoffOut:
    app = db.get(Application, row.application_id)
    job = db.get(Job, app.job_id) if app else None
    deadline = row.deadline if row.deadline.tzinfo else row.deadline.replace(tzinfo=UTC)
    return build(
        HandoffOut,
        row,
        deadline=deadline,
        company_name=job.company_name if job else None,
        job_title=job.title if job else None,
        seconds_left=max(0, int((deadline - datetime.now(UTC)).total_seconds())),
        frame_url=f"/api/handoffs/{row.id}/frame",
    )


# --- approval center ---------------------------------------------------------------------------------------------------------


def approval_job(job: Job) -> ApprovalJob:
    explanation = match_explanation(job)
    return build(
        ApprovalJob,
        job,
        match_summary=explanation.summary,
        main_advantage=explanation.main_advantage,
        potential_concern=explanation.potential_concern,
    )


def approval_applications(db: Session, apps: Sequence[Application]) -> list[ApprovalApplication]:
    if not apps:
        return []
    jobs = jobs_by_id(db, (a.job_id for a in apps))
    doc_ids = _ids(x for a in apps for x in (a.cv_document_id, a.cover_letter_document_id))
    docs = {d.id: d for d in db.scalars(select(Document).where(Document.id.in_(doc_ids)))} if doc_ids else {}
    company_of = {a.id: a.company_id or (jobs[a.job_id].company_id if a.job_id in jobs else None) for a in apps}
    company_ids = _ids(company_of.values())
    job_ids = set(jobs)
    contact_cond = Contact.job_id.in_(job_ids)
    if company_ids:
        contact_cond = or_(contact_cond, Contact.company_id.in_(company_ids))
    contacts = db.scalars(select(Contact).where(contact_cond).order_by(*nulls_last(Contact.confidence), Contact.id)).all()
    by_company: dict[int, list[Contact]] = defaultdict(list)
    by_job: dict[int, list[Contact]] = defaultdict(list)
    for c in contacts:
        if c.job_id in job_ids:
            by_job[c.job_id].append(c)
        if c.company_id:
            by_company[c.company_id].append(c)
    names = company_names(db, [c.company_id for c in contacts])
    outreach_rows = db.scalars(
        select(OutreachMessage)
        .where(or_(OutreachMessage.application_id.in_([a.id for a in apps]), OutreachMessage.job_id.in_(job_ids)))
        .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
    ).all()
    outreach_out = dict(zip((r.id for r in outreach_rows), outreach_summaries(db, outreach_rows), strict=True))
    out = []
    for a in apps:
        job = jobs.get(a.job_id)
        seen: set[int] = set()
        related = []
        for c in [*by_job.get(a.job_id, []), *by_company.get(company_of[a.id] or -1, [])]:
            if c.id not in seen and len(related) < 10:
                seen.add(c.id)
                related.append(contact_summary(c, names.get(c.company_id) if c.company_id else None))
        related_outreach = [
            outreach_out[r.id] for r in outreach_rows if r.application_id == a.id or r.job_id == a.job_id
        ][:10]
        questions = prepared_answers(a)
        cv = docs.get(a.cv_document_id) if a.cv_document_id else None
        letter = docs.get(a.cover_letter_document_id) if a.cover_letter_document_id else None
        out.append(
            build(
                ApprovalApplication,
                a,
                **_job_fields(job),
                job=approval_job(job) if job else None,
                cv_document=document_summary(cv) if cv else None,
                cover_letter_document=document_summary(letter) if letter else None,
                unresolved_questions=[q for q in questions if q.needs_user_input],
                questions_count=len(questions),
                contacts=related,
                outreach=related_outreach,
            )
        )
    return out
