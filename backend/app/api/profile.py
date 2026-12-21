"""Candidate knowledge base: read / replace (versioned), application defaults, revisions, answer bank."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy import select

from app.api.approvals import remember_answer
from app.api.deps import DB, CurrentUser, OwnerUser, actor, client_ip
from app.core.activity import audit
from app.models import CandidateProfile, HumanRequest, HumanRequestStatus, ProfileRevision
from app.profile.schema import ApplicationDefaults, ProfileData
from app.profile.service import PROFILE_ID, get_profile, save_profile
from app.schemas.inputs import AnswerBankIn, ProfilePut
from app.schemas.ops import ProfileOut, ProfileRevisionOut

router = APIRouter(prefix="/api/profile", tags=["profile"])


def validation_422(exc: ValidationError) -> HTTPException:
    """FastAPI-shaped validation error (``{"detail": [{loc, msg, type}]}``)."""
    errors = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")} for e in exc.errors()]
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, errors)


def profile_out(db: DB) -> ProfileOut:
    row = db.get(CandidateProfile, PROFILE_ID)
    return ProfileOut(
        version=row.version if row else 0,
        data=get_profile(db),
        master_cv_version_id=row.master_cv_version_id if row else None,
        updated_at=row.updated_at if row else None,
    )


def _sync_confirmations(db: DB, profile: ProfileData) -> None:
    """Confirmations answered by editing the profile close their open Approval Center requests."""
    now = datetime.now(UTC)
    for c in profile.confirmations:
        if not c.answer:
            continue
        for hr in db.scalars(select(HumanRequest).where(
                HumanRequest.answer_target == f"profile.confirmation:{c.id}",
                HumanRequest.status == HumanRequestStatus.OPEN.value)):
            hr.status, hr.answer, hr.answered_at = HumanRequestStatus.ANSWERED.value, c.answer, now


@router.get("", response_model=ProfileOut)
def read_profile(db: DB, user: CurrentUser) -> ProfileOut:
    return profile_out(db)


@router.put("", response_model=ProfileOut)
def replace_profile(body: ProfilePut, db: DB, user: OwnerUser) -> ProfileOut:
    save_profile(db, body.data, changed_by=actor(user), reason=body.reason.strip())
    _sync_confirmations(db, body.data)
    db.commit()
    return profile_out(db)


@router.patch("/application-defaults", response_model=ProfileOut)
def patch_application_defaults(patch: dict[str, Any], db: DB, user: OwnerUser) -> ProfileOut:
    unknown = sorted(set(patch) - set(ApplicationDefaults.model_fields))
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown application default(s): {', '.join(unknown)}")
    profile = get_profile(db)
    try:
        profile.application_defaults = ApplicationDefaults.model_validate(
            {**profile.application_defaults.model_dump(mode="json"), **patch})
    except ValidationError as exc:
        raise validation_422(exc) from None
    save_profile(db, profile, changed_by=actor(user), reason=f"application defaults: {', '.join(sorted(patch))}")
    db.commit()
    return profile_out(db)


@router.get("/revisions", response_model=list[ProfileRevisionOut])
def revisions(db: DB, user: CurrentUser) -> list[ProfileRevisionOut]:
    rows = db.execute(
        select(ProfileRevision.id, ProfileRevision.version, ProfileRevision.changed_by, ProfileRevision.reason,
               ProfileRevision.created_at).order_by(ProfileRevision.version.desc(), ProfileRevision.id.desc()).limit(500)
    ).all()
    return [ProfileRevisionOut.model_validate(dict(r._mapping)) for r in rows]


@router.post("/answer-bank", response_model=ProfileOut)
def upsert_answer(body: AnswerBankIn, request: Request, db: DB, user: OwnerUser) -> ProfileOut:
    key = body.key.strip()
    updated = remember_answer(db, key, body.question.strip(), body.answer.strip(), actor(user))
    audit(actor(user), "answer_bank.saved", "profile", PROFILE_ID, {"key": key, "applications_updated": updated},
          client_ip(request), db=db)
    db.commit()
    return profile_out(db)


@router.delete("/answer-bank/{key:path}", response_model=ProfileOut)
def delete_answer(key: str, request: Request, db: DB, user: OwnerUser) -> ProfileOut:
    profile = get_profile(db)
    remaining = [e for e in profile.answer_bank if e.key != key]
    if len(remaining) == len(profile.answer_bank):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No saved answer with that key")
    profile.answer_bank = remaining
    save_profile(db, profile, changed_by=actor(user), reason=f"answer bank: removed {key}")
    audit(actor(user), "answer_bank.deleted", "profile", PROFILE_ID, {"key": key}, client_ip(request), db=db)
    db.commit()
    return profile_out(db)

