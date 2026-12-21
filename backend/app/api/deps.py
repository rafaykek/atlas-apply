"""FastAPI dependencies: database session, authentication, authorisation, pagination."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.security import SESSION_COOKIE, resolve_session
from app.db import get_db
from app.models import User

DB = Annotated[Session, Depends(get_db)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def current_user(request: Request, db: DB) -> User:
    user = resolve_session(db, request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    request.state.user = user
    return user


def require_owner(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Read-only account")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
OwnerUser = Annotated[User, Depends(require_owner)]


class Page:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    ):
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


Paging = Annotated[Page, Depends(Page)]


def actor(user: User) -> str:
    return f"user:{user.id}"
