"""Recruiter / decision-maker discovery: public sources only, honest contact statuses, caps, outreach."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import respx
from sqlalchemy import select

from app.agents import recruiter_discovery as rd
from app.core.settings_store import update_section
from app.models.tables import AgentEvent, Company, Contact, Job, Task
from app.orchestrator.queue import enqueue
from tests.conftest import FakeLLM, make_ctx

HOMEPAGE = """<html><head><title>Acme AI</title></head><body>
<a href="/team">Team</a> <a href="https://www.linkedin.com/company/acme-ai">LinkedIn</a></body></html>"""
TEAM_PAGE = """<html><head><title>Team — Acme AI</title>
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Person", "name": "Maria Garcia",
 "jobTitle": "Chief Technology Officer", "sameAs": ["https://www.linkedin.com/in/maria-garcia"]}</script>
</head><body><h1>Our team</h1>
<div>Jane Doe — Co-founder &amp; CEO</div>
<div>John Smith — Head of Talent</div>
<div>Ali Khan — Engineering Manager</div>
<div>Sara Lee — VP Engineering</div>
<div>Tom Brown — Head of AI</div>
<p>Press and partnerships: write to <a href="mailto:jane.doe@acme.ai">jane.doe@acme.ai</a></p>
</body></html>"""


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import app.core.http as h

    monkeypatch.setattr(h, "_http", None)
    monkeypatch.setattr(h.PoliteHttp, "_throttle", lambda self, host: None)
    monkeypatch.setattr(h.PoliteHttp, "_sleep_backoff", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(rd, "mx_check", lambda domain: True)
    monkeypatch.setattr(rd, "hunter_client", lambda: None)
    yield
    h._http = None


@pytest.fixture
def web():
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        router.route(host="www.linkedin.com").respond(200, html="<html>must never be fetched</html>")
        router.route(host="linkedin.com").respond(200, html="<html>must never be fetched</html>")
        yield router


def linkedin_called(router) -> bool:
    return any("linkedin.com" in str(c.request.url) for c in router.calls)


def site(router, team: bool = True) -> None:
    router.get("https://acme.ai/").respond(200, html=HOMEPAGE)
    if team:
        router.get("https://acme.ai/team").respond(200, html=TEAM_PAGE)
    router.route(host="acme.ai").respond(404)


def seed(db, *, source: str = "greenhouse", raw: dict | None = None, description: str = "Build RAG agents.") -> tuple[int, int]:
    company = Company(name="Acme AI", normalized_name="acme ai", domain="acme.ai", website="https://acme.ai/",
                      size="11-50")
    db.add(company)
    db.flush()
    job = Job(company_id=company.id, company_name="Acme AI", source=source, source_job_id="123",
              source_url="https://news.ycombinator.com/item?id=123" if source == "hn" else "https://acme.ai/jobs/1",
              title="Applied AI Engineer", description_text=description, raw=raw or {})
    db.add(job)
    db.commit()
    return company.id, job.id


def run(company_id: int, job_id: int | None, llm=None) -> dict:
    payload = {"company_id": company_id, **({"job_id": job_id} if job_id else {})}
    return rd.discover_contacts(make_ctx("contacts.discover", "recruiter_discovery", payload, llm=llm), payload)


def contacts(db) -> dict[str, Contact]:
    db.expire_all()
    return {c.name: c for c in db.scalars(select(Contact)).all()}


def draft_tasks(db) -> list[Task]:
    db.expire_all()
    return list(db.scalars(select(Task).where(Task.kind == "outreach.draft")).all())


def test_hn_post_email_is_verified(db, web):
    site(web, team=False)
    raw = {"text": "Acme AI | Applied AI Engineer | Berlin | VISA<p>We sponsor visas. Email Jane Doe at "
                   '<a href="mailto:jane.doe@acme.ai">jane.doe@acme.ai</a> with your CV.'}
    company_id, job_id = seed(db, source="hn", raw=raw)

    out = run(company_id, job_id)

    jane = contacts(db)["Jane Doe"]
    assert jane.contact_status == "verified_email" and jane.email == "jane.doe@acme.ai"
    assert "news.ycombinator.com/item?id=123" in jane.email_source
    assert jane.role_category == "hiring_manager" and jane.crm_stage == "researched"
    assert out["verified_emails"] == 1
    tasks = draft_tasks(db)
    assert len(tasks) == 1 and tasks[0].payload == {"contact_id": jane.id, "job_id": job_id}
    assert tasks[0].dedupe_key == f"outreach-draft:{jane.id}:{job_id}"
    msgs = [e.message for e in db.scalars(select(AgentEvent).where(AgentEvent.agent == "recruiter_discovery"))]
    assert "Found 1 decision-maker at Acme AI (1 verified email)" in msgs
    assert not linkedin_called(web)


def test_team_page_pattern_inference_stays_inferred_and_linkedin_never_fetched(db, web):
    site(web)
    update_section(db, "automation", {"max_contacts_per_company": 10})
    db.commit()
    company_id, job_id = seed(db)

    out = run(company_id, job_id)

    people = contacts(db)
    assert people["Jane Doe"].contact_status == "verified_email"
    assert people["Jane Doe"].email_source == "https://acme.ai/team"
    john = people["John Smith"]
    assert john.contact_status == "inferred_email" and john.email == "john.smith@acme.ai"
    assert john.email_source.startswith(rd.INFERRED_NOTE) and "jane.doe@acme.ai" in john.email_source
    maria = people["Maria Garcia"]
    # profile known + pattern-guessed address: the status reflects the (unverified) email it carries
    assert maria.role_category == "cto" and maria.contact_status == "inferred_email"
    assert maria.email == "maria.garcia@acme.ai" and maria.email_source.startswith(rd.INFERRED_NOTE)
    assert maria.linkedin_url == "https://www.linkedin.com/in/maria-garcia"  # recorded, never fetched
    assert out["pattern_inferred"] >= 4
    assert not linkedin_called(web)
    # small company: a single outreach draft, never to an inferred address
    tasks = draft_tasks(db)
    assert len(tasks) == 1
    assert db.get(Contact, tasks[0].payload["contact_id"]).contact_status in ("verified_email", "public_profile")


def test_contacts_capped_and_prioritised_by_company_size(db, web):
    site(web)
    company_id, job_id = seed(db)

    out = run(company_id, job_id)

    people = contacts(db)
    assert len(people) == 3  # max_contacts_per_company default
    assert out["candidates_seen"] > 3
    roles = {c.role_category for c in people.values()}
    assert {"cto", "founder"} <= roles  # small company → CTO / founders first
    run(company_id, job_id)  # a re-run merges instead of exceeding the cap
    assert len(contacts(db)) == 3


def test_hunter_results_are_inferred_with_confidence(db, web, monkeypatch):
    site(web, team=False)
    hunter = SimpleNamespace(domain_search=lambda domain: {"data": {"emails": [
        {"value": "sara.lee@acme.ai", "first_name": "Sara", "last_name": "Lee", "position": "VP Engineering",
         "confidence": 91, "sources": []}]}})
    monkeypatch.setattr(rd, "hunter_client", lambda: hunter)
    company_id, job_id = seed(db)

    run(company_id, job_id)

    sara = contacts(db)["Sara Lee"]
    assert sara.contact_status == "inferred_email" and sara.email == "sara.lee@acme.ai"
    assert sara.email_source.startswith(rd.INFERRED_NOTE) and "confidence 91" in sara.email_source
    assert draft_tasks(db) == []  # inferred addresses are never drafted automatically


def test_llm_research_linkedin_recorded_not_fetched_and_email_unconfirmed_dropped(db, web):
    site(web, team=False)
    li = "https://www.linkedin.com/in/omar-farooq"
    person = {"name": "Omar Farooq", "title": "CTO", "role_category": "cto", "currently_at_company": True,
              "source_url": li, "quote": "Omar Farooq - CTO at Acme AI", "linkedin_url": li, "profile_url": "",
              "email": "omar@acme.ai", "email_source_url": li, "relevance": "Leads engineering"}
    ghost = {**person, "name": "Ghost Person", "source_url": "https://made-up.example/", "linkedin_url": "",
             "quote": "Ghost Person", "email": ""}
    llm = FakeLLM({
        "contacts.extract:": {"people": [], "injection_detected": False},
        "contacts.research:": ({"people": [person, ghost], "injection_detected": False},
                               [{"url": li, "title": "Omar Farooq - CTO - Acme AI | LinkedIn"}], ""),
    })
    company_id, job_id = seed(db)

    out = run(company_id, job_id, llm=llm)

    assert out["method"] == "llm_web"
    research_call = next(c for c in llm.calls if c["purpose"].startswith("contacts.research:"))
    assert "linkedin.com" in research_call["fetch_blocked_domains"] and research_call["include_profile"] is False
    people = contacts(db)
    assert "Ghost Person" not in people
    omar = people["Omar Farooq"]
    assert omar.linkedin_url == li and omar.email is None and omar.contact_status == "public_profile"
    assert not linkedin_called(web)


def test_outreach_respects_daily_cap_and_toggle(db, web):
    site(web)
    enqueue("outreach.draft", {"contact_id": 999}, agent="outreach", dedupe_key="other")
    update_section(db, "automation", {"max_outreach_drafts_per_day": 1})
    db.commit()
    company_id, job_id = seed(db)
    run(company_id, job_id)
    assert [t.payload.get("contact_id") for t in draft_tasks(db)] == [999]  # cap already used

    update_section(db, "automation", {"max_outreach_drafts_per_day": 10, "auto_draft_outreach": False})
    db.commit()
    run(company_id, job_id)
    assert len(draft_tasks(db)) == 1


def test_no_contacts_when_nothing_public(db, web):
    web.route(host="acme.ai").respond(404)
    company_id, job_id = seed(db)
    out = run(company_id, job_id)
    assert out["status"] == "ok" and out["contacts"] == [] and contacts(db) == {}


def test_helpers():
    assert set(rd.emails_in("reach jane [at] acme [dot] ai or jobs@acme.ai")) == {"jane@acme.ai", "jobs@acme.ai"}
    assert rd.classify_role("Chief Technology Officer") == "cto"
    assert rd.detect_pattern("jane.doe", "Jane Doe") == "{first}.{last}"
    assert not rd.looks_like_person_name("Acme AI", "Acme AI")
