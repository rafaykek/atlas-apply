"""Outreach drafts: list / detail / edit and the approval gate.

Approving an email whose recipient is the contact's *verified* address enqueues ``outreach.send`` (the
handler re-checks status). Anything else — LinkedIn, other channels, inferred or edited addresses — is
approved as "ready to send manually"; the user then records it with ``/mark-sent``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import func, select, update

from app.api.contacts import clean_email
from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.models import (
    Channel,
    Contact,
    ContactStatus,
    Correspondence,
    CRMStage,
    OutreachMessage,
    OutreachStatus,
    Task,
    TaskStatus,
    User,
)
from app.orchestrator import pipeline
from app.schemas.builders import outreach_details, outreach_summaries
from app.schemas.common import Paged, split_csv
from app.schemas.entities import OutreachDetail, OutreachSummary
from app.schemas.inputs import OutreachPatch, ReasonIn

router = APIRouter(prefix="/api/outreach", tags=["outreach"])

CRM_ORDER = [s.value for s in CRMStage]


def get_outreach(db: DB, outreach_id: int) -> OutreachMessage:
    msg = db.get(OutreachMessage, outreach_id)
    if msg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Outreach message not found")
    return msg


def _detail(db: DB, msg: OutreachMessage) -> OutreachDetail:
    return outreach_details(db, [msg])[0]


def _advance_crm(contact: Contact | None, stage: CRMStage) -> None:
    if contact is None or contact.crm_stage in (CRMStage.DO_NOT_CONTACT.value, CRMStage.CLOSED.value):
        return
    current = CRM_ORDER.index(contact.crm_stage) if contact.crm_stage in CRM_ORDER else -1
    if current < CRM_ORDER.index(stage.value):
        contact.crm_stage = stage.value


def auto_send_allowed(msg: OutreachMessage, contact: Contact | None) -> bool:
    """Email to exactly the contact's verified address — the only case the platform sends itself."""
    return bool(
        msg.channel == Channel.EMAIL.value
        and contact is not None
        and contact.contact_status == ContactStatus.VERIFIED_EMAIL.value
        and contact.email
        and msg.to_address
        and msg.to_address.strip().lower() == contact.email.strip().lower()
    )


def approve_outreach(db: DB, msg: OutreachMessage, user: User, ip: str | None) -> bool:
    """Approve a draft. Returns True when an automatic send was queued."""
    if msg.status != OutreachStatus.NEEDS_REVIEW.value:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Only drafts awaiting review can be approved (status: {msg.status})")
    contact = db.get(Contact, msg.contact_id) if msg.contact_id else None
    if contact is not None and contact.do_not_contact:
        raise HTTPException(status.HTTP_409_CONFLICT, "This contact is marked do-not-contact")
    send = auto_send_allowed(msg, contact)
    msg.status = OutreachStatus.APPROVED.value
    msg.approved_at = datetime.now(UTC)
    msg.error = None
    _advance_crm(contact, CRMStage.OUTREACH_APPROVED)
    audit(actor(user), "outreach.approved", "outreach", msg.id,
          {"delivery": "auto" if send else "manual", "channel": msg.channel}, ip, db=db)
    if send:
        pipeline.on_outreach_approved(msg.id, db=db)
    return send


def reject_outreach(db: DB, msg: OutreachMessage, user: User, ip: str | None, reason: str | None) -> None:
    if msg.status not in (OutreachStatus.NEEDS_REVIEW.value, OutreachStatus.APPROVED.value, OutreachStatus.FAILED.value):
        raise HTTPException(status.HTTP_409_CONFLICT, f"A message with status {msg.status} cannot be rejected")
    previous = msg.status
    msg.status = OutreachStatus.REJECTED.value
    db.execute(
        update(Task)
        .where(Task.dedupe_key == f"send:{msg.id}", Task.status == TaskStatus.QUEUED.value)
        .values(status=TaskStatus.CANCELLED.value, finished_at=datetime.now(UTC), error="cancelled: outreach rejected")
    )
    audit(actor(user), "outreach.rejected", "outreach", msg.id, {"from": previous, "reason": reason}, ip, db=db)


@router.get("", response_model=Paged[OutreachSummary])
def list_outreach(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    channel: str | None = None,
    company_id: int | None = None,
    contact_id: int | None = None,
) -> Paged[OutreachSummary]:
    conds = []
    if statuses := split_csv(status_filter):
        conds.append(OutreachMessage.status.in_(statuses))
    if channels := split_csv(channel):
        conds.append(OutreachMessage.channel.in_(channels))
    if company_id is not None:
        conds.append(OutreachMessage.company_id == company_id)
    if contact_id is not None:
        conds.append(OutreachMessage.contact_id == contact_id)
    total = db.scalar(select(func.count(OutreachMessage.id)).where(*conds)) or 0
    rows = db.scalars(
        select(OutreachMessage).where(*conds).order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
        .offset(paging.offset).limit(paging.page_size)
    ).all()
    return Paged[OutreachSummary](items=outreach_summaries(db, rows), total=total, page=paging.page,
                                  page_size=paging.page_size)


@router.get("/{outreach_id}", response_model=OutreachDetail)
def get_outreach_detail(outreach_id: int, db: DB, user: CurrentUser) -> OutreachDetail:
    return _detail(db, get_outreach(db, outreach_id))


@router.patch("/{outreach_id}", response_model=OutreachDetail)
def patch_outreach(outreach_id: int, body: OutreachPatch, request: Request, db: DB, user: OwnerUser) -> OutreachDetail:
    msg = get_outreach(db, outreach_id)
    if msg.status != OutreachStatus.NEEDS_REVIEW.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only drafts awaiting review can be edited")
    sent = body.model_fields_set
    if "subject" in sent:
        msg.subject = body.subject
    if "body" in sent and body.body is not None:
        msg.body = body.body
    if "to_address" in sent:
        msg.to_address = clean_email(body.to_address)
    audit(actor(user), "outreach.edited", "outreach", msg.id, {"fields": sorted(sent)}, client_ip(request), db=db)
    db.commit()
    return _detail(db, msg)


@router.post("/{outreach_id}/approve", response_model=OutreachDetail)
def approve(outreach_id: int, request: Request, db: DB, user: OwnerUser) -> OutreachDetail:
    msg = get_outreach(db, outreach_id)
    approve_outreach(db, msg, user, client_ip(request))
    db.commit()
    return _detail(db, msg)


@router.post("/{outreach_id}/reject", response_model=OutreachDetail)
def reject(outreach_id: int, request: Request, db: DB, user: OwnerUser, body: ReasonIn | None = None) -> OutreachDetail:
    msg = get_outreach(db, outreach_id)
    reject_outreach(db, msg, user, client_ip(request), body.reason if body else None)
    db.commit()
    return _detail(db, msg)


@router.post("/{outreach_id}/mark-sent", response_model=OutreachDetail)
def mark_sent(outreach_id: int, request: Request, db: DB, user: OwnerUser) -> OutreachDetail:
    msg = get_outreach(db, outreach_id)
    if msg.status not in (OutreachStatus.NEEDS_REVIEW.value, OutreachStatus.APPROVED.value, OutreachStatus.FAILED.value):
        raise HTTPException(status.HTTP_409_CONFLICT, f"A message with status {msg.status} cannot be marked as sent")
    now = datetime.now(UTC)
    contact = db.get(Contact, msg.contact_id) if msg.contact_id else None
    msg.status = OutreachStatus.SENT.value
    msg.sent_at = now
    msg.approved_at = msg.approved_at or now
    msg.error = None
    if contact is not None:
        contact.last_contacted_at = now
        _advance_crm(contact, CRMStage.OUTREACH_SENT)
    db.add(Correspondence(
        direction="outbound", channel=msg.channel, contact_id=msg.contact_id,
        company_id=msg.company_id or (contact.company_id if contact else None), application_id=msg.application_id,
        outreach_id=msg.id, to_address=msg.to_address, subject=msg.subject, body_text=msg.body or "",
        occurred_at=now, classification="other", summary="Sent manually by you", meta={"manual": True},
    ))
    audit(actor(user), "outreach.marked_sent", "outreach", msg.id, {"channel": msg.channel}, client_ip(request), db=db)
    db.commit()
    return _detail(db, msg)
