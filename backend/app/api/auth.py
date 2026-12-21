"""Authentication endpoints (cookie sessions)."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, client_ip
from app.config import get_settings
from app.core.activity import audit
from app.core.security import (
    LOCKOUT_MINUTES,
    MAX_FAILED_LOGINS,
    SESSION_COOKIE,
    create_session,
    hash_password,
    revoke_session,
    verify_password,
)
from app.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=500)


class SetupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=500)
    name: str | None = Field(default=None, max_length=200)
    setup_token: str | None = None


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10, max_length=500)


class UserOut(BaseModel):
    id: int
    email: str
    name: str | None
    role: str


def _set_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )


_LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "[::1]"}
_FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")


def _direct_local_request(request: Request) -> bool:
    """True only for a browser on this computer talking straight to the app: a loopback peer, a loopback
    Host and no reverse-proxy headers. A proxy or a container network makes a remote visitor look local."""
    peer = request.client.host if request.client else ""
    host = (request.headers.get("host") or "").lower()
    host_name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return (peer in _LOOPBACK_HOSTS and host_name in _LOOPBACK_NAMES
            and not any(h in request.headers for h in _FORWARDING_HEADERS))


def _setup_token_required(request: Request) -> bool:
    return bool(get_settings().setup_token) or not _direct_local_request(request)


@router.get("/setup-status")
def setup_status(request: Request, db: DB) -> dict:
    count = db.scalar(select(func.count(User.id))) or 0
    return {"needs_setup": count == 0, "setup_token_required": _setup_token_required(request)}


@router.post("/setup", response_model=UserOut)
def setup(body: SetupIn, request: Request, response: Response, db: DB) -> UserOut:
    if db.scalar(select(func.count(User.id))):
        raise HTTPException(status.HTTP_409_CONFLICT, "Already set up")
    expected = get_settings().setup_token
    if expected is None or not expected.get_secret_value():
        # No token configured: only someone at this computer may claim the owner account. Otherwise the first
        # visitor of an exposed instance would own it.
        if not _direct_local_request(request):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Set SETUP_TOKEN in .env and restart to create the first account from another machine, "
                "or open the dashboard on this computer at http://localhost:8000.",
            )
    elif not hmac.compare_digest(expected.get_secret_value(), body.setup_token or ""):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid setup token")
    user = User(email=body.email.lower(), name=body.name, password_hash=hash_password(body.password), role="owner")
    db.add(user)
    db.flush()
    token = create_session(db, user, client_ip(request), request.headers.get("user-agent"))
    audit(f"user:{user.id}", "user.setup_owner", "user", user.id, {"email": user.email}, client_ip(request), db=db)
    db.commit()
    _set_cookie(response, token)
    return UserOut(id=user.id, email=user.email, name=user.name, role=user.role)


@router.post("/login", response_model=UserOut)
def login(body: LoginIn, request: Request, response: Response, db: DB) -> UserOut:
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    now = datetime.now(UTC)
    if user and user.locked_until and user.locked_until > now:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many failed attempts. Try again later.")
    if user is None or not user.is_active or not verify_password(user.password_hash, body.password):
        if user is not None:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED_LOGINS:
                user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
                user.failed_logins = 0
            audit("anonymous", "auth.login_failed", "user", user.id, {}, client_ip(request), db=db)
            db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    token = create_session(db, user, client_ip(request), request.headers.get("user-agent"))
    audit(f"user:{user.id}", "auth.login", "user", user.id, {}, client_ip(request), db=db)
    db.commit()
    _set_cookie(response, token)
    return UserOut(id=user.id, email=user.email, name=user.name, role=user.role)


@router.post("/logout")
def logout(request: Request, response: Response, db: DB) -> dict:
    revoke_session(db, request.cookies.get(SESSION_COOKIE))
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    return UserOut(id=user.id, email=user.email, name=user.name, role=user.role)


@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, user: CurrentUser, db: DB) -> dict:
    db_user = db.get(User, user.id)
    assert db_user is not None
    if not verify_password(db_user.password_hash, body.current_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    db_user.password_hash = hash_password(body.new_password)
    audit(f"user:{user.id}", "auth.password_changed", "user", user.id, {}, client_ip(request), db=db)
    db.commit()
    return {"ok": True}
