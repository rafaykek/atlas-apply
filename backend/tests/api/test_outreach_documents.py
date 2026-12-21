"""Outreach approval gate, documents (versioning, safe file serving) and master CV uploads."""

from __future__ import annotations

import io

from pypdf import PdfWriter
from sqlalchemy import select

from app.models import Correspondence, Document, MasterCVVersion, Task
from tests.api import factories as f

OUTREACH_SUMMARY_KEYS = {
    "id", "contact_id", "contact_name", "contact_title", "company_id", "company_name", "job_id", "job_title",
    "application_id", "channel", "kind", "strategy", "to_address", "subject", "status", "qa_status", "approved_at",
    "sent_at", "created_at",
}
DOC_SUMMARY_KEYS = {
    "id", "kind", "title", "status", "version", "parent_id", "application_id", "job_id", "company_id",
    "master_cv_version_id", "qa_status", "generated_by", "model", "created_at", "files",
}
MASTER_CV_KEYS = {"id", "version_no", "original_filename", "file_sha256", "is_current", "created_at", "created_by",
                  "notes", "structured", "file_url"}


def _send_tasks(db) -> list[Task]:  # noqa: ANN001
    db.rollback()
    return db.scalars(select(Task).where(Task.kind == "outreach.send")).all()


def test_outreach_approve_sends_only_to_verified_email(client, db):
    co = f.company(db, name="Mail Co")
    verified = f.contact(db, company_id=co.id, email="cto@mail.example", contact_status="verified_email")
    inferred = f.contact(db, company_id=co.id, email="guess@mail.example", contact_status="inferred_email")
    auto = f.outreach(db, contact_id=verified.id, company_id=co.id, to_address="CTO@mail.example")
    manual = f.outreach(db, contact_id=inferred.id, company_id=co.id, to_address="guess@mail.example")
    linkedin = f.outreach(db, contact_id=verified.id, company_id=co.id, channel="linkedin", to_address=None)

    listed = client.get("/api/outreach", params={"status": "needs_review", "company_id": co.id}).json()
    assert listed["total"] == 3 and set(listed["items"][0]) == OUTREACH_SUMMARY_KEYS
    detail = client.get(f"/api/outreach/{auto.id}").json()
    assert OUTREACH_SUMMARY_KEYS | {"body", "personalization_evidence", "qa_report", "error", "parent_id", "contact",
                                    "contact_status"} == set(detail)
    assert detail["contact_status"] == "verified_email" and detail["company_name"] == "Mail Co"

    assert client.post(f"/api/outreach/{auto.id}/approve").json()["status"] == "approved"
    assert [t.payload for t in _send_tasks(db)] == [{"outreach_id": auto.id}]
    for msg in (manual, linkedin):  # approved = "ready to send manually", nothing is queued
        assert client.post(f"/api/outreach/{msg.id}/approve").json()["status"] == "approved"
    assert len(_send_tasks(db)) == 1
    assert client.post(f"/api/outreach/{auto.id}/approve").status_code == 409

    sent = client.post(f"/api/outreach/{linkedin.id}/mark-sent").json()
    assert sent["status"] == "sent" and sent["sent_at"]
    db.rollback()
    assert db.scalar(select(Correspondence).where(Correspondence.outreach_id == linkedin.id)).direction == "outbound"


def test_outreach_edit_reject_and_do_not_contact(client, db):
    contact = f.contact(db, email="a@b.example", contact_status="verified_email")
    msg = f.outreach(db, contact_id=contact.id, to_address="a@b.example")
    edited = client.patch(f"/api/outreach/{msg.id}", json={"subject": "New", "to_address": "other@b.example"}).json()
    assert edited["subject"] == "New" and edited["to_address"] == "other@b.example"
    assert client.patch(f"/api/outreach/{msg.id}", json={"to_address": "bad"}).status_code == 422
    client.post(f"/api/outreach/{msg.id}/approve")
    assert _send_tasks(db) == []  # edited address ≠ verified address ⇒ manual send only
    assert client.patch(f"/api/outreach/{msg.id}", json={"body": "x"}).status_code == 409
    assert client.post(f"/api/outreach/{msg.id}/reject", json={"reason": "tone"}).json()["status"] == "rejected"

    dnc = f.contact(db, do_not_contact=True)
    blocked = f.outreach(db, contact_id=dnc.id)
    assert client.post(f"/api/outreach/{blocked.id}/approve").status_code == 409
    bulk = client.post("/api/approvals/bulk", json={"outreach_ids": [blocked.id], "action": "pause"}).json()
    assert bulk["results"][0]["ok"] is False


def test_document_file_confinement_and_inline_headers(client, db, tmp_path):
    from app.config import get_settings

    docs_dir = get_settings().documents_dir
    (docs_dir / "cv.pdf").write_bytes(b"%PDF-1.4 test")
    outside = tmp_path / "secret.pdf"
    outside.write_bytes(b"%PDF-1.4 secret")
    good = f.document(db, files={"pdf": "documents/cv.pdf"})
    escape = f.document(db, files={"pdf": "../secret.pdf", "docx": str(outside), "md": "documents/../../secret.pdf"})

    r = client.get(f"/api/documents/{good.id}/file", params={"format": "pdf"})
    assert r.status_code == 200 and r.content == b"%PDF-1.4 test"
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-frame-options"] == "DENY"
    inline = client.get(f"/api/documents/{good.id}/file", params={"format": "pdf", "inline": 1})
    assert inline.headers["content-disposition"].startswith("inline")
    assert inline.headers["x-frame-options"] == "SAMEORIGIN"
    for fmt in ("pdf", "docx", "md"):
        assert client.get(f"/api/documents/{escape.id}/file", params={"format": fmt}).status_code == 404
    md = client.get(f"/api/documents/{good.id}/file", params={"format": "md"})
    assert md.status_code == 200 and md.text == "# CV"  # served from the stored text

    listed = client.get("/api/documents", params={"kind": "tailored_cv"}).json()
    assert listed["total"] == 2 and set(listed["items"][0]) == DOC_SUMMARY_KEYS
    detail = client.get(f"/api/documents/{good.id}").json()
    assert set(detail) == DOC_SUMMARY_KEYS | {"content", "text", "changes", "qa_report"}


def test_document_edit_creates_version(client, db, fresh):
    job = f.job(db)
    app = f.application(db, job, status="approved")
    doc = f.document(db, application_id=app.id, job_id=job.id, text="Old text")
    app.cv_document_id = doc.id
    db.commit()
    r = client.patch(f"/api/documents/{doc.id}", json={"text": "New text"})
    assert r.status_code == 200, r.text
    new = r.json()
    assert (new["parent_id"], new["version"], new["text"], new["status"]) == (doc.id, 2, "New text", "draft")
    old = fresh(Document, doc.id)
    assert old.status == "superseded" and old.text == "Old text"  # the original stays
    application = client.get(f"/api/applications/{app.id}").json()
    assert application["cv_document"]["id"] == new["id"] and application["status"] == "needs_review"
    assert client.patch(f"/api/documents/{doc.id}", json={"text": "again"}).status_code == 409
    status_only = client.patch(f"/api/documents/{new['id']}", json={"status": "approved"}).json()
    assert status_only["id"] == new["id"] and status_only["status"] == "approved"


def _pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_master_cv_upload_creates_new_version(client, db, fresh):
    before = client.get("/api/master-cv").json()
    v1 = before["current"]
    assert v1 is not None and set(v1) == MASTER_CV_KEYS and v1["version_no"] == 1
    v1_file = client.get(v1["file_url"])
    assert v1_file.status_code == 200 and v1_file.content.startswith(b"%PDF")

    r = client.post("/api/master-cv", files={"file": ("my cv.pdf", _pdf_bytes(), "application/pdf")})
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2["version_no"] == 2 and v2["is_current"] is True and v2["original_filename"] == "my cv.pdf"
    old = fresh(MasterCVVersion, v1["id"])
    assert old.is_current is False and old.file_sha256 == v1["file_sha256"]
    assert client.get(v1["file_url"]).content == v1_file.content  # v1 file untouched
    task = db.scalar(select(Task).where(Task.kind == "profile.ingest_master_cv"))
    assert task.payload == {"master_cv_version_id": v2["id"]}
    after = client.get("/api/master-cv").json()
    assert after["current"]["id"] == v2["id"] and [v["version_no"] for v in after["versions"]] == [2, 1]

    assert client.post("/api/master-cv", files={"file": ("x.pdf", b"not a pdf", "application/pdf")}).status_code == 422
    big = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024)
    assert client.post("/api/master-cv", files={"file": ("big.pdf", big, "application/pdf")}).status_code == 413
    assert client.get("/api/master-cv/999/file").status_code == 404
