"""Applications: list / board / detail, answer edits, and the user-side state machine (approve, reject,
pause/resume, regenerate, manual submission records, retry). Nothing here submits anything: approval only
enqueues ``application.submit``, whose handler re-checks the status before acting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import func, or_, select, update

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.api.documents import file_response, safe_data_path
from app.core.activity import audit
from app.core.settings_store import AutomationPrefs, get_section
from app.models import (
    Application,
    ApplicationStatus,
    AuditLog,
    Job,
    Task,
    TaskStatus,
    User,
)
from app.orchestrator import kinds, pipeline
from app.schemas.builders import (
    EVIDENCE_FILE_RE,
    application_detail,
    application_summaries,
    jobs_by_id,
    nulls_last,
    unresolved,
)
from app.schemas.common import Paged, TaskRef, humanize, like_pattern, split_csv
from app.schemas.entities import ApplicationBoard, ApplicationDetail, ApplicationSummary
from app.schemas.inputs import ApplicationPatch, MarkSubmittedIn, ReasonIn, RegenerateIn

router = APIRouter(prefix="/api/applications", tags=["applications"])

S = ApplicationStatus
POST_SUBMISSION = {S.SUBMITTED, S.FOLLOW_UP_DUE, S.RECRUITER_RESPONSE, S.INTERVIEW, S.TECHNICAL_ASSESSMENT,
                   S.FINAL_INTERVIEW, S.OFFER, S.REJECTED, S.WITHDRAWN, S.CLOSED}
MANUAL_TARGETS = {S.RECRUITER_RESPONSE, S.INTERVIEW, S.TECHNICAL_ASSESSMENT, S.FINAL_INTERVIEW, S.OFFER, S.REJECTED,
                  S.WITHDRAWN, S.CLOSED}
ANSWER_EDITABLE = {S.DRAFTING, S.NEEDS_REVIEW, S.NEEDS_HUMAN, S.PAUSED, S.FAILED, S.APPROVED}
PAUSABLE = {S.DRAFTING, S.NEEDS_REVIEW, S.APPROVED, S.NEEDS_HUMAN}
REJECTABLE = {S.DRAFTING, S.NEEDS_REVIEW, S.APPROVED, S.NEEDS_HUMAN, S.PAUSED, S.FAILED}
REGENERATABLE = {S.DRAFTING, S.NEEDS_REVIEW, S.NEEDS_HUMAN, S.PAUSED, S.FAILED}
ATTESTABLE = {S.DRAFTING, S.NEEDS_REVIEW, S.APPROVED, S.SUBMITTING, S.NEEDS_HUMAN, S.PAUSED, S.FAILED}
BOARD_COLUMN_LIMIT = 200


def _now() -> datetime:
    return datetime.now(UTC)


def get_application(db: DB, application_id: int) -> Application:
    app = db.get(Application, application_id)
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    return app


def recount(app: Application) -> int:
    app.unresolved_count = len(unresolved(app))
    return app.unresolved_count


def cancel_queued_submit(db: DB, application_id: int) -> None:
    db.execute(
        update(Task)
        .where(Task.dedupe_key == f"submit:{application_id}", Task.status == TaskStatus.QUEUED.value)
        .values(status=TaskStatus.CANCELLED.value, finished_at=_now(), error="cancelled: application changed by user")
    )


def _conflict(message: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, message)


# --- state transitions (shared with the Approval Center bulk endpoint) ------------------------------------------------


def approve_application(db: DB, app: Application, user: User, ip: str | None) -> None:
    if app.status != S.NEEDS_REVIEW:
        raise _conflict(f"Only applications awaiting review can be approved (status: {app.status})")
    open_questions = unresolved(app)
    if app.unresolved_count > 0 or open_questions:
        labels = ", ".join(str(q.get("label") or q.get("id")) for q in open_questions) or "see Readiness"
        count = max(app.unresolved_count, len(open_questions))
        raise _conflict(f"{count} unresolved question(s) must be answered first: {labels}")
    app.status = S.APPROVED.value
    app.status_reason = None
    app.approved_at = _now()
    app.approved_by = user.id
    audit(actor(user), "application.approved", "application", app.id, {"job_id": app.job_id}, ip, db=db)
    pipeline.on_application_approved(app.id, db=db)


def reject_application(db: DB, app: Application, user: User, ip: str | None, reason: str | None) -> None:
    if app.status not in REJECTABLE:
        raise _conflict(f"An application with status {app.status} cannot be discarded")
    previous = app.status
    app.status = S.DISCARDED.value
    app.status_reason = reason or "Rejected by user"
    cancel_queued_submit(db, app.id)
    audit(actor(user), "application.rejected", "application", app.id, {"from": previous, "to": app.status,
                                                                         "reason": reason}, ip, db=db)


def pause_application(db: DB, app: Application, user: User, ip: str | None) -> None:
    if app.status not in PAUSABLE:
        raise _conflict(f"An application with status {app.status} cannot be paused")
    previous = app.status
    app.status = S.PAUSED.value
    app.status_reason = f"Paused by user (was {humanize(previous).lower()})"
    cancel_queued_submit(db, app.id)
    audit(actor(user), "application.paused", "application", app.id, {"from": previous, "to": app.status}, ip, db=db)


def resume_application(db: DB, app: Application, user: User, ip: str | None) -> None:
    if app.status != S.PAUSED:
        raise _conflict("Only paused applications can be resumed")
    last_pause = db.scalar(
        select(AuditLog.details).where(AuditLog.action == "application.paused", AuditLog.entity_type == "application",
                                       AuditLog.entity_id == app.id).order_by(AuditLog.id.desc()).limit(1)
    )
    previous = (last_pause or {}).get("from") if isinstance(last_pause, dict) else None
    if previous not in {s.value for s in PAUSABLE}:
        previous = S.NEEDS_REVIEW.value if app.prepared_at else S.DRAFTING.value
    if previous == S.APPROVED and recount(app) > 0:
        previous = S.NEEDS_REVIEW.value
    app.status = previous
    app.status_reason = None
    audit(actor(user), "application.resumed", "application", app.id, {"from": S.PAUSED.value, "to": previous}, ip, db=db)
    if previous == S.APPROVED:
        pipeline.on_application_approved(app.id, db=db)
    elif previous == S.DRAFTING:
        pipeline.request_application(app.job_id, db=db)


# --- endpoints ------------------------------------------------------------------------------------------------------------------


@router.get("", response_model=Paged[ApplicationSummary])
def list_applications(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    q: str | None = None,
    sort: Literal["updated", "priority", "submitted"] = "updated",
) -> Paged[ApplicationSummary]:
    statuses = split_csv(status_filter)
    conds = []
    if statuses:
        conds.append(Application.status.in_(statuses))
    if q and q.strip():
        pattern = like_pattern(q)
        conds.append(or_(Job.title.ilike(pattern, escape="\\"), Job.company_name.ilike(pattern, escape="\\")))
    order = {
        "updated": [Application.updated_at.desc(), Application.id.desc()],
        "priority": [*nulls_last(Job.priority_score), Application.updated_at.desc()],
        "submitted": [*nulls_last(Application.submitted_at), Application.id.desc()],
    }[sort]
    base = select(Application, Job).join(Job, Job.id == Application.job_id).where(*conds)
    total = db.scalar(select(func.count(Application.id)).join(Job, Job.id == Application.job_id).where(*conds)) or 0
    rows = db.execute(base.order_by(*order).offset(paging.offset).limit(paging.page_size)).all()
    items = application_summaries(db, [a for a, _ in rows], jobs={j.id: j for _, j in rows})
    return Paged[ApplicationSummary](items=items, total=total, page=paging.page, page_size=paging.page_size)


@router.get("/board", response_model=ApplicationBoard)
def board(db: DB, user: CurrentUser) -> ApplicationBoard:
    ranked = (
        select(Application.id, func.row_number().over(
            partition_by=Application.status, order_by=(Application.updated_at.desc(), Application.id.desc())).label("rn"))
        .subquery()
    )
    apps = db.scalars(
        select(Application).join(ranked, ranked.c.id == Application.id).where(ranked.c.rn <= BOARD_COLUMN_LIMIT)
        .order_by(Application.updated_at.desc(), Application.id.desc())
    ).all()
    summaries = application_summaries(db, apps, jobs=jobs_by_id(db, (a.job_id for a in apps)))
    return ApplicationBoard.model_validate({
        "columns": [
            {"status": s.value, "label": humanize(s.value), "items": [x for x in summaries if x.status == s.value]}
            for s in ApplicationStatus
        ]
    })


@router.get("/{application_id}", response_model=ApplicationDetail)
def get_application_detail(application_id: int, db: DB, user: CurrentUser) -> ApplicationDetail:
    return application_detail(db, get_application(db, application_id))


@router.get("/{application_id}/evidence/screenshot", include_in_schema=False)
def evidence_screenshot(application_id: int, db: DB, user: CurrentUser) -> Response:
    app = get_application(db, application_id)
    raw = app.submission_evidence if isinstance(app.submission_evidence, dict) else {}
    path = safe_data_path(raw.get("screenshot_path"))
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Screenshot not found")
    return file_response(path, filename=f"application-{app.id}-confirmation{path.suffix}", inline=True)


@router.get("/{application_id}/evidence/files/{name}", include_in_schema=False)
def evidence_file(application_id: int, name: str, db: DB, user: CurrentUser) -> Response:
    """One screenshot from a submission attempt (PNG only; see ``submission_screenshots``)."""
    app = get_application(db, application_id)
    path = safe_data_path(f"artifacts/{app.id}/{name}") if EVIDENCE_FILE_RE.match(name) else None
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Screenshot not found")
    return file_response(path, filename=f"application-{app.id}-{name}", inline=True)


@router.patch("/{application_id}", response_model=ApplicationDetail)
def patch_application(application_id: int, body: ApplicationPatch, request: Request, db: DB,
                      user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    sent = body.model_fields_set
    ip = client_ip(request)
    if body.answers:
        if app.status not in ANSWER_EDITABLE:
            raise _conflict(f"Answers can't be edited once the application is {app.status}")
        edits = {str(e.id): e.answer for e in body.answers}
        questions = [dict(q) for q in (app.questions or []) if isinstance(q, dict)]
        known = {str(q.get("id")) for q in questions}
        if unknown := sorted(set(edits) - known):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown question id(s): {', '.join(unknown)}")
        for q in questions:
            qid = str(q.get("id"))
            if qid in edits:
                q.update(answer=edits[qid], answer_source="user", needs_user_input=False, provenance="user:dashboard",
                         confidence=1.0)
        app.questions = questions
        recount(app)
        if app.status == S.APPROVED:  # what was approved changed: approval must be given again
            app.status = S.NEEDS_REVIEW.value
            app.status_reason = "Answers edited after approval; please re-approve"
            cancel_queued_submit(db, app.id)
        audit(actor(user), "application.answers_updated", "application", app.id,
              {"question_ids": sorted(edits)}, ip, db=db)  # values deliberately not logged
    if "status" in sent and body.status and body.status != app.status:
        if body.status not in {s.value for s in MANUAL_TARGETS}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                f"Status can only be set manually to: {', '.join(sorted(MANUAL_TARGETS))}")
        if app.status not in POST_SUBMISSION:
            raise _conflict("Manual status changes are only possible after the application was submitted")
        audit(actor(user), "application.status_changed", "application", app.id,
              {"from": app.status, "to": body.status}, ip, db=db)
        app.status = body.status
        app.status_reason = "Updated by user"
        if body.status in {S.REJECTED, S.WITHDRAWN, S.CLOSED, S.OFFER}:
            app.next_follow_up_at = None
    if "notes" in sent:
        app.notes = body.notes
    if "outcome_notes" in sent:
        app.outcome_notes = body.outcome_notes
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/approve", response_model=ApplicationDetail)
def approve(application_id: int, request: Request, db: DB, user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    approve_application(db, app, user, client_ip(request))
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/reject", response_model=ApplicationDetail)
def reject(application_id: int, request: Request, db: DB, user: OwnerUser,
           body: ReasonIn | None = None) -> ApplicationDetail:
    app = get_application(db, application_id)
    reject_application(db, app, user, client_ip(request), (body.reason if body else None))
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/pause", response_model=ApplicationDetail)
def pause(application_id: int, request: Request, db: DB, user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    pause_application(db, app, user, client_ip(request))
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/resume", response_model=ApplicationDetail)
def resume(application_id: int, request: Request, db: DB, user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    resume_application(db, app, user, client_ip(request))
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/regenerate", response_model=TaskRef)
def regenerate(application_id: int, body: RegenerateIn, request: Request, db: DB, user: OwnerUser) -> TaskRef:
    app = get_application(db, application_id)
    if app.status not in REGENERATABLE:
        raise _conflict(f"Documents can't be regenerated while the application is {app.status}")
    extra = {"instructions": body.instructions} if body.instructions else {}
    # request_now: a regeneration asked for while the same work is queued (e.g. deferred until the budget resets)
    # is merged into that task, so the request and its instructions are not dropped.
    if body.what == "cv":
        agent = "cv_optimizer"
        task_id = pipeline.request_now(kinds.CV_TAILOR, {"application_id": app.id, **extra}, agent=agent,
                                       dedupe_key=f"tailor:{app.id}", entity_type="application", entity_id=app.id,
                                       title="Re-tailoring CV", db=db)
    elif body.what == "cover_letter":
        agent = "cv_optimizer"
        task_id = pipeline.request_now(kinds.DOCUMENT_GENERATE, {"application_id": app.id, "job_id": app.job_id,
                                                                 "kind": "cover_letter", **extra}, agent=agent,
                                       dedupe_key=f"generate:{app.id}:cover_letter", entity_type="application",
                                       entity_id=app.id, title="Rewriting cover letter", db=db)
    else:
        agent, key, what = "application", f"prepare:{app.job_id}", body.what
        queued = db.scalar(select(Task.payload).where(Task.dedupe_key == key, Task.status == TaskStatus.QUEUED.value))
        if what == "answers" and isinstance(queued, dict) and queued.get("regenerate") == "all":
            what = "all"  # redoing everything is already asked for, and covers the answers
        task_id = pipeline.request_now(
            kinds.APPLICATION_PREPARE, {"job_id": app.job_id, "application_id": app.id, "regenerate": what, **extra},
            agent=agent, dedupe_key=key, entity_type="job", entity_id=app.job_id,
            title="Re-preparing application" if what == "all" else "Re-drafting answers", db=db,
            drop_progress=("cv_done", "cover_done") if what == "all" else ())
    audit(actor(user), "application.regenerate_requested", "application", app.id,
          {"what": body.what, "task_id": task_id}, client_ip(request), db=db)
    db.commit()
    return pipeline.task_ref(db, task_id, agent)


def _add_business_days(start: datetime, days: int) -> datetime:
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days -= 1
    return current


@router.post("/{application_id}/mark-submitted", response_model=ApplicationDetail)
def mark_submitted(application_id: int, body: MarkSubmittedIn, request: Request, db: DB,
                   user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    if app.status not in ATTESTABLE:
        raise _conflict(f"Application is already {app.status}")
    now = _now()
    app.status = S.SUBMITTED.value
    app.status_reason = "Submitted manually (user-attested)"
    app.submitted_at = now
    app.submission_evidence = {"type": "user_attested", "text": body.note.strip(), "url": body.confirmation_url,
                               "detected_at": now.isoformat()}
    if app.next_follow_up_at is None:
        prefs = get_section(db, "automation", AutomationPrefs)
        if prefs.follow_up_business_days:
            app.next_follow_up_at = _add_business_days(now, int(prefs.follow_up_business_days[0]))
    cancel_queued_submit(db, app.id)
    audit(actor(user), "application.marked_submitted", "application", app.id,
          {"confirmation_url": body.confirmation_url}, client_ip(request), db=db)
    db.commit()
    return application_detail(db, app)


@router.post("/{application_id}/retry-submit", response_model=ApplicationDetail)
def retry_submit(application_id: int, request: Request, db: DB, user: OwnerUser) -> ApplicationDetail:
    app = get_application(db, application_id)
    if app.status not in {S.NEEDS_HUMAN, S.FAILED}:
        raise _conflict("Only applications that need you or failed can be retried")
    if recount(app) > 0:
        labels = ", ".join(str(q.get("label") or q.get("id")) for q in unresolved(app))
        raise _conflict(f"{app.unresolved_count} unresolved question(s) must be answered first: {labels}")
    previous = app.status
    app.status = S.APPROVED.value
    app.status_reason = None
    if app.approved_at is None:
        app.approved_at = _now()
        app.approved_by = user.id
    audit(actor(user), "application.retry_submit", "application", app.id, {"from": previous, "to": app.status},
          client_ip(request), db=db)
    pipeline.on_application_approved(app.id, db=db)
    db.commit()
    return application_detail(db, app)
