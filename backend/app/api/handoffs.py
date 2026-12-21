"""Browser hand-offs: a portal check (CAPTCHA, emailed code, "verify you're human") or, in assisted mode, the final
click, waiting for the user in a page the worker keeps open.

Atlas Apply never completes such a check itself. These endpoints only pass the *user's* input to the waiting page — a
code they paste, clicks and keys they make in the live view — or ask the worker to raise its window or give up.
``POST /api/applications/{id}/open-form`` asks for a fresh page: Atlas Apply fills the form and leaves the submit to the
user (assisted mode).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.applications import _conflict, get_application, recount
from app.api.deps import DB, CurrentUser, OwnerUser, actor, client_ip
from app.automation.handoff import ALLOWED_KEYS, frame_file, normalize_code
from app.core.activity import audit
from app.models import ApplicationStatus, BrowserHandoff, BrowserHandoffEvent, Task, TaskStatus
from app.orchestrator import kinds
from app.orchestrator.queue import USER_PRIORITY, enqueue, expedite
from app.schemas.builders import HANDOFF_ACTIVE, active_handoffs, application_detail, handoff_out, unresolved
from app.schemas.entities import ApplicationDetail, HandoffOut

router = APIRouter(prefix="/api", tags=["handoffs"])

S = ApplicationStatus
OPEN_FORM_FROM = {S.NEEDS_REVIEW, S.APPROVED, S.NEEDS_HUMAN, S.FAILED}
VIEWER_TOUCH_S = 2.0  # how often a frame request refreshes viewer_seen_at
MAX_PENDING_EVENTS = 200
MAX_COORD = 10_000.0


class CodeIn(BaseModel):
    code: Annotated[str, Field(min_length=1, max_length=64)]


class InputIn(BaseModel):
    kind: Literal["click", "type", "key", "scroll"]
    x: Annotated[float | None, Field(ge=0, le=MAX_COORD)] = None
    y: Annotated[float | None, Field(ge=0, le=MAX_COORD)] = None
    dy: Annotated[float | None, Field(ge=-3000, le=3000)] = None
    text: Annotated[str | None, Field(max_length=500)] = None
    key: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _handoff(db: DB, handoff_id: int) -> BrowserHandoff:
    row = db.get(BrowserHandoff, handoff_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Hand-off not found")
    return row


def _waiting(db: DB, handoff_id: int) -> BrowserHandoff:
    row = _handoff(db, handoff_id)
    if row.status not in HANDOFF_ACTIVE or not any(h.id == row.id for h in active_handoffs(db, row.application_id)):
        raise _conflict("That page is no longer waiting for you (it was finished, cancelled or timed out)")
    return row


def _send(db: DB, row: BrowserHandoff, kind: str, payload: dict) -> None:
    pending = db.scalar(select(func.count(BrowserHandoffEvent.id)).where(
        BrowserHandoffEvent.handoff_id == row.id, BrowserHandoffEvent.consumed_at.is_(None))) or 0
    if pending >= MAX_PENDING_EVENTS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "The page is busy; try again in a moment")
    db.add(BrowserHandoffEvent(handoff_id=row.id, kind=kind, payload=payload))


@router.get("/handoffs/active", response_model=list[HandoffOut])
def active(db: DB, user: CurrentUser) -> list[HandoffOut]:
    return active_handoffs(db)


@router.get("/handoffs/{handoff_id}", response_model=HandoffOut)
def get_handoff(handoff_id: int, db: DB, user: CurrentUser) -> HandoffOut:
    return handoff_out(db, _handoff(db, handoff_id))


@router.post("/handoffs/{handoff_id}/code", response_model=HandoffOut)
def send_code(handoff_id: int, body: CodeIn, request: Request, db: DB, user: OwnerUser) -> HandoffOut:
    """The code the portal emailed / texted to the user; the worker types it into the waiting page."""
    row = _waiting(db, handoff_id)
    code = normalize_code(body.code)
    if code is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "That doesn't look like a code: letters and digits only, 4–12 characters")
    _send(db, row, "code", {"code": code})
    row.code_error = None
    audit(actor(user), "handoff.code_sent", "application", row.application_id, {"handoff_id": row.id,
                                                                                  "length": len(code)},
          client_ip(request), db=db)
    db.commit()
    return handoff_out(db, row)


@router.post("/handoffs/{handoff_id}/input", status_code=status.HTTP_204_NO_CONTENT)
def send_input(handoff_id: int, body: InputIn, db: DB, user: OwnerUser) -> Response:
    """A click / typed text / key / scroll the user made in the live view (CSS pixels of the page's viewport)."""
    row = _waiting(db, handoff_id)
    if body.kind == "click":
        if body.x is None or body.y is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A click needs x and y")
        payload: dict = {"x": body.x, "y": body.y}
    elif body.kind == "type":
        if not body.text:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Nothing to type")
        payload = {"text": body.text}
    elif body.kind == "key":
        if body.key not in ALLOWED_KEYS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unsupported key {body.key!r}")
        payload = {"key": body.key}
    else:
        payload = {"dy": body.dy or 0, "x": body.x if body.x is not None else 640,
                   "y": body.y if body.y is not None else 400}
    _send(db, row, body.kind, payload)
    row.viewer_seen_at = _now()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/handoffs/{handoff_id}/show", response_model=HandoffOut)
def show_window(handoff_id: int, db: DB, user: OwnerUser) -> HandoffOut:
    """Raise the browser window on the machine running Atlas Apply again (if the user closed / buried it)."""
    row = _waiting(db, handoff_id)
    _send(db, row, "show", {})
    db.commit()
    return handoff_out(db, row)


@router.post("/handoffs/{handoff_id}/cancel", response_model=HandoffOut)
def cancel(handoff_id: int, request: Request, db: DB, user: OwnerUser) -> HandoffOut:
    """Stop waiting: the worker closes the page and the application goes to "needs you" (nothing is submitted)."""
    row = _waiting(db, handoff_id)
    _send(db, row, "cancel", {})
    audit(actor(user), "handoff.cancelled", "application", row.application_id, {"handoff_id": row.id},
          client_ip(request), db=db)
    db.commit()
    return handoff_out(db, row)


@router.get("/handoffs/{handoff_id}/frame", include_in_schema=False)
def frame(handoff_id: int, db: DB, user: OwnerUser) -> Response:
    """The latest screenshot of the waiting page. Asking for frames is what makes the worker take them, so the live
    view costs nothing while nobody watches; 204 until the first one is ready."""
    row = _handoff(db, handoff_id)
    headers = {"Cache-Control": "no-store"}
    if row.status not in HANDOFF_ACTIVE:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)
    seen = row.viewer_seen_at
    if seen is not None and seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    if seen is None or (_now() - seen).total_seconds() >= VIEWER_TOUCH_S:
        row.viewer_seen_at = _now()
        db.commit()
    path = frame_file(row.id)
    try:
        data = path.read_bytes()
    except OSError:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)


@router.post("/applications/{application_id}/open-form", response_model=ApplicationDetail)
def open_form(application_id: int, request: Request, db: DB, user: OwnerUser) -> ApplicationDetail:
    """Atlas Apply opens the application form, fills it and leaves it open for the user, who checks it, clears any
    CAPTCHA and clicks Submit themselves (assisted mode). Asking for this is the user's go-ahead for the
    application, so it is recorded as an approval."""
    app = get_application(db, application_id)
    if app.status == S.SUBMITTING:
        raise _conflict("Atlas Apply is already working in this application's form — see “Waiting for you” on this page")
    if app.status not in OPEN_FORM_FROM:
        raise _conflict(f"An application with status {app.status} can't be opened for submission")
    if recount(app) > 0:
        labels = ", ".join(str(q.get("label") or q.get("id")) for q in unresolved(app))
        raise _conflict(f"{app.unresolved_count} unresolved question(s) must be answered first: {labels}")
    if not app.apply_url and not (app.job and app.job.apply_url):
        raise _conflict("This application has no form link to open")
    previous = app.status
    app.status = S.APPROVED.value
    app.status_reason = "Opening the prefilled form for you to submit"
    if app.approved_at is None:
        app.approved_at = _now()
        app.approved_by = user.id
    payload = {"application_id": app.id, "assisted": True}
    dedupe = f"submit:{app.id}"
    task_id = expedite(dedupe, payload, now=True, title="Opening the prefilled form", priority=USER_PRIORITY, db=db)
    if task_id is None:
        running = db.scalar(select(Task.id).where(Task.dedupe_key == dedupe, Task.status == TaskStatus.RUNNING.value))
        if running is not None:
            raise _conflict("Atlas Apply is already working in this application's form — see “Waiting for you”")
        enqueue(kinds.APPLICATION_SUBMIT, payload, dedupe_key=dedupe, priority=USER_PRIORITY,
                entity_type="application", entity_id=app.id, title="Opening the prefilled form", db=db)
    audit(actor(user), "application.open_form", "application", app.id, {"from": previous, "to": app.status},
          client_ip(request), db=db)
    db.commit()
    return application_detail(db, app)
