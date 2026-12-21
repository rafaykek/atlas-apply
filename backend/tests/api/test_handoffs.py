"""Browser hand-off endpoints: what a waiting page shows, the user's input relayed to it, and "Open prefilled form"."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.automation.handoff import frame_file
from app.models import Application, BrowserHandoff, BrowserHandoffEvent, Task
from tests.api import factories as f


def _handoff(db, app, **kw) -> BrowserHandoff:  # noqa: ANN001
    defaults = dict(application_id=app.id, kind="code", status="waiting", detail="Greenhouse sent a code",
                    code_length=8, code_sent_to="za…b@example.com", window=True, live=True,
                    deadline=f.now() + timedelta(minutes=10))
    row = BrowserHandoff(**{**defaults, **kw})
    db.add(row)
    db.commit()
    return row


def _events(db, handoff_id: int) -> list[BrowserHandoffEvent]:  # noqa: ANN001
    db.rollback()
    return db.scalars(select(BrowserHandoffEvent).where(BrowserHandoffEvent.handoff_id == handoff_id)
                      .order_by(BrowserHandoffEvent.id)).all()


def test_waiting_page_is_listed_and_shown_on_the_application(client, db):
    app = f.application(db, f.job(db), status="submitting")
    assert client.get("/api/handoffs/active").json() == []
    row = _handoff(db, app)
    active = client.get("/api/handoffs/active").json()
    assert [h["id"] for h in active] == [row.id]
    h = active[0]
    assert h["kind"] == "code" and h["status"] == "waiting" and h["code_length"] == 8
    assert h["code_sent_to"] == "za…b@example.com" and h["window"] is True
    assert 540 < h["seconds_left"] <= 600
    assert h["frame_url"] == f"/api/handoffs/{row.id}/frame"
    assert h["company_name"] and h["job_title"]
    detail = client.get(f"/api/applications/{app.id}").json()
    assert detail["handoff"]["id"] == row.id


def test_stale_hand_offs_are_not_shown_or_driven(client, db):
    app = f.application(db, f.job(db), status="submitting")
    expired = _handoff(db, app, deadline=f.now() - timedelta(minutes=5))
    dead_task = f.task(db, kind="application.submit", status="dead")
    orphan = _handoff(db, app, task_id=dead_task.id)
    done = _handoff(db, app, status="resolved")
    assert client.get("/api/handoffs/active").json() == []
    assert client.get(f"/api/applications/{app.id}").json()["handoff"] is None
    for row in (expired, orphan, done):
        r = client.post(f"/api/handoffs/{row.id}/code", json={"code": "AB12CD34"})
        assert r.status_code == 409, r.text
    assert client.get(f"/api/handoffs/{done.id}/frame").status_code == 204
    assert client.post("/api/handoffs/999999/cancel").status_code == 404


def test_code_is_cleaned_up_and_queued_for_the_page(client, db, fresh):
    app = f.application(db, f.job(db), status="submitting")
    row = _handoff(db, app, code_error="Incorrect security code")
    r = client.post(f"/api/handoffs/{row.id}/code", json={"code": " AB12-CD34 "})
    assert r.status_code == 200, r.text
    assert r.json()["code_error"] is None
    events = _events(db, row.id)
    assert [(e.kind, e.payload) for e in events] == [("code", {"code": "AB12CD34"})]  # case kept: codes may need it
    bad = client.post(f"/api/handoffs/{row.id}/code", json={"code": "not a code!"})
    assert bad.status_code == 422
    assert len(_events(db, row.id)) == 1


def test_live_view_input_is_validated_and_relayed(client, db, fresh):
    app = f.application(db, f.job(db), status="submitting")
    row = _handoff(db, app, kind="captcha", code_length=None)
    ok = [
        {"kind": "click", "x": 210.5, "y": 140},
        {"kind": "type", "text": "hello"},
        {"kind": "key", "key": "Enter"},
        {"kind": "scroll", "dy": 400},
    ]
    for body in ok:
        assert client.post(f"/api/handoffs/{row.id}/input", json=body).status_code == 204
    bad = [
        {"kind": "click", "x": 10},
        {"kind": "key", "key": "Meta"},
        {"kind": "type", "text": ""},
        {"kind": "drag", "x": 1, "y": 1},
        {"kind": "click", "x": -5, "y": 10},
    ]
    for body in bad:
        assert client.post(f"/api/handoffs/{row.id}/input", json=body).status_code == 422, body
    events = _events(db, row.id)
    assert [e.kind for e in events] == ["click", "type", "key", "scroll"]
    assert events[0].payload == {"x": 210.5, "y": 140}
    assert events[3].payload == {"dy": 400, "x": 640, "y": 400}
    assert fresh(BrowserHandoff, row.id).viewer_seen_at is not None


def test_frames_are_served_only_while_the_page_waits(client, db, fresh):
    app = f.application(db, f.job(db), status="submitting")
    row = _handoff(db, app)
    r = client.get(f"/api/handoffs/{row.id}/frame")
    assert r.status_code == 204  # no frame yet; asking marks the live view as open
    assert fresh(BrowserHandoff, row.id).viewer_seen_at is not None
    path = frame_file(row.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    r = client.get(f"/api/handoffs/{row.id}/frame")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store" and r.content.startswith(b"\xff\xd8")


def test_show_and_cancel_are_sent_to_the_worker(client, db):
    app = f.application(db, f.job(db), status="submitting")
    row = _handoff(db, app)
    assert client.post(f"/api/handoffs/{row.id}/show").status_code == 200
    assert client.post(f"/api/handoffs/{row.id}/cancel").status_code == 200
    assert [e.kind for e in _events(db, row.id)] == ["show", "cancel"]


def test_read_only_accounts_cannot_drive_the_page(viewer_client, db):
    app = f.application(db, f.job(db), status="submitting")
    row = _handoff(db, app)
    assert viewer_client.get("/api/handoffs/active").status_code == 200
    assert viewer_client.post(f"/api/handoffs/{row.id}/code", json={"code": "AB12CD34"}).status_code == 403
    assert viewer_client.post(f"/api/handoffs/{row.id}/input", json={"kind": "key", "key": "Enter"}).status_code == 403
    assert viewer_client.get(f"/api/handoffs/{row.id}/frame").status_code == 403
    assert viewer_client.post(f"/api/applications/{app.id}/open-form").status_code == 403
    assert _events(db, row.id) == []


def test_open_prefilled_form_queues_an_assisted_submission(client, db, fresh):
    app = f.application(db, f.job(db), status="needs_review")
    r = client.post(f"/api/applications/{app.id}/open-form")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    row = fresh(Application, app.id)
    assert row.approved_at is not None
    tasks = db.scalars(select(Task).where(Task.dedupe_key == f"submit:{app.id}")).all()
    assert len(tasks) == 1 and tasks[0].payload == {"application_id": app.id, "assisted": True}
    assert tasks[0].kind == "application.submit" and tasks[0].status == "queued"


def test_open_prefilled_form_folds_into_a_queued_submission(client, db):
    app = f.application(db, f.job(db), status="needs_human")
    queued = f.task(db, kind="application.submit", status="queued", dedupe_key=f"submit:{app.id}",
                    payload={"application_id": app.id}, run_at=f.now() + timedelta(hours=3))
    assert client.post(f"/api/applications/{app.id}/open-form").status_code == 200
    db.rollback()
    tasks = db.scalars(select(Task).where(Task.dedupe_key == f"submit:{app.id}")).all()
    assert [t.id for t in tasks] == [queued.id]
    assert tasks[0].payload["assisted"] is True
    run_at = tasks[0].run_at if tasks[0].run_at.tzinfo else tasks[0].run_at.replace(tzinfo=f.now().tzinfo)
    assert run_at <= f.now()


def test_open_prefilled_form_refuses_what_it_cannot_open(client, db):
    job = f.job(db)
    asks = f.application(db, job, questions=[f.question("q9", "Salary expectation", needs_user_input=True)])
    r = client.post(f"/api/applications/{asks.id}/open-form")
    assert r.status_code == 409 and "Salary expectation" in r.json()["detail"]
    done = f.application(db, f.job(db), status="submitted")
    assert client.post(f"/api/applications/{done.id}/open-form").status_code == 409
    busy = f.application(db, f.job(db), status="submitting")
    r = client.post(f"/api/applications/{busy.id}/open-form")
    assert r.status_code == 409 and "already working" in r.json()["detail"]
    assert db.scalars(select(Task).where(Task.kind == "application.submit")).all() == []


def test_dashboard_may_show_live_view_frames(client):
    # the live view turns each frame into a blob: URL; the dashboard's CSP must let <img> load it
    csp = client.get("/applications/1").headers["content-security-policy"]
    img_src = next(d for d in csp.split(";") if d.strip().startswith("img-src"))
    assert "blob:" in img_src.split() and "'self'" in img_src
