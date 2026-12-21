"""In-app notifications."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select, update

from app.api.deps import DB, CurrentUser, OwnerUser
from app.models import Notification
from app.schemas.common import Ok
from app.schemas.ops import NotificationOut, NotificationsOut

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", response_model=NotificationsOut)
def list_notifications(
    db: DB,
    user: CurrentUser,
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationsOut:
    conds = [Notification.read_at.is_(None)] if unread_only else []
    rows = db.scalars(select(Notification).where(*conds).order_by(Notification.ts.desc(), Notification.id.desc())
                      .limit(limit)).all()
    unread = db.scalar(select(func.count(Notification.id)).where(Notification.read_at.is_(None))) or 0
    return NotificationsOut(items=[NotificationOut.model_validate(n) for n in rows], unread=unread)


@router.post("/read-all", response_model=Ok)
def read_all(db: DB, user: OwnerUser) -> Ok:
    db.execute(update(Notification).where(Notification.read_at.is_(None)).values(read_at=datetime.now(UTC)))
    db.commit()
    return Ok()


@router.post("/{notification_id}/read", response_model=Ok)
def read_one(notification_id: int, db: DB, user: OwnerUser) -> Ok:
    n = db.get(Notification, notification_id)
    if n is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found")
    if n.read_at is None:
        n.read_at = datetime.now(UTC)
        db.commit()
    return Ok()
