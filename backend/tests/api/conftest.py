"""API test fixtures: a read-only (viewer) client and a helper to re-read rows after API calls."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session


@pytest.fixture
def viewer_client(client, db):  # noqa: ANN001 - `client` creates the owner first
    from fastapi.testclient import TestClient

    from app.core.security import SESSION_COOKIE, create_session, hash_password
    from app.main import create_app
    from app.models import User

    user = User(email="viewer@example.com", password_hash=hash_password("viewer-password-123"), role="viewer")
    db.add(user)
    db.flush()
    token = create_session(db, user, None, None)
    db.commit()
    with TestClient(create_app()) as c:
        c.headers.update({"X-Atlas-CSRF": "1"})
        c.cookies.set(SESSION_COOKIE, token)
        yield c


@pytest.fixture
def fresh(db: Session):
    """``fresh(Model, id)`` → the row as currently committed (drops the test session's cached state)."""

    def _get(model, ident):  # noqa: ANN001, ANN202
        db.rollback()
        db.expire_all()
        return db.get(model, ident)

    return _get
