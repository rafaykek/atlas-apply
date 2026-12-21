"""Idempotent first-boot initialisation shared by the API and the worker."""

from __future__ import annotations

import logging

from sqlalchemy import func, select

from app.config import get_settings
from app.core.activity import audit
from app.core.security import hash_password
from app.db import session_scope
from app.models import User
from app.profile.service import ensure_seeded

log = logging.getLogger("atlas.bootstrap")


def bootstrap() -> None:
    settings = get_settings()
    with session_scope() as s:
        if ensure_seeded(s):
            log.info("seeded candidate knowledge base from master CV v1")
        if settings.admin_email and settings.admin_password:
            if not s.scalar(select(func.count(User.id))):
                user = User(
                    email=settings.admin_email.lower().strip(),
                    name="Owner",
                    password_hash=hash_password(settings.admin_password.get_secret_value()),
                    role="owner",
                )
                s.add(user)
                s.flush()
                audit("system", "user.bootstrap_owner", "user", user.id, {"email": user.email}, db=s)
                log.info("created owner account %s from ADMIN_EMAIL", user.email)
    try:  # company registry seed (provided by the discovery module)
        from app.sources.registry import seed_companies

        with session_scope() as s:
            added = seed_companies(s)
            if added:
                log.info("seeded %d companies into the registry", added)
    except ImportError:
        log.info("company registry seed not available yet")
    except Exception:  # pragma: no cover
        log.exception("company registry seeding failed")
