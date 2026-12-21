"""Applications state machine, Approval Center (incl. bulk) and human-request answers."""

from __future__ import annotations

from sqlalchemy import select

from app.models import Application, AuditLog, HumanRequest, Task
from app.profile.service import get_profile
from tests.api import factories as f

APP_SUMMARY_KEYS = {
    "id", "job_id", "company_id", "company_name", "job_title", "location", "category", "priority_score", "match_score",
    "salary_min", "salary_max", "salary_currency", "salary_period", "salary_usd_annual_min", "salary_usd_annual_max",
    "status", "status_reason", "method", "apply_url", "unresolved_count", "qa_status", "prepared_at", "approved_at",
    "submitted_at", "last_contact_at", "next_follow_up_at", "follow_up_count", "created_at", "updated_at",
}
APP_DETAIL_KEYS = APP_SUMMARY_KEYS | {
    "questions", "readiness", "qa_report", "submission_evidence", "screenshots", "submission_attempts", "last_error", "notes",
    "outcome_notes", "cv_document", "cover_letter_document", "other_documents", "job", "contacts", "outreach",
    "correspondence", "timeline", "tasks", "handoff",
}
PREPARED_ANSWER_KEYS = {
    "id", "label", "type", "required", "options", "description", "kind", "standard_key", "answer", "answer_source",
    "provenance", "confidence", "needs_user_input", "sensitive", "note",
}


def _submit_tasks(db) -> list[Task]:  # noqa: ANN001
    db.rollback()
    return db.scalars(select(Task).where(Task.kind == "application.submit")).all()


def test_application_detail_list_board(client, db):
    job = f.job(db)
    cv = f.document(db, files={"pdf": "documents/cv.pdf"})
    app = f.application(db, job, cv_document_id=cv.id, submission_evidence={"type": "confirmation_page",
                                                                            "screenshot_path": "artifacts/x.png"})
    f.document(db, kind="questionnaire", title="Answers", application_id=app.id)
    f.correspondence(db, application_id=app.id)
    f.event(db, entity_type="application", entity_id=app.id, agent="application", message="Prepared answers")
    detail = client.get(f"/api/applications/{app.id}").json()
    assert set(detail) == APP_DETAIL_KEYS
    assert set(detail["questions"][0]) == PREPARED_ANSWER_KEYS
    assert detail["cv_document"]["files"] == {"pdf": f"/api/documents/{cv.id}/file?format=pdf",
                                              "md": f"/api/documents/{cv.id}/file?format=md"}
    assert [d["title"] for d in detail["other_documents"]] == ["Answers"]
    assert detail["submission_evidence"]["screenshot_url"] == f"/api/applications/{app.id}/evidence/screenshot"
    assert detail["job"]["application"]["id"] == app.id
    kinds = {t["kind"] for t in detail["timeline"]}
    assert {"milestone", "agent", "correspondence"} <= kinds
    assert detail["timeline"] == sorted(detail["timeline"], key=lambda t: t["ts"])

    listed = client.get("/api/applications", params={"status": "needs_review", "sort": "priority"}).json()
    assert listed["total"] == 1 and set(listed["items"][0]) == APP_SUMMARY_KEYS
    assert client.get("/api/applications", params={"status": "submitted"}).json()["total"] == 0
    board = client.get("/api/applications/board").json()
    col = next(c for c in board["columns"] if c["status"] == "needs_review")
    assert col["label"] == "Needs review" and [i["id"] for i in col["items"]] == [app.id]
    assert client.get("/api/applications/999999").status_code == 404



def test_submission_screenshots_listed_and_served(client, db):
    from app.config import get_settings

    app = f.application(db, f.job(db), status="needs_human")
    assert client.get(f"/api/applications/{app.id}").json()["screenshots"] == []
    folder = get_settings().artifacts_dir / str(app.id)
    folder.mkdir(parents=True, exist_ok=True)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    (folder / "20261207T101009922Z-uncertain.png").write_bytes(png)
    (folder / "20261207T100909589Z-filled.png").write_bytes(png)
    (folder / "20261207T100909589Z-filled.html").write_text("<script>alert(1)</script>")  # never served
    shots = client.get(f"/api/applications/{app.id}").json()["screenshots"]
    assert [(s["label"], s["captured_at"][:19]) for s in shots] == [("filled", "2026-12-07T10:09:09"),
                                                                     ("uncertain", "2026-12-07T10:10:09")]
    r = client.get(shots[0]["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png
    base = f"/api/applications/{app.id}/evidence/files/"
    assert client.get(base + "20261207T100909589Z-filled.html").status_code == 404
    assert client.get(base + "..%2F..%2F.env").status_code == 404
    assert client.get(f"/api/applications/999999/evidence/files/{shots[0]['name']}").status_code == 404


def test_approval_requires_resolved_questions(client, db, fresh):
    job = f.job(db)
    app = f.application(db, job, questions=[
        f.question("q1", "Full name", answer="Zainab Hashmi"),
        f.question("q2", "Salary expectation (EUR)", needs_user_input=True, sensitive=True),
    ])
    r = client.post(f"/api/applications/{app.id}/approve")
    assert r.status_code == 409 and "Salary expectation (EUR)" in r.json()["detail"]
    assert not _submit_tasks(db)

    patched = client.patch(f"/api/applications/{app.id}", json={"answers": [{"id": "q2", "answer": "65000"}]}).json()
    q2 = next(q for q in patched["questions"] if q["id"] == "q2")
    assert (q2["answer"], q2["answer_source"], q2["needs_user_input"]) == ("65000", "user", False)
    assert patched["unresolved_count"] == 0
    assert client.patch(f"/api/applications/{app.id}", json={"answers": [{"id": "zz", "answer": "x"}]}).status_code == 422

    ok = client.post(f"/api/applications/{app.id}/approve")
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    row = fresh(Application, app.id)
    assert row.approved_at is not None and row.approved_by is not None
    assert [t.payload for t in _submit_tasks(db)] == [{"application_id": app.id}]
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "application.approved"))
    assert audit.actor.startswith("user:") and audit.entity_id == app.id
    assert "65000" not in str(db.scalar(select(AuditLog.details).where(AuditLog.action == "application.answers_updated")))
    assert client.post(f"/api/applications/{app.id}/approve").status_code == 409  # not from approved

    # editing answers after approval requires re-approval and cancels the queued submission
    again = client.patch(f"/api/applications/{app.id}", json={"answers": [{"id": "q2", "answer": "70000"}]}).json()
    assert again["status"] == "needs_review"
    assert [t.status for t in _submit_tasks(db)] == ["cancelled"]


def test_bulk_approve_and_apply(client, db):
    ready = [f.application(db, f.job(db)) for _ in range(2)]
    blocked = f.application(db, f.job(db), questions=[f.question("w", "Work authorization", needs_user_input=True)])
    drafting = f.application(db, f.job(db), status="drafting")
    ids = [ready[0].id, ready[1].id, blocked.id, drafting.id, 999999]
    results = client.post("/api/approvals/bulk", json={"application_ids": ids, "action": "approve"}).json()["results"]
    by_id = {r["id"]: r for r in results}
    assert by_id[ready[0].id] == {"type": "application", "id": ready[0].id, "ok": True, "status": "approved"}
    assert by_id[blocked.id]["ok"] is False and "Work authorization" in by_id[blocked.id]["error"]
    assert by_id[drafting.id]["ok"] is False and by_id[999999]["ok"] is False
    assert sorted(t.payload["application_id"] for t in _submit_tasks(db)) == sorted(a.id for a in ready)

    paused = client.post("/api/approvals/bulk", json={"application_ids": [blocked.id], "action": "pause"}).json()
    assert paused["results"][0]["status"] == "paused"
    resumed = client.post(f"/api/applications/{blocked.id}/resume").json()
    assert resumed["status"] == "needs_review"


def test_application_lifecycle_actions(client, db, fresh):
    app = f.application(db, f.job(db))
    assert client.post(f"/api/applications/{app.id}/pause").json()["status"] == "paused"
    assert client.post(f"/api/applications/{app.id}/pause").status_code == 409
    assert client.post(f"/api/applications/{app.id}/resume").json()["status"] == "needs_review"
    t = client.post(f"/api/applications/{app.id}/regenerate", json={"what": "cv", "instructions": "shorter"}).json()
    assert fresh(Task, t["task_id"]).payload == {"application_id": app.id, "instructions": "shorter"}
    assert client.post(f"/api/applications/{app.id}/regenerate", json={"what": "nope"}).status_code == 422
    r = client.post(f"/api/applications/{app.id}/reject", json={"reason": "salary too low"}).json()
    assert r["status"] == "discarded" and r["status_reason"] == "salary too low"

    other = f.application(db, f.job(db), status="needs_human")
    sub = client.post(f"/api/applications/{other.id}/mark-submitted",
                      json={"note": "Applied on the portal", "confirmation_url": "https://x.example/ok"}).json()
    assert sub["status"] == "submitted" and sub["submission_evidence"]["type"] == "user_attested"
    assert sub["submitted_at"] and sub["next_follow_up_at"]
    assert client.patch(f"/api/applications/{other.id}", json={"status": "interview"}).json()["status"] == "interview"
    assert client.patch(f"/api/applications/{other.id}", json={"status": "approved"}).status_code == 422

    failed = f.application(db, f.job(db), status="failed", last_error="timeout")
    assert client.patch(f"/api/applications/{failed.id}", json={"status": "offer"}).status_code == 409
    retried = client.post(f"/api/applications/{failed.id}/retry-submit").json()
    assert retried["status"] == "approved"
    assert failed.id in [t.payload["application_id"] for t in _submit_tasks(db)]
    assert client.post(f"/api/applications/{app.id}/retry-submit").status_code == 409


def test_approvals_listing(client, db):
    co = f.company(db)
    job = f.job(db, company_id=co.id)
    app = f.application(db, job, questions=[f.question("s", "Salary", needs_user_input=True), f.question("n", "Name")])
    human = f.application(db, f.job(db), status="needs_human")
    contact = f.contact(db, company_id=co.id)
    f.outreach(db, contact_id=contact.id, company_id=co.id, job_id=job.id)
    body = client.get("/api/approvals").json()
    assert set(body) == {"applications", "outreach", "human_requests", "counts"}
    assert [a["id"] for a in body["applications"]] == [app.id, human.id]  # needs_review first
    first = body["applications"][0]
    assert APP_SUMMARY_KEYS <= set(first)
    assert {"job", "cv_document", "cover_letter_document", "unresolved_questions", "questions_count", "contacts",
            "outreach", "readiness"} <= set(first)
    assert first["job"]["match_summary"] == "Strong fit" and first["questions_count"] == 2
    assert [q["label"] for q in first["unresolved_questions"]] == ["Salary"]
    assert first["contacts"][0]["id"] == contact.id and len(first["outreach"]) == 1
    assert body["outreach"][0]["contact_status"] == "public_profile"
    assert body["counts"]["applications"] == 1 and body["counts"]["needs_human"] == 1 and body["counts"]["outreach"] == 1
    # the seeded knowledge base raises profile confirmations
    assert body["counts"]["human_requests"] >= 5
    assert set(body["human_requests"][0]) == {"id", "kind", "status", "title", "prompt", "options", "entity_type",
                                              "entity_id", "answer", "created_at"}


def test_bank_answer_propagates_to_all_pending_applications(client, db, fresh):
    key = "salary_expectation:DE:EUR"
    apps = [
        f.application(db, f.job(db), questions=[f.question("sal", "Salary (EUR)", answer_key=key, needs_user_input=True,
                                                           sensitive=True)])
        for _ in range(2)
    ]
    approved = f.application(db, f.job(db), status="approved",
                             questions=[f.question("sal", "Salary", answer_key=key, answer="50000", answer_source="user")])
    hr = f.human_request(db, answer_target=f"bank:{key}", dedupe_key=f"answer:{key}", entity_type="application",
                         entity_id=apps[0].id)
    dup = f.human_request(db, answer_target=f"bank:{key}", dedupe_key=f"answer:{key}")
    r = client.post(f"/api/human-requests/{hr.id}/answer", json={"answer": "70000 EUR"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "answered" and r.json()["answer"] == "70000 EUR"
    for a in apps:
        row = fresh(Application, a.id)
        q = row.questions[0]
        assert (q["answer"], q["answer_source"], q["needs_user_input"]) == ("70000 EUR", "answer_bank", False)
        assert row.unresolved_count == 0
    assert fresh(Application, approved.id).questions[0]["answer"] == "50000"  # approved answers untouched
    assert fresh(HumanRequest, dup.id).status == "answered"
    bank = {e.key: e.answer for e in get_profile(db).answer_bank}
    assert bank[key] == "70000 EUR"
    details = db.scalar(select(AuditLog.details).where(AuditLog.action == "human_request.answered"))
    assert "70000" not in str(details) and details["applications_updated"] >= 2
    assert client.post(f"/api/human-requests/{hr.id}/answer", json={"answer": "again"}).status_code == 409


def test_field_and_confirmation_answers(client, db, fresh):
    app = f.application(db, f.job(db), questions=[
        f.question("relo", "Willing to relocate?", type="select", options=["Yes", "No"], needs_user_input=True)])
    hr = f.human_request(db, answer_target=f"application:{app.id}:field:relo")
    assert client.post(f"/api/human-requests/{hr.id}/answer", json={"answer": "yes"}).status_code == 200
    q = fresh(Application, app.id).questions[0]
    assert (q["answer"], q["answer_source"], q["needs_user_input"]) == ("Yes", "user", False)

    confirmation = db.scalar(select(HumanRequest).where(HumanRequest.answer_target == "profile.confirmation:c-notice"))
    r = client.post(f"/api/human-requests/{confirmation.id}/answer", json={"answer": "One month; start March 2027"})
    assert r.status_code == 200, r.text
    profile = get_profile(db)
    assert next(c for c in profile.confirmations if c.id == "c-notice").answer == "One month; start March 2027"
    assert {e.key: e.answer for e in profile.answer_bank}["notice_period"] == "One month; start March 2027"

    other = f.human_request(db, kind="verification", title="Solve CAPTCHA")
    assert client.post(f"/api/human-requests/{other.id}/dismiss").json()["status"] == "dismissed"
    assert client.post(f"/api/human-requests/{other.id}/dismiss").status_code == 409
