"""Human hand-off for portal checks, end to end against the LOCAL mock ATS.

A helper thread plays the user: it waits for the hand-off the submission opens, then pastes a code, clicks in the
live view or cancels, exactly as the Atlas Apply dashboard would (rows in ``browser_handoff_events``).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.automation.handoff import frame_file
from app.db import session_scope
from app.models import Application, BrowserHandoff, BrowserHandoffEvent
from tests.automation.test_submit import GH_CUSTOM, _prepare
from tests.conftest import make_ctx
from tests.mock_ats.server import MOCK_EMAIL_CODE

pytestmark = pytest.mark.browser


def _submit(app_id: int, **payload) -> dict:
    from app.agents.submission import submit

    body = {"application_id": app_id, **payload}
    return submit(make_ctx("application.submit", "application", body), body)


def _handoff(app_id: int, pred: Callable[[BrowserHandoff], bool] = lambda h: True, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with session_scope() as s:
            row = s.scalars(select(BrowserHandoff).where(BrowserHandoff.application_id == app_id)
                            .order_by(BrowserHandoff.id.desc())).first()
            if row is not None and pred(row):
                return {c.name: getattr(row, c.name) for c in BrowserHandoff.__table__.columns}
        time.sleep(0.1)
    raise AssertionError(f"no matching hand-off for application {app_id}")


def _send(handoff_id: int, kind: str, **payload) -> None:
    with session_scope() as s:
        s.add(BrowserHandoffEvent(handoff_id=handoff_id, kind=kind, payload=payload))


def _as_user(fn: Callable[[], None]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, errors


def _app(db, app_id: int) -> Application:
    db.expire_all()
    return db.get(Application, app_id)


def test_emailed_code_pasted_in_atlas_finishes_the_submission(db, ats, live_submit, monkeypatch):
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "HUMAN_WAIT_S", 90.0)
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=emailcode", "greenhouse", GH_CUSTOM)

    def user() -> None:
        h = _handoff(app_id, lambda h: h.status == "waiting")
        assert h["kind"] == "code" and h["code_length"] == 8 and h["code_sent_to"] == "za…b@example.com", h
        assert h["submit_clicked"] and h["live"] and not h["window"]  # tests have no display: live view only
        _send(h["id"], "code", code="ZZ99ZZ99")  # a typo first
        bad = _handoff(app_id, lambda h: bool(h.code_error))
        assert "Incorrect security code" in bad["code_error"] and bad["code_attempts"] == 1
        _send(h["id"], "code", code=f" {MOCK_EMAIL_CODE[:4]}-{MOCK_EMAIL_CODE[4:]} ")  # pasted as " AB12-CD34 "

    t, errors = _as_user(user)
    out = _submit(app_id)
    t.join(10)
    assert not errors, errors
    assert out["status"] == "submitted", out
    sub = ats.submissions[-1]
    assert sub["accepted"] and sub["fields"]["security_code"] == MOCK_EMAIL_CODE
    assert ats.requests.count("POST verify wrong") == 1 and ats.requests.count("POST verify ok") == 1
    h = _handoff(app_id)
    assert h["status"] == "resolved" and h["code_attempts"] == 2 and h["outcome"] == "submission confirmed"
    with session_scope() as s:  # the one-time codes are not kept
        payloads = [e.payload for e in s.scalars(select(BrowserHandoffEvent).where(BrowserHandoffEvent.handoff_id
                                                                                    == h["id"]))]
    assert payloads and all("code" not in p for p in payloads)
    app = _app(db, app_id)
    assert app.status == "submitted" and app.submission_evidence["type"] == "confirmation_page"


def test_code_not_entered_in_time_is_reported_honestly(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=emailcode", "greenhouse", GH_CUSTOM)
    out = _submit(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "verification", out
    assert not any(r.startswith("POST greenhouse") for r in ats.requests)  # the form never went out
    app = _app(db, app_id)
    assert "was not submitted" in app.status_reason and "Open prefilled form" in app.status_reason
    assert _handoff(app_id)["status"] == "expired"


def test_live_view_streams_the_page_and_relays_the_users_click(db, ats, live_submit, monkeypatch):
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "HUMAN_WAIT_S", 90.0)
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=humancheck", "greenhouse", GH_CUSTOM)

    def user() -> None:
        h = _handoff(app_id, lambda h: h.status == "waiting")
        assert h["kind"] == "captcha" and "human" in h["detail"].lower(), h
        with session_scope() as s:  # what the API does while the live view is open
            s.get(BrowserHandoff, h["id"]).viewer_seen_at = datetime.now(UTC)
        path = frame_file(h["id"])
        deadline = time.monotonic() + 20
        while not (path.exists() and path.read_bytes()[:2] == b"\xff\xd8") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert path.exists(), "no live frame was written"
        _send(h["id"], "click", x=200, y=140)  # the "I am human" button, as seen in the frame

    t, errors = _as_user(user)
    out = _submit(app_id)
    t.join(10)
    assert not errors, errors
    assert out["status"] == "submitted", out
    h = _handoff(app_id)
    assert h["status"] == "resolved" and not frame_file(h["id"]).exists()  # frames are deleted afterwards


def test_cancelling_the_handoff_closes_the_page_and_says_so(db, ats, live_submit, monkeypatch):
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "HUMAN_WAIT_S", 90.0)
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=humancheck", "greenhouse", GH_CUSTOM)

    def user() -> None:
        h = _handoff(app_id, lambda h: h.status == "waiting")
        _send(h["id"], "cancel")

    t, errors = _as_user(user)
    out = _submit(app_id)
    t.join(10)
    assert not errors, errors
    assert out["status"] == "needs_human" and out["reason"] == "handoff_cancelled", out
    assert ats.submissions == [] and _handoff(app_id)["status"] == "cancelled"
    assert "cancelled the hand-off" in _app(db, app_id).status_reason


def test_open_prefilled_form_fills_and_waits_for_the_users_own_click(db, ats, live_submit):
    # "autoclick": the page clicks Submit itself once the form is complete — standing in for the user's click
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=autoclick", "greenhouse", GH_CUSTOM)
    out = _submit(app_id, assisted=True)
    assert out["status"] == "submitted" and out["mode"] == "assisted", out
    h = _handoff(app_id)
    assert h["kind"] == "assisted" and h["status"] == "resolved" and not h["submit_clicked"]
