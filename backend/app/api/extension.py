"""The "Fill with Atlas Apply" browser extension: it fills an application form in the user's own Chrome with the answers
and documents Atlas Apply prepared, and records the submission once the user has clicked Submit themselves.

Two kinds of endpoints:

* ``/api/extension/tokens`` — the dashboard (cookie session) creates and revokes the extension's API tokens. A token
  is shown once; only its SHA-256 is stored.
* ``/api/ext/...`` — called by the extension with ``Authorization: Bearer <token>`` (and the CSRF header on POST).
  They read prepared applications and record a submission; nothing here submits a form — the user does.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.api.applications import ATTESTABLE, cancel_queued_submit, get_application
from app.api.deps import DB, OwnerUser, client_ip
from app.api.documents import file_response, safe_data_path
from app.automation.timeutil import add_business_days
from app.core.activity import audit
from app.core.settings_store import AutomationPrefs, get_section
from app.models import (
    ApiToken,
    Application,
    ApplicationStatus,
    Correspondence,
    Document,
    HumanRequest,
    HumanRequestStatus,
    Job,
    User,
)
from app.schemas.builders import unresolved

router = APIRouter(tags=["extension"])

S = ApplicationStatus
TOKEN_PREFIX = "atl_"
FILLABLE = {S.NEEDS_REVIEW, S.APPROVED, S.NEEDS_HUMAN, S.FAILED, S.PAUSED, S.DRAFTING}
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
JOB_NUM_RE = re.compile(r"(?:^|[/=])(\d{6,})(?:$|[/?&#])")


def _now() -> datetime:
    return datetime.now(UTC)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --- tokens (dashboard) ---------------------------------------------------------------------------------------------


class TokenOut(BaseModel):
    id: int
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class TokenCreated(TokenOut):
    token: str  # shown once


class TokenIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)] = "Chrome extension"


def _token_out(row: ApiToken) -> TokenOut:
    return TokenOut(id=row.id, name=row.name, prefix=row.prefix, created_at=row.created_at,
                    last_used_at=row.last_used_at, revoked_at=row.revoked_at)


@router.get("/api/extension/tokens", response_model=list[TokenOut])
def list_tokens(db: DB, user: OwnerUser) -> list[TokenOut]:
    rows = db.scalars(select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.id.desc())).all()
    return [_token_out(r) for r in rows]


@router.post("/api/extension/tokens", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
def create_token(body: TokenIn, request: Request, db: DB, user: OwnerUser) -> TokenCreated:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = ApiToken(user_id=user.id, name=body.name.strip(), token_hash=_hash(token), prefix=token[:10])
    db.add(row)
    db.flush()
    audit(f"user:{user.id}", "extension.token_created", "api_token", row.id, {"name": row.name}, client_ip(request),
          db=db)
    db.commit()
    return TokenCreated(**_token_out(row).model_dump(), token=token)


@router.delete("/api/extension/tokens/{token_id}", response_model=TokenOut)
def revoke_token(token_id: int, request: Request, db: DB, user: OwnerUser) -> TokenOut:
    row = db.get(ApiToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Token not found")
    if row.revoked_at is None:
        row.revoked_at = _now()
        audit(f"user:{user.id}", "extension.token_revoked", "api_token", row.id, {"name": row.name},
              client_ip(request), db=db)
        db.commit()
    return _token_out(row)


# --- the extension's own endpoints (bearer token) ------------------------------------------------------------------


def extension_user(request: Request, db: DB) -> User:
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if not token.startswith(TOKEN_PREFIX):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Connect the extension with an Atlas Apply token "
                                                          "(Settings → Browser extension)")
    row = db.scalar(select(ApiToken).where(ApiToken.token_hash == _hash(token)))
    if row is None or row.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "This token was revoked or doesn't exist; create a new one "
                                                          "in Atlas Apply (Settings → Browser extension)")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active or user.role != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account can't use the extension")
    last = row.last_used_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=UTC)  # SQLite: naive UTC
    if last is None or (_now() - last).total_seconds() > 60:
        row.last_used_at = _now()
        db.commit()
    request.state.user = user
    return user


ExtUser = Annotated[User, Depends(extension_user)]


def _url_keys(url: str | None) -> tuple[str, set[str]]:
    """``host/path`` (no www., no trailing slash) and the job identifiers in a URL (UUIDs, long numbers, gh_jid)."""
    if not url:
        return "", set()
    try:
        u = urlparse(url.strip())
    except ValueError:
        return "", set()
    host = (u.hostname or "").lower().removeprefix("www.")
    path = re.sub(r"/(apply|application)/?$", "", u.path.rstrip("/"), flags=re.I)
    ids = {m.lower() for m in UUID_RE.findall(u.path)}
    ids |= set(JOB_NUM_RE.findall(u.path + "/"))
    for key in ("gh_jid", "jobId", "job_id", "jid"):
        for v in parse_qs(u.query).get(key, []):
            if v.isdigit() and len(v) >= 5:
                ids.add(v)
    return f"{host}{path}".lower(), ids


class ExtApplication(BaseModel):
    id: int
    company_name: str
    job_title: str
    status: str
    apply_url: str | None = None
    unresolved_count: int = 0
    match: str = ""  # url | job_id | recent


def _ext_app(app: Application, job: Job, match: str = "") -> ExtApplication:
    return ExtApplication(id=app.id, company_name=job.company_name or "", job_title=job.title or "",
                          status=app.status, apply_url=app.apply_url or job.apply_url or job.source_url,
                          unresolved_count=len(unresolved(app)), match=match)


@router.get("/api/ext/ping")
def ping(user: ExtUser) -> dict[str, Any]:
    return {"ok": True, "name": user.name or "Atlas Apply user"}


@router.get("/api/ext/match", response_model=list[ExtApplication])
def match(db: DB, user: ExtUser, url: Annotated[str, Query(max_length=4000)]) -> list[ExtApplication]:
    """Prepared applications for the form at ``url`` (best match first), else the most recent ready ones."""
    page, page_ids = _url_keys(url)
    rows = db.execute(
        select(Application, Job).join(Job, Job.id == Application.job_id)
        .where(Application.status.in_([s.value for s in FILLABLE]))
        .order_by(Application.updated_at.desc()).limit(300)
    ).all()
    exact: list[ExtApplication] = []
    by_id: list[ExtApplication] = []
    for app, job in rows:
        hit = ""
        for candidate in (app.apply_url, job.apply_url, job.source_url):
            key, ids = _url_keys(candidate)
            if key and page and (page == key or page.startswith(key + "/") or key.startswith(page + "/")):
                hit = "url"
                break
            if ids & page_ids:
                hit = hit or "job_id"
        if hit == "url":
            exact.append(_ext_app(app, job, "url"))
        elif hit:
            by_id.append(_ext_app(app, job, "job_id"))
    found = exact + by_id
    if found:
        return found[:5]
    recent = [r for r in rows if r[0].status in (S.APPROVED, S.NEEDS_REVIEW, S.NEEDS_HUMAN, S.FAILED)][:15]
    return [_ext_app(app, job, "recent") for app, job in recent]


def _doc_file(db: DB, doc_id: int | None) -> tuple[Document | None, Any]:
    doc = db.get(Document, doc_id) if doc_id else None
    path = safe_data_path((doc.files or {}).get("pdf")) if doc is not None else None
    return doc, path


def _fillable(db: DB, application_id: int) -> Application:
    app = get_application(db, application_id)
    if app.status not in FILLABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This application is {app.status}; nothing to fill")
    return app


@router.get("/api/ext/applications/{application_id}/fill")
def fill_data(application_id: int, db: DB, user: ExtUser) -> dict[str, Any]:
    """Everything the extension needs to fill the form: prepared answers (with how to find each field), the CV
    and cover letter to upload, and the questions still unanswered."""
    app = _fillable(db, application_id)
    job = db.get(Job, app.job_id)
    prefs = get_section(db, "automation", AutomationPrefs)
    fields = []
    for q in app.questions or []:
        if not isinstance(q, dict) or not q.get("id"):
            continue
        fields.append({k: q.get(k) for k in ("id", "label", "type", "required", "options", "kind", "standard_key",
                                             "field_ref", "answer", "sensitive", "needs_user_input")})
    files: dict[str, dict[str, str]] = {}
    _, cv_path = _doc_file(db, app.cv_document_id)
    if cv_path is not None:
        files["resume"] = {"name": cv_path.name, "url": f"/api/ext/applications/{app.id}/files/resume"}
    letter_text = None
    if app.cover_letter_document_id and prefs.cover_letter_policy != "never":
        letter, letter_path = _doc_file(db, app.cover_letter_document_id)
        letter_text = (letter.text or None) if letter is not None else None
        if letter_path is not None:
            files["cover_letter"] = {"name": letter_path.name,
                                     "url": f"/api/ext/applications/{app.id}/files/cover_letter"}
    audit(f"user:{user.id}", "extension.fill_requested", "application", app.id, {}, None, db=db)
    db.commit()
    return {
        "application": _ext_app(app, job).model_dump() if job else {"id": app.id},
        "fields": fields,
        "files": files,
        "cover_letter_text": letter_text,
        "unresolved": [str(q.get("label") or q.get("id")) for q in unresolved(app)],
    }


@router.get("/api/ext/applications/{application_id}/files/{key}", include_in_schema=False)
def fill_file(application_id: int, key: str, db: DB, user: ExtUser) -> Response:
    app = _fillable(db, application_id)
    if key == "resume":
        _, path = _doc_file(db, app.cv_document_id)
    elif key == "cover_letter":
        _, path = _doc_file(db, app.cover_letter_document_id)
    else:
        path = None
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    return file_response(path, filename=path.name, inline=False)


class SubmittedIn(BaseModel):
    url: Annotated[str, Field(max_length=2000)]
    text: Annotated[str, Field(max_length=2000)] = ""  # the confirmation message the page showed
    screenshot: str | None = None  # data:image/png;base64,… of the visible tab


@router.post("/api/ext/applications/{application_id}/submitted")
def submitted(application_id: int, body: SubmittedIn, request: Request, db: DB, user: ExtUser) -> dict[str, Any]:
    """The user submitted the form in their browser: record it with the confirmation page as evidence."""
    app = get_application(db, application_id)
    if app.status not in ATTESTABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Application is already {app.status}")
    now = _now()
    shot_rel = None
    if body.screenshot:
        m = re.match(r"^data:image/png;base64,(.+)$", body.screenshot, re.S)
        try:
            data = base64.b64decode(m.group(1), validate=True) if m else b""
        except (binascii.Error, ValueError):
            data = b""
        if not data.startswith(b"\x89PNG") or len(data) > MAX_SCREENSHOT_BYTES:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The screenshot must be a PNG under 8 MB")
        from app.automation.browser import artifact_dir, relative_to_data

        stamp = now.strftime("%Y%m%dT%H%M%S%f")[:-3] + "Z"
        path = artifact_dir(app.id) / f"{stamp}-extension-confirmation.png"
        path.write_bytes(data)
        shot_rel = relative_to_data(path)
    evidence = {"type": "browser_extension", "text": body.text.strip()[:1000] or None, "url": body.url,
                "screenshot_path": shot_rel, "detected_at": now.isoformat(), "submitted_by": "user"}
    previous = app.status
    app.status = S.SUBMITTED.value
    app.status_reason = "Submitted by you in your browser (recorded by the Atlas Apply extension)"
    app.submitted_at = now
    app.submission_evidence = evidence
    app.last_error = None
    if app.next_follow_up_at is None:
        prefs = get_section(db, "automation", AutomationPrefs)
        days = prefs.follow_up_business_days[0] if prefs.follow_up_business_days else 5
        app.next_follow_up_at = add_business_days(now, days)
    job = db.get(Job, app.job_id)
    db.add(Correspondence(
        direction="outbound", channel="other", company_id=app.company_id, application_id=app.id,
        to_address=body.url[:1000], subject=f"Application submitted: {job.title if job else ''} at "
                                            f"{job.company_name if job else ''}",
        body_text=f"Submitted by you in your browser (Atlas Apply extension).\nConfirmation: {body.text.strip()[:500]}",
        occurred_at=now, classification="other", meta={"kind": "application_submission", "evidence": evidence},
    ))
    for hr in db.scalars(select(HumanRequest).where(
            or_(HumanRequest.dedupe_key.like(f"submit:{app.id}:%"), HumanRequest.dedupe_key == f"submit:{app.id}"),
            HumanRequest.status == HumanRequestStatus.OPEN.value)):
        hr.status = HumanRequestStatus.ANSWERED.value
        hr.answer = "Submitted in the browser (Atlas Apply extension)"
        hr.answered_at = now
    cancel_queued_submit(db, app.id)
    audit(f"user:{user.id}", "application.submitted", "application", app.id,
          {"evidence": evidence, "method": "browser_extension", "from": previous}, client_ip(request), db=db)
    db.commit()
    return {"ok": True, "application_id": app.id, "status": app.status,
            "screenshot_saved": shot_rel is not None}
