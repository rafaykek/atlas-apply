"""Jobs, companies and contacts endpoints."""

from __future__ import annotations

from sqlalchemy import select

from app.models import Company, Contact, OutreachMessage, Task
from tests.api import factories as f

JOB_SUMMARY_KEYS = {
    "sponsor_status", "id", "title", "company_name", "company_id", "source", "source_url", "apply_url", "location_raw", "countries",
    "remote_type", "remote_scope", "pakistan_eligible", "visa_sponsorship", "relocation", "category",
    "employment_type", "seniority", "salary_min", "salary_max", "salary_currency", "salary_period",
    "salary_usd_annual_min", "salary_usd_annual_max", "posted_at", "discovered_at", "last_verified_at", "is_active",
    "stage", "stage_reason", "heuristic_score", "match_score", "priority_score", "competition_score",
    "competition_level", "recommendation", "scam_risk",
    "llm_evaluated", "application_id", "application_status",
}
JOB_DETAIL_KEYS = JOB_SUMMARY_KEYS | {
    "description_text", "department", "locations", "timezone_requirement", "eligibility_evidence", "visa_evidence",
    "relocation_evidence", "category_reason", "years_experience_min", "years_experience_max", "skills_required",
    "skills_nice", "education_requirement", "deadline", "equity", "salary_source", "score_breakdown",
    "match_explanation", "risk_flags", "also_seen_on", "duplicate_of_id", "notes", "user_rating", "last_seen_at",
    "closed_at", "scored_at", "company", "contacts", "application",
}
COMPANY_SUMMARY_KEYS = {
    "id", "name", "domain", "website", "careers_url", "ats_type", "ats_slug", "track_jobs", "hq_country", "size",
    "funding_stage", "tags", "remote_policy", "hires_in_pakistan", "sponsor_status", "quality_score",
    "research_status", "last_researched_at", "open_jobs", "top_priority", "contacts_count",
}
CONTACT_SUMMARY_KEYS = {
    "id", "company_id", "company_name", "job_id", "name", "title", "role_category", "linkedin_url", "profile_url",
    "email", "contact_status", "crm_stage", "do_not_contact", "last_contacted_at", "next_follow_up_at", "confidence",
}


def _ids(resp) -> list[int]:  # noqa: ANN001
    assert resp.status_code == 200, resp.text
    return [i["id"] for i in resp.json()["items"]]


def test_job_list_shape_views_filters_and_sorting(client, db):
    co = f.company(db, name="Acme AI")
    reloc = f.job(db, company_id=co.id, company_name="Acme AI", priority_score=90, countries=["NL"])
    remote = f.job(db, category="remote_pk_eligible", priority_score=None, countries=["US"], remote_type="remote",
                   stage="high_priority")
    unscored = f.job(db, category="contractor", priority_score=None, match_score=None)
    filtered = f.job(db, stage="filtered_out", category="not_eligible", priority_score=10)
    closed = f.job(db, is_active=False, priority_score=99)
    f.application(db, reloc)

    body = client.get("/api/jobs").json()
    assert set(body) == {"items", "total", "page", "page_size"} and body["page_size"] == 50
    assert set(body["items"][0]) == JOB_SUMMARY_KEYS
    ids = [i["id"] for i in body["items"]]
    assert filtered.id not in ids and closed.id not in ids  # include_filtered=false, active_only=true
    # priority desc with NULLS LAST, and asc keeps NULLs last as well
    assert ids[0] == reloc.id and set(ids[-2:]) == {remote.id, unscored.id}
    asc = _ids(client.get("/api/jobs", params={"order": "asc"}))
    assert asc[0] == reloc.id and set(asc[-2:]) == {remote.id, unscored.id}
    first = body["items"][0]
    assert first["application_id"] is not None and first["application_status"] == "needs_review"

    assert _ids(client.get("/api/jobs", params={"view": "relocation"})) == [reloc.id]
    assert set(_ids(client.get("/api/jobs", params={"view": "remote"}))) == {remote.id, unscored.id}
    assert _ids(client.get("/api/jobs", params={"view": "high_priority"})) == [remote.id]
    assert _ids(client.get("/api/jobs", params={"view": "filtered"})) == [filtered.id]
    assert filtered.id in _ids(client.get("/api/jobs", params={"include_filtered": "true"}))
    assert closed.id in _ids(client.get("/api/jobs", params={"active_only": "false"}))
    assert set(_ids(client.get("/api/jobs", params={"category": "relocation_visa,contractor"}))) == {reloc.id, unscored.id}
    assert _ids(client.get("/api/jobs", params={"country": "nl"})) == [reloc.id]
    assert _ids(client.get("/api/jobs", params={"q": "acme"})) == [reloc.id]
    assert _ids(client.get("/api/jobs", params={"min_priority": 80})) == [reloc.id]
    assert client.get("/api/jobs", params={"view": "bogus"}).status_code == 422

    page = client.get("/api/jobs", params={"page_size": 2, "page": 2}).json()
    assert page["total"] == 3 and page["page"] == 2 and len(page["items"]) == 1
    assert client.get("/api/jobs", params={"page_size": 500}).status_code == 422

    facets = client.get("/api/jobs/facets").json()
    assert set(facets) == {"countries", "sources", "categories", "stages", "seniority"}
    assert {"code": "NL", "count": 1} in facets["countries"]
    assert any(s["value"] == "filtered_out" for s in facets["stages"])


def test_job_detail_patch_and_actions(client, db, fresh):
    co = f.company(db)
    job = f.job(db, company_id=co.id, risk_flags=["suspicious", {"flag": "injection", "detail": "ignore previous"}],
                score_breakdown={"technical": 82, "experience": 70},
                match_explanation={"summary": "Good", "dimension_notes": {"technical": "Python + LLMs"}})
    f.contact(db, company_id=co.id)
    detail = client.get(f"/api/jobs/{job.id}").json()
    assert set(detail) == JOB_DETAIL_KEYS
    assert set(detail["company"]) == COMPANY_SUMMARY_KEYS and detail["company"]["open_jobs"] == 1
    assert len(detail["contacts"]) == 1 and set(detail["contacts"][0]) == CONTACT_SUMMARY_KEYS
    assert detail["risk_flags"] == [{"flag": "suspicious"}, {"flag": "injection", "detail": "ignore previous"}]
    assert detail["match_explanation"]["dimensions"][0] == {"key": "technical", "label": "Technical skills",
                                                            "score": 82.0, "note": "Python + LLMs"}
    assert detail["eligibility_evidence"] == [{"quote": "We sponsor visas", "source": "posting"}]
    assert client.get("/api/jobs/999999").status_code == 404

    r = client.patch(f"/api/jobs/{job.id}", json={"stage": "skipped", "notes": "not now", "user_rating": -1})
    assert r.status_code == 200 and r.json()["stage"] == "skipped" and r.json()["user_rating"] == -1
    assert client.patch(f"/api/jobs/{job.id}", json={"stage": "filtered_out"}).status_code == 422

    task_id = client.post(f"/api/jobs/{job.id}/rescore").json()["task_id"]
    assert fresh(Task, task_id).payload == {"job_id": job.id, "force": True}
    assert fresh(Task, client.post(f"/api/jobs/{job.id}/verify").json()["task_id"]).kind == "jobs.verify_one"
    prep = client.post(f"/api/jobs/{job.id}/prepare-application")
    assert fresh(Task, prep.json()["task_id"]).kind == "application.prepare"
    f.application(db, job)
    assert client.post(f"/api/jobs/{job.id}/prepare-application").status_code == 409


def test_companies(client, db, fresh, monkeypatch):
    from app.api import companies

    big = f.company(db, name="Zeta Labs")
    f.job(db, company_id=big.id, priority_score=88)
    f.job(db, company_id=big.id, priority_score=60)
    f.contact(db, company_id=big.id)
    small = f.company(db, name="Alpha Systems")
    body = client.get("/api/companies", params={"q": "a", "sort": "priority"}).json()
    names = [c["name"] for c in body["items"]]
    assert names.index("Zeta Labs") < names.index("Alpha Systems")
    zeta = next(c for c in body["items"] if c["name"] == "Zeta Labs")
    assert set(zeta) == COMPANY_SUMMARY_KEYS
    assert (zeta["open_jobs"], zeta["top_priority"], zeta["contacts_count"]) == (2, 88, 1)
    by_name = [c["name"] for c in client.get("/api/companies", params={"q": "a", "sort": "name"}).json()["items"]]
    assert by_name.index("Alpha Systems") < by_name.index("Zeta Labs")
    assert client.get("/api/companies", params={"has_research": "true", "q": "Zeta"}).json()["total"] == 0

    detail = client.get(f"/api/companies/{big.id}").json()
    assert {"description", "research", "research_history", "jobs", "contacts", "outreach"} <= set(detail)
    assert len(detail["jobs"]) == 2 and detail["research"] is None

    monkeypatch.setattr(companies, "_detect_ats", lambda url: None)  # no network
    created = client.post("/api/companies", json={"careers_url": "https://jobs.lever.co/newco"})
    assert created.status_code == 200, created.text
    data = created.json()
    assert (data["name"], data["ats_type"], data["ats_slug"], data["track_jobs"]) == ("Newco", "lever", "newco", True)
    assert data["domain"] is None  # never the ATS host
    board = fresh(Company, data["id"])
    tasks = db.scalars(select(Task).where(Task.kind == "discovery.company_board")).all()
    assert any(t.payload == {"company_id": board.id} for t in tasks)
    again = client.post("/api/companies", json={"name": "Newco", "website": "newco.example"}).json()
    assert again["id"] == data["id"]  # deduplicated on normalized name
    assert client.post("/api/companies", json={}).status_code == 422

    patched = client.patch(f"/api/companies/{small.id}", json={"notes": "warm intro", "track_jobs": True}).json()
    assert patched["notes"] == "warm intro" and patched["track_jobs"] is True
    rid = client.post(f"/api/companies/{small.id}/research").json()["task_id"]
    assert fresh(Task, rid).payload == {"company_id": small.id, "force": True}
    assert fresh(Company, small.id).research_status == "queued"
    assert fresh(Task, client.post(f"/api/companies/{small.id}/discover-contacts").json()["task_id"]).kind == "contacts.discover"
    assert client.get("/api/companies/999999").status_code == 404


def test_contacts_crm(client, db, fresh):
    co = f.company(db, name="Crm Co")
    a = f.contact(db, company_id=co.id, crm_stage="outreach_sent")
    f.contact(db, company_id=co.id, role_category="technical_recruiter")
    listed = client.get("/api/contacts", params={"company_id": co.id, "crm_stage": "outreach_sent,discovered"}).json()
    assert listed["total"] == 2 and set(listed["items"][0]) == CONTACT_SUMMARY_KEYS
    assert listed["items"][0]["company_name"] == "Crm Co"
    assert client.get("/api/contacts", params={"q": "crm co"}).json()["total"] == 2
    board = client.get("/api/contacts/board").json()
    assert [c["stage"] for c in board["columns"]][:3] == ["discovered", "researched", "outreach_drafted"]
    sent = next(c for c in board["columns"] if c["stage"] == "outreach_sent")
    assert sent["label"] == "Outreach sent" and [i["id"] for i in sent["items"]] == [a.id]

    created = client.post("/api/contacts", json={"company_id": co.id, "name": "Dana", "email": "dana@crm.example"})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["contact_status"] == "verified_email" and body["email_source"] == "added by user"
    assert {"relevance", "outreach_strategy", "sources", "related_job_ids", "outreach", "correspondence"} <= set(body)
    assert client.post("/api/contacts", json={"company_id": co.id, "name": "X", "email": "nope"}).status_code == 422

    draft = f.outreach(db, contact_id=a.id, company_id=co.id)
    r = client.patch(f"/api/contacts/{a.id}", json={"do_not_contact": True, "notes": "asked to stop"}).json()
    assert r["do_not_contact"] is True and r["crm_stage"] == "do_not_contact"
    assert fresh(OutreachMessage, draft.id).status == "cancelled"
    assert client.post(f"/api/contacts/{a.id}/draft-outreach", json={}).status_code == 409
    t = client.post(f"/api/contacts/{body['id']}/draft-outreach", json={"kind": "initial"}).json()["task_id"]
    assert fresh(Task, t).payload == {"contact_id": body["id"], "kind": "initial"}
    cleared = client.patch(f"/api/contacts/{body['id']}", json={"email": ""}).json()
    assert cleared["email"] is None and cleared["contact_status"] == "unavailable"
    assert fresh(Contact, body["id"]).email_source is None


def test_job_list_competition_filter_and_sort(client, db):
    quiet = f.job(db, priority_score=80, competition_score=88.0)
    busy = f.job(db, priority_score=85, competition_score=35.0)
    mid = f.job(db, priority_score=70, competition_score=60.0)
    unknown = f.job(db, priority_score=75)
    db.commit()
    items = {i["id"]: i for i in client.get("/api/jobs").json()["items"]}
    assert items[quiet.id]["competition_level"] == "low" and items[busy.id]["competition_level"] == "very_high"
    assert items[unknown.id]["competition_level"] is None
    assert _ids(client.get("/api/jobs", params={"competition": "low"})) == [quiet.id]
    assert set(_ids(client.get("/api/jobs", params={"competition": "low,medium"}))) == {quiet.id, mid.id}
    ranked = _ids(client.get("/api/jobs", params={"sort": "competition"}))
    assert ranked[:3] == [quiet.id, mid.id, busy.id]  # least competition first; unknown last
