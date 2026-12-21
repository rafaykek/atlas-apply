"""Approval Center: everything waiting for the user, bulk "Approve & Apply to Selected", and answers to
human requests (which flow into the knowledge base / answer bank and into pending applications)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.applications import approve_application, pause_application, reject_application
from app.api.deps import DB, CurrentUser, OwnerUser, actor, client_ip
from app.api.outreach import approve_outreach, reject_outreach
from app.core.activity import audit
from app.models import (
    Application,
    ApplicationStatus,
    HumanRequest,
    HumanRequestStatus,
    Job,
    OutreachMessage,
    OutreachStatus,
)
from app.profile.schema import AnswerBankEntry
from app.profile.service import get_profile, resolve_confirmation, save_profile
from app.schemas.builders import approval_applications, human_request_out, nulls_last, outreach_details
from app.schemas.entities import ApprovalsOut, BulkOut, BulkResult, HumanRequestOut
from app.schemas.inputs import AnswerIn, BulkIn

log = logging.getLogger("atlas.api.approvals")
router = APIRouter(prefix="/api", tags=["approvals"])

PENDING_APPLICATION = (ApplicationStatus.DRAFTING.value, ApplicationStatus.NEEDS_REVIEW.value,
                       ApplicationStatus.NEEDS_HUMAN.value)
# Profile confirmations whose answers are also reusable application answers.
CONFIRMATION_BANK_KEYS = {
    "c-citizenship": "citizenship_and_work_rights",
    "c-salary": "salary_expectations_general",
    "c-notice": "notice_period",
}


# --- answer propagation ----------------------------------------------------------------------------------------------


def _match_option(answer: str, options: list[str]) -> str | None:
    wanted = answer.strip().casefold()
    return next((o for o in options if o.strip().casefold() == wanted), None)


def _fit(question: dict[str, Any], answer: str, *, strict: bool) -> str | list[str] | None:
    """Shape ``answer`` for the field. With ``strict``, choice fields must match an option exactly."""
    options = [str(o) for o in question.get("options") or [] if o is not None]
    if not options:
        return answer
    if question.get("type") in ("multiselect", "checkbox"):
        parts = [_match_option(p, options) for p in answer.split(",")]
        if all(parts):
            return parts  # type: ignore[return-value]
        return None if strict else [answer]
    return _match_option(answer, options) or (None if strict else answer)


def _recount(app: Application, questions: list[dict[str, Any]]) -> None:
    app.questions = questions
    app.unresolved_count = sum(1 for q in questions if q.get("needs_user_input"))


def _local_apply_bank_answer(db: Session, key: str, answer: str) -> int:
    """Fill every pending application question keyed ``key`` (manual per-application answers are kept)."""
    changed = 0
    apps = db.scalars(select(Application).where(Application.status.in_(PENDING_APPLICATION))).all()
    for app in apps:
        questions = [dict(q) for q in (app.questions or []) if isinstance(q, dict)]
        touched = False
        for q in questions:
            if q.get("answer_key") != key or q.get("answer_source") in ("user", "document"):
                continue
            value = _fit(q, answer, strict=True)
            if value is None:
                q["note"] = "The saved answer doesn't match this form's options; please choose one."
                q["needs_user_input"] = True
            else:
                q.update(answer=value, answer_source="answer_bank", needs_user_input=False,
                         provenance=f"answer_bank:{key}", confidence=1.0)
            touched = True
        if touched:
            _recount(app, questions)
            changed += 1
    return changed


def _local_apply_field_answer(db: Session, application_id: int, field_id: str, answer: str) -> bool:
    app = db.get(Application, application_id)
    if app is None or app.status not in (*PENDING_APPLICATION, ApplicationStatus.PAUSED.value):
        return False
    questions = [dict(q) for q in (app.questions or []) if isinstance(q, dict)]
    for q in questions:
        if str(q.get("id")) == str(field_id):
            q.update(answer=_fit(q, answer, strict=False), answer_source="user", needs_user_input=False,
                     provenance="user:human_request", confidence=1.0)
            _recount(app, questions)
            return True
    return False


def _agent_helper(name: str) -> Callable[..., Any] | None:
    """The application agent's own propagation helper, when that module is installed."""
    try:
        from app.agents import application as agent_module
    except ImportError:
        return None
    except Exception:  # pragma: no cover - a broken agent module must not break the API
        log.exception("app.agents.application failed to import; using built-in answer propagation")
        return None
    return getattr(agent_module, name, None)


def apply_bank_answer(db: Session, key: str, answer: str) -> int:
    helper = _agent_helper("apply_bank_answer")
    if helper is not None:
        try:
            return int(helper(db, key, answer) or 0)
        except TypeError:
            log.warning("apply_bank_answer signature mismatch; using built-in propagation", exc_info=True)
    return _local_apply_bank_answer(db, key, answer)


def apply_field_answer(db: Session, application_id: int, field_id: str, answer: str) -> bool:
    helper = _agent_helper("apply_field_answer")
    if helper is not None:
        try:
            result = helper(db, application_id, field_id, answer)
            return True if result is None else bool(result)
        except TypeError:
            log.warning("apply_field_answer signature mismatch; using built-in propagation", exc_info=True)
    return _local_apply_field_answer(db, application_id, field_id, answer)


def upsert_bank_entry(db: Session, key: str, question: str, answer: str, changed_by: str) -> None:
    profile = get_profile(db)
    entry = AnswerBankEntry(key=key, question=question, answer=answer, source="user_confirmed",
                            updated_at=datetime.now(UTC).isoformat())
    entries = list(profile.answer_bank)
    index = next((i for i, e in enumerate(entries) if e.key == key), None)
    if index is None:
        entries.append(entry)
    else:
        entries[index] = entry
    profile.answer_bank = entries
    save_profile(db, profile, changed_by=changed_by, reason=f"answer bank: {key}")


def close_requests_for_key(db: Session, key: str, answer: str, exclude_id: int | None = None) -> int:
    """Mark open requests asking for the same answer-bank key as answered."""
    rows = db.scalars(select(HumanRequest).where(
        HumanRequest.status == HumanRequestStatus.OPEN.value,
        or_(HumanRequest.dedupe_key == f"answer:{key}", HumanRequest.answer_target == f"bank:{key}"),
    )).all()
    now = datetime.now(UTC)
    for hr in rows:
        if hr.id != exclude_id:
            hr.status, hr.answer, hr.answered_at = HumanRequestStatus.ANSWERED.value, answer, now
    return len(rows)


def remember_answer(db: Session, key: str, question: str, answer: str, changed_by: str, *, store: bool = True,
                    exclude_id: int | None = None) -> int:
    """Answer bank upsert + propagation to pending applications + closing duplicate requests."""
    if store:
        upsert_bank_entry(db, key, question, answer, changed_by)
    updated = apply_bank_answer(db, key, answer)
    close_requests_for_key(db, key, answer, exclude_id=exclude_id)
    return updated


# --- endpoints ---------------------------------------------------------------------------------------------------------


@router.get("/approvals", response_model=ApprovalsOut)
def approvals(db: DB, user: CurrentUser) -> ApprovalsOut:
    review_first = (Application.status != ApplicationStatus.NEEDS_REVIEW.value)
    apps = db.scalars(
        select(Application).join(Job, Job.id == Application.job_id)
        .where(Application.status.in_((ApplicationStatus.NEEDS_REVIEW.value, ApplicationStatus.NEEDS_HUMAN.value)))
        .order_by(review_first, *nulls_last(Job.priority_score), Application.id)
    ).all()
    outreach = db.scalars(
        select(OutreachMessage).where(OutreachMessage.status == OutreachStatus.NEEDS_REVIEW.value)
        .order_by(OutreachMessage.created_at, OutreachMessage.id)
    ).all()
    requests = db.scalars(
        select(HumanRequest).where(HumanRequest.status == HumanRequestStatus.OPEN.value)
        .order_by(HumanRequest.created_at, HumanRequest.id)
    ).all()
    needs_human = sum(1 for a in apps if a.status == ApplicationStatus.NEEDS_HUMAN.value)
    return ApprovalsOut(
        applications=approval_applications(db, apps),
        outreach=outreach_details(db, outreach),
        human_requests=[human_request_out(r) for r in requests],
        counts={"applications": len(apps) - needs_human, "outreach": len(outreach),
                "human_requests": len(requests), "needs_human": needs_human},
    )


@router.post("/approvals/bulk", response_model=BulkOut)
def bulk(body: BulkIn, request: Request, db: DB, user: OwnerUser) -> BulkOut:
    ip = client_ip(request)
    results: list[BulkResult] = []

    def run(kind: str, item_id: int, action: Callable[[], str]) -> None:
        try:
            new_status = action()
            db.commit()
            results.append(BulkResult(type=kind, id=item_id, ok=True, status=new_status))
        except HTTPException as exc:
            db.rollback()
            results.append(BulkResult(type=kind, id=item_id, ok=False, error=str(exc.detail)))
        except Exception:  # noqa: BLE001 - one bad item must not abort the batch
            db.rollback()
            log.exception("bulk %s failed for %s %s", body.action, kind, item_id)
            results.append(BulkResult(type=kind, id=item_id, ok=False, error="Unexpected error"))

    def app_action(app_id: int) -> str:
        app = db.get(Application, app_id)
        if app is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
        if body.action == "approve":
            approve_application(db, app, user, ip)
        elif body.action == "reject":
            reject_application(db, app, user, ip, "Rejected in bulk")
        else:
            pause_application(db, app, user, ip)
        return app.status

    def outreach_action(msg_id: int) -> str:
        msg = db.get(OutreachMessage, msg_id)
        if msg is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Outreach message not found")
        if body.action == "approve":
            approve_outreach(db, msg, user, ip)
        elif body.action == "reject":
            reject_outreach(db, msg, user, ip, "Rejected in bulk")
        else:
            raise HTTPException(status.HTTP_409_CONFLICT, "Outreach can't be paused; reject it or leave it in review")
        return msg.status

    for app_id in dict.fromkeys(body.application_ids or []):
        run("application", app_id, lambda app_id=app_id: app_action(app_id))
    for msg_id in dict.fromkeys(body.outreach_ids or []):
        run("outreach", msg_id, lambda msg_id=msg_id: outreach_action(msg_id))
    return BulkOut(results=results)


def _get_open_request(db: DB, request_id: int) -> HumanRequest:
    hr = db.get(HumanRequest, request_id)
    if hr is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
    if hr.status != HumanRequestStatus.OPEN.value:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This request was already {hr.status}")
    return hr


@router.post("/human-requests/{request_id}/answer", response_model=HumanRequestOut)
def answer_request(request_id: int, body: AnswerIn, request: Request, db: DB, user: OwnerUser) -> HumanRequestOut:
    hr = _get_open_request(db, request_id)
    answer = body.answer.strip()
    if not answer:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The answer is empty")
    remember = hr.remember_answer if body.remember is None else body.remember
    who = actor(user)
    target = hr.answer_target or ""
    question = hr.title or hr.prompt[:300]
    target_type, key, updated = "none", None, 0

    if target.startswith("bank:"):
        target_type, key = "answer_bank", target.removeprefix("bank:")
        updated = remember_answer(db, key, question, answer, who, store=remember, exclude_id=hr.id)
    elif target.startswith("application:"):
        target_type = "application"
        try:
            _, app_id, _, field_id = target.split(":", 3)
            application_id = int(app_id)
        except ValueError:
            raise HTTPException(status.HTTP_409_CONFLICT, f"Malformed answer target {target!r}") from None
        updated = int(apply_field_answer(db, application_id, field_id, answer))
        app = db.get(Application, application_id)
        field = next((q for q in (app.questions if app else []) or []
                      if isinstance(q, dict) and str(q.get("id")) == field_id), None)
        if body.remember and field and field.get("answer_key"):  # explicit "use for future applications"
            key = str(field["answer_key"])
            updated += remember_answer(db, key, str(field.get("label") or question), answer, who, exclude_id=hr.id)
    elif target.startswith("profile.confirmation:"):
        target_type = "profile_confirmation"
        confirmation_id = target.removeprefix("profile.confirmation:")
        resolve_confirmation(db, confirmation_id, answer, who)
        if bank_key := CONFIRMATION_BANK_KEYS.get(confirmation_id):
            key = bank_key
            confirmation = next((c for c in get_profile(db).confirmations if c.id == confirmation_id), None)
            updated = remember_answer(db, bank_key, confirmation.question if confirmation else question, answer, who,
                                      exclude_id=hr.id)

    now = datetime.now(UTC)
    hr.status, hr.answer, hr.answered_at, hr.remember_answer = HumanRequestStatus.ANSWERED.value, answer, now, remember
    if hr.dedupe_key:  # the same question raised twice (e.g. by two applications) is answered once
        for other in db.scalars(select(HumanRequest).where(HumanRequest.dedupe_key == hr.dedupe_key,
                                                           HumanRequest.status == HumanRequestStatus.OPEN.value,
                                                           HumanRequest.id != hr.id)):
            other.status, other.answer, other.answered_at = HumanRequestStatus.ANSWERED.value, answer, now
    # The answer itself is never written to the audit log (it may be a legal/salary declaration).
    audit(who, "human_request.answered", "human_request", hr.id,
          {"kind": hr.kind, "target_type": target_type, "key": key, "remember": remember,
           "applications_updated": updated}, client_ip(request), db=db)
    db.commit()
    return human_request_out(hr)


@router.post("/human-requests/{request_id}/dismiss", response_model=HumanRequestOut)
def dismiss_request(request_id: int, request: Request, db: DB, user: OwnerUser) -> HumanRequestOut:
    hr = _get_open_request(db, request_id)
    hr.status = HumanRequestStatus.DISMISSED.value
    audit(actor(user), "human_request.dismissed", "human_request", hr.id, {"kind": hr.kind}, client_ip(request), db=db)
    db.commit()
    return human_request_out(hr)

