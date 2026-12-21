"""The "Fill with Atlas Apply" extension API: tokens, matching the open form, fill data, files, and recording a submission."""

from __future__ import annotations

import base64

from sqlalchemy import select

from app.models import ApiToken, Application, HumanRequest, Task
from tests.api import factories as f

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _token(client) -> str:  # noqa: ANN001
    r = client.post("/api/extension/tokens", json={"name": "Chrome on my Mac"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["token"].startswith("atl_") and body["prefix"] == body["token"][:10]
    return body["token"]


def _ext(client, token: str) -> dict[str, str]:  # noqa: ANN001
    return {"Authorization": f"Bearer {token}", "X-Atlas-CSRF": "1"}


def test_tokens_are_shown_once_stored_hashed_and_revocable(client, db):
    token = _token(client)
    listed = client.get("/api/extension/tokens").json()
    assert len(listed) == 1 and "token" not in listed[0] and listed[0]["name"] == "Chrome on my Mac"
    db.rollback()
    row = db.scalars(select(ApiToken)).one()
    assert token not in row.token_hash and len(row.token_hash) == 64
    client.cookies.clear()  # the extension has no session cookie
    assert client.get("/api/ext/ping", headers=_ext(client, token)).json()["ok"] is True
    assert client.get("/api/ext/ping").status_code == 401
    assert client.get("/api/ext/ping", headers={"Authorization": "Bearer atl_nope"}).status_code == 401


def test_revoked_token_stops_working(client, db):
    token = _token(client)
    token_id = client.get("/api/extension/tokens").json()[0]["id"]
    assert client.delete(f"/api/extension/tokens/{token_id}").json()["revoked_at"]
    assert client.get("/api/ext/ping", headers=_ext(client, token)).status_code == 401


def test_viewer_cannot_create_tokens(viewer_client):
    assert viewer_client.post("/api/extension/tokens", json={}).status_code == 403


def test_token_of_a_viewer_account_is_refused(client, db):
    from app.core.security import hash_password
    from app.models import User

    viewer = User(email="viewer2@example.com", password_hash=hash_password("viewer-password-123"), role="viewer")
    db.add(viewer)
    db.flush()
    token = "atl_" + "v" * 40
    import hashlib

    db.add(ApiToken(user_id=viewer.id, name="x", token_hash=hashlib.sha256(token.encode()).hexdigest(), prefix=token[:10]))
    db.commit()
    assert client.get("/api/ext/ping", headers=_ext(client, token)).status_code == 403


def test_open_form_is_matched_to_its_prepared_application(client, db):
    token = _token(client)
    gh = f.job(db, apply_url="https://job-boards.greenhouse.io/trivago/jobs/7412345002",
               source_url="https://job-boards.greenhouse.io/trivago/jobs/7412345002")
    lever = f.job(db, apply_url="https://jobs.lever.co/acme/1b2c3d4e-1111-2222-3333-444455556666/apply")
    a_gh = f.application(db, gh, status="approved")
    a_lever = f.application(db, lever, status="needs_review")
    f.application(db, f.job(db), status="submitted")
    h = _ext(client, token)
    # the company's own careers page embedding the Greenhouse form: matched by the job id
    r = client.get("/api/ext/match", params={"url": "https://careers.trivago.com/jobs/?gh_jid=7412345002"}, headers=h)
    assert [(x["id"], x["match"]) for x in r.json()] == [(a_gh.id, "job_id")]
    r = client.get("/api/ext/match", params={
        "url": "https://jobs.lever.co/acme/1b2c3d4e-1111-2222-3333-444455556666/apply?lever-source=x"}, headers=h)
    assert [(x["id"], x["match"]) for x in r.json()] == [(a_lever.id, "url")]
    r = client.get("/api/ext/match", params={"url": "https://example.org/unrelated"}, headers=h)
    assert {x["match"] for x in r.json()} == {"recent"}
    assert {x["id"] for x in r.json()} == {a_gh.id, a_lever.id}  # submitted ones are not offered


def test_fill_data_has_answers_fields_and_files(client, db):
    token = _token(client)
    cv_rel = "documents/tailored-cv.pdf"
    from app.config import get_settings

    pdf = get_settings().data_dir / cv_rel
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    cv = f.document(db, files={"pdf": cv_rel})
    questions = [
        f.question("first_name", "First Name", answer="Zainab", standard_key="first_name",
                   field_ref={"name": "first_name"}),
        f.question("q7", "Salary expectation", needs_user_input=True),
        f.question("resume", "Resume/CV", type="file", kind="document"),
    ]
    app = f.application(db, f.job(db), cv_document_id=cv.id, questions=questions)
    body = client.get(f"/api/ext/applications/{app.id}/fill", headers=_ext(client, token)).json()
    assert body["application"]["id"] == app.id
    assert [q["id"] for q in body["fields"]] == ["first_name", "q7", "resume"]
    assert body["fields"][0]["answer"] == "Zainab" and body["fields"][0]["field_ref"] == {"name": "first_name"}
    assert body["unresolved"] == ["Salary expectation"]
    assert body["files"]["resume"] == {"name": "tailored-cv.pdf",
                                       "url": f"/api/ext/applications/{app.id}/files/resume"}
    r = client.get(body["files"]["resume"]["url"], headers=_ext(client, token))
    assert r.status_code == 200 and r.content == b"%PDF-1.4 test"
    assert client.get(f"/api/ext/applications/{app.id}/files/../../etc", headers=_ext(client, token)).status_code == 404
    done = f.application(db, f.job(db), status="submitted")
    assert client.get(f"/api/ext/applications/{done.id}/fill", headers=_ext(client, token)).status_code == 409


def test_submission_in_the_browser_is_recorded_with_evidence(client, db, fresh):
    token = _token(client)
    app = f.application(db, f.job(db), status="needs_human")
    hr = f.human_request(db, dedupe_key=f"submit:{app.id}:verification", entity_type="application", entity_id=app.id)
    queued = f.task(db, kind="application.submit", dedupe_key=f"submit:{app.id}", status="queued")
    shot = "data:image/png;base64," + base64.b64encode(PNG).decode()
    r = client.post(f"/api/ext/applications/{app.id}/submitted", headers=_ext(client, token),
                    json={"url": "https://boards.example/thanks", "text": "Thank you for applying!", "screenshot": shot})
    assert r.status_code == 200, r.text
    assert r.json()["screenshot_saved"] is True
    row = fresh(Application, app.id)
    assert row.status == "submitted" and row.submitted_at is not None and row.next_follow_up_at is not None
    ev = row.submission_evidence
    assert ev["type"] == "browser_extension" and ev["text"] == "Thank you for applying!"
    assert ev["screenshot_path"].endswith("-extension-confirmation.png")
    assert db.get(Task, queued.id).status == "cancelled"
    assert db.get(HumanRequest, hr.id).status == "answered"
    detail = client.get(f"/api/applications/{app.id}").json()
    assert detail["submission_evidence"]["screenshot_url"] == f"/api/applications/{app.id}/evidence/screenshot"
    assert any(s["label"] == "extension-confirmation" for s in detail["screenshots"])
    again = client.post(f"/api/ext/applications/{app.id}/submitted", headers=_ext(client, token),
                        json={"url": "https://boards.example/thanks"})
    assert again.status_code == 409


def test_submitted_rejects_a_screenshot_that_is_not_a_png(client, db):
    token = _token(client)
    app = f.application(db, f.job(db), status="approved")
    bad = "data:image/png;base64," + base64.b64encode(b"<script>").decode()
    r = client.post(f"/api/ext/applications/{app.id}/submitted", headers=_ext(client, token),
                    json={"url": "https://x.example", "screenshot": bad})
    assert r.status_code == 422
    csrf = client.headers.pop("X-Atlas-CSRF", None)  # the test client sends it by default
    try:
        r = client.post(f"/api/ext/applications/{app.id}/submitted", headers={"Authorization": f"Bearer {token}"},
                        json={"url": "https://x.example"})
    finally:
        if csrf:
            client.headers["X-Atlas-CSRF"] = csrf
    assert r.status_code == 403  # CSRF header required like every other API write
