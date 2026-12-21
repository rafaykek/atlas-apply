"""Recruiter CRM: contacts list / kanban board / detail, manual add, edits and outreach drafting."""

from __future__ import annotations

from collections import defaultdict

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, or_, select

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.models import (
    Company,
    Contact,
    ContactRole,
    ContactStatus,
    CRMStage,
    Job,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
)
from app.orchestrator import kinds
from app.orchestrator.queue import enqueue
from app.schemas.builders import company_names, contact_detail, contact_summaries
from app.schemas.common import Paged, TaskRef, humanize, like_pattern, split_csv
from app.schemas.entities import ContactBoard, ContactDetail, ContactSummary
from app.schemas.inputs import ContactCreate, ContactPatch, DraftOutreachIn

router = APIRouter(prefix="/api/contacts", tags=["contacts"])

BOARD_COLUMN_LIMIT = 200
USER_EMAIL_SOURCE = "added by user"


def clean_email(value: str | None) -> str | None:
    """Validate a user-entered address ("" / null → None); 422 when malformed."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        return validate_email(value, check_deliverability=False).normalized
    except EmailNotValidError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid email address: {exc}") from None


def get_contact(db: DB, contact_id: int) -> Contact:
    contact = db.get(Contact, contact_id)
    if contact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contact not found")
    return contact


def _status_without_email(contact: Contact) -> str:
    return ContactStatus.PUBLIC_PROFILE.value if (contact.linkedin_url or contact.profile_url) else ContactStatus.UNAVAILABLE.value


@router.get("", response_model=Paged[ContactSummary])
def list_contacts(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    q: str | None = None,
    company_id: int | None = None,
    crm_stage: str | None = None,
    role_category: str | None = None,
    contact_status: str | None = None,
) -> Paged[ContactSummary]:
    conds = []
    stmt = select(Contact)
    if q and q.strip():
        pattern = like_pattern(q)
        stmt = stmt.outerjoin(Company, Company.id == Contact.company_id)
        conds.append(or_(Contact.name.ilike(pattern, escape="\\"), Contact.title.ilike(pattern, escape="\\"),
                         Contact.email.ilike(pattern, escape="\\"), Company.name.ilike(pattern, escape="\\")))
    if company_id is not None:
        conds.append(Contact.company_id == company_id)
    for column, raw in ((Contact.crm_stage, crm_stage), (Contact.role_category, role_category),
                        (Contact.contact_status, contact_status)):
        if values := split_csv(raw):
            conds.append(column.in_(values))
    total = db.scalar(select(func.count()).select_from(stmt.where(*conds).subquery())) or 0
    rows = db.scalars(
        stmt.where(*conds).order_by(Contact.updated_at.desc(), Contact.id.desc()).offset(paging.offset).limit(paging.page_size)
    ).all()
    return Paged[ContactSummary](items=contact_summaries(db, rows), total=total, page=paging.page,
                                 page_size=paging.page_size)


@router.get("/board", response_model=ContactBoard)
def board(db: DB, user: CurrentUser) -> ContactBoard:
    ranked = (
        select(Contact.id, func.row_number().over(partition_by=Contact.crm_stage,
                                                  order_by=(Contact.updated_at.desc(), Contact.id.desc())).label("rn"))
        .subquery()
    )
    rows = db.scalars(
        select(Contact).join(ranked, ranked.c.id == Contact.id).where(ranked.c.rn <= BOARD_COLUMN_LIMIT)
        .order_by(Contact.updated_at.desc(), Contact.id.desc())
    ).all()
    names = company_names(db, [c.company_id for c in rows])
    grouped: dict[str, list[Contact]] = defaultdict(list)
    for c in rows:
        grouped[c.crm_stage].append(c)
    return ContactBoard.model_validate({
        "columns": [
            {"stage": s.value, "label": humanize(s.value), "items": contact_summaries(db, grouped.get(s.value, []), names)}
            for s in CRMStage
        ]
    })


@router.get("/{contact_id}", response_model=ContactDetail)
def get_contact_detail(contact_id: int, db: DB, user: CurrentUser) -> ContactDetail:
    return contact_detail(db, get_contact(db, contact_id))


@router.post("", response_model=ContactDetail)
def add_contact(body: ContactCreate, request: Request, db: DB, user: OwnerUser) -> ContactDetail:
    if db.get(Company, body.company_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company not found")
    role = body.role_category or ContactRole.OTHER.value
    if role not in {r.value for r in ContactRole}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown role_category {role!r}")
    email = clean_email(body.email)
    contact = Contact(
        company_id=body.company_id,
        name=body.name.strip(),
        title=(body.title or "").strip() or None,
        role_category=role,
        linkedin_url=(body.linkedin_url or "").strip() or None,
        email=email,
        email_source=USER_EMAIL_SOURCE if email else None,
        notes=body.notes,
        confidence=1.0,
        sources=[],
    )
    contact.contact_status = ContactStatus.VERIFIED_EMAIL.value if email else _status_without_email(contact)
    db.add(contact)
    db.flush()
    audit(actor(user), "contact.created", "contact", contact.id, {"company_id": contact.company_id},
          client_ip(request), db=db)
    db.commit()
    return contact_detail(db, contact)


@router.patch("/{contact_id}", response_model=ContactDetail)
def patch_contact(contact_id: int, body: ContactPatch, request: Request, db: DB, user: OwnerUser) -> ContactDetail:
    contact = get_contact(db, contact_id)
    sent = body.model_fields_set
    if "crm_stage" in sent and body.crm_stage:
        if body.crm_stage not in {s.value for s in CRMStage}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown crm_stage {body.crm_stage!r}")
        contact.crm_stage = body.crm_stage
        if body.crm_stage == CRMStage.DO_NOT_CONTACT.value:
            contact.do_not_contact = True
    if "do_not_contact" in sent and body.do_not_contact is not None:
        contact.do_not_contact = body.do_not_contact
        if body.do_not_contact:
            contact.crm_stage = CRMStage.DO_NOT_CONTACT.value
            contact.next_follow_up_at = None
            # Nothing pending may go out to someone who asked not to be contacted.
            for msg in db.scalars(select(OutreachMessage).where(
                    OutreachMessage.contact_id == contact.id,
                    OutreachMessage.status.in_((OutreachStatus.NEEDS_REVIEW.value, OutreachStatus.APPROVED.value)))):
                msg.status = OutreachStatus.CANCELLED.value
        elif contact.crm_stage == CRMStage.DO_NOT_CONTACT.value:
            contact.crm_stage = CRMStage.CLOSED.value
    if "notes" in sent:
        contact.notes = body.notes
    if "title" in sent:
        contact.title = (body.title or "").strip() or None
    if "email" in sent:
        email = clean_email(body.email)
        if email != contact.email:
            contact.email = email
            contact.email_source = USER_EMAIL_SOURCE if email else None
            contact.contact_status = ContactStatus.VERIFIED_EMAIL.value if email else _status_without_email(contact)
    audit(actor(user), "contact.updated", "contact", contact.id, {"fields": sorted(sent)}, client_ip(request), db=db)
    db.commit()
    return contact_detail(db, contact)


@router.post("/{contact_id}/draft-outreach", response_model=TaskRef)
def draft_outreach(contact_id: int, body: DraftOutreachIn, db: DB, user: OwnerUser) -> TaskRef:
    contact = get_contact(db, contact_id)
    if contact.do_not_contact:
        raise HTTPException(status.HTTP_409_CONFLICT, "This contact is marked do-not-contact")
    if body.job_id is not None and db.get(Job, body.job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    kind = body.kind or OutreachKind.INITIAL.value
    if kind not in {k.value for k in OutreachKind}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown outreach kind {kind!r}")
    payload = {"contact_id": contact.id, "kind": kind}
    if body.job_id is not None:
        payload["job_id"] = body.job_id
    task_id = enqueue(kinds.OUTREACH_DRAFT, payload, dedupe_key=f"outreach-draft:{contact.id}:{body.job_id or 0}:{kind}",
                      entity_type="contact", entity_id=contact.id,
                      title=f"Drafting outreach to {contact.name}"[:300], db=db)
    db.commit()
    return TaskRef(task_id=task_id)
