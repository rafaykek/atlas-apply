"""Outreach drafting: FakeLLM generation, QA-driven regeneration, guards, research wait, channels."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.agents.outreach import choose_channel, draft_outreach, strategy_for
from app.core.settings_store import update_section
from app.models.tables import (
    Application,
    Company,
    CompanyResearch,
    Contact,
    Job,
    Notification,
    OutreachMessage,
    Task,
)
from app.orchestrator.errors import DeferTask
from tests.conftest import FakeLLM, make_ctx

EVIDENCE = [{"claim": "Acme routes freight quotes through a planner agent",
             "source_url": "https://acme.ai/blog/planner", "quote": "every quote now passes through a planner agent"}]
GOOD_BODY = (
    "Hi Sara,\n\n"
    "I read your post on routing freight quotes with agents, especially the line that \"every quote now passes "
    "through a planner agent\". I build similar agentic workflows at Tidewater Logistics with LangGraph and Python.\n\n"
    "Would you be open to a short call about AI engineering roles on your team?\n\n"
    "Best,\nZainab Hashmi"
)
GOOD = {"subject": "Planner agents for freight quotes", "body": GOOD_BODY, "personalization_evidence": EVIDENCE,
        "strategy": "eng_manager", "word_count": 60, "linkedin_followup_message": ""}
BAD = {**GOOD, "body": GOOD_BODY.replace("with LangGraph and Python.",
                                         "with LangGraph and Python, cutting review time by 73%.")}
NO_FACT_ISSUES = {"unsupported_claims": []}


def _seed(db, *, research: bool = True, **contact_kw) -> tuple[Company, Job, Contact]:
    company = Company(name="Acme AI", normalized_name="acme ai", domain="acme.ai", website="https://acme.ai")
    db.add(company)
    db.flush()
    job = Job(company_id=company.id, company_name="Acme AI", source="greenhouse", source_job_id="1",
              source_url="https://boards.greenhouse.io/acme/jobs/1", title="AI Engineer",
              description_text="We build agents for logistics. Python, LangGraph, RAG.",
              last_verified_at=datetime.now(UTC))
    db.add(job)
    if research:
        db.add(CompanyResearch(company_id=company.id, summary="Acme AI builds agents for freight logistics.",
                               dossier={"recent_news": [{"text": "Every quote now passes through a planner agent.",
                                                         "url": "https://acme.ai/blog/planner"}]},
                               sources=[{"url": "https://acme.ai/blog/planner", "title": "Planner agents"}]))
    fields = {"email": "sara@acme.ai", "contact_status": "verified_email", "email_source": "https://acme.ai/team",
              **contact_kw}
    contact = Contact(company_id=company.id, job_id=None, name="Sara Khan", title="Head of Engineering",
                      role_category="engineering_manager", **fields)
    db.add(contact)
    db.flush()
    contact.job_id = job.id
    db.commit()
    return company, job, contact


def _run(contact_id: int, llm=None, **payload):
    payload = {"contact_id": contact_id, **payload}
    ctx = make_ctx("outreach.draft", "outreach", payload, llm)
    return draft_outreach(ctx, payload), ctx


def test_strategy_and_channel_selection():
    assert strategy_for("founder", "CEO & Co-founder") == "founder"
    assert strategy_for("technical_recruiter", "Technical Recruiter") == "recruiter"
    inferred = Contact(name="X", email="x@acme.ai", contact_status="inferred_email",
                       linkedin_url="https://www.linkedin.com/in/x")
    assert choose_channel(inferred) == ("linkedin", "https://www.linkedin.com/in/x")
    assert choose_channel(Contact(name="Y", email="y@acme.ai", contact_status="inferred_email")) is None
    assert choose_channel(Contact(name="Z", email="z@acme.ai", contact_status="verified_email"))[0] == "email"


def test_no_llm_skips_with_message(db):
    _, _, contact = _seed(db)
    out, _ = _run(contact.id)  # conftest: no Anthropic key -> LLM unavailable
    assert out == {"skipped": "llm_not_configured"}
    assert db.scalar(select(OutreachMessage)) is None


def test_draft_regenerates_once_when_qa_fails(db):
    _, job, contact = _seed(db)
    llm = FakeLLM({"outreach.draft": BAD, "outreach.redraft": GOOD, "qa.fact_check": NO_FACT_ISSUES})
    out, _ = _run(contact.id, llm, job_id=job.id)

    assert out["regenerated"] is True and out["channel"] == "email" and out["qa_status"] != "failed", out
    purposes = [c["purpose"] for c in llm.calls if c["purpose"].startswith("outreach.")]
    assert purposes == ["outreach.draft", "outreach.redraft"]
    redraft = next(c for c in llm.calls if c["purpose"] == "outreach.redraft")
    assert "73%" in redraft["user"] and "QA ISSUES" in redraft["user"]

    db.expire_all()
    msg = db.get(OutreachMessage, out["outreach_id"])
    assert msg.status == "needs_review" and msg.to_address == "sara@acme.ai"
    assert "73%" not in msg.body and msg.qa_report["status"] == msg.qa_status
    assert db.get(Contact, contact.id).crm_stage == "outreach_drafted"
    note = db.scalar(select(Notification).where(Notification.kind == "outreach_ready"))
    assert note.title == "Outreach ready for review: Sara Khan (Head of Engineering) at Acme AI"
    assert note.severity == "important" and note.action_url == f"/approvals?outreach={msg.id}"


def test_persistent_qa_failure_still_saved_for_review(db):
    _, job, contact = _seed(db)
    llm = FakeLLM({"outreach.draft": BAD, "outreach.redraft": BAD, "qa.fact_check": NO_FACT_ISSUES})
    out, _ = _run(contact.id, llm, job_id=job.id)
    assert out["qa_status"] == "failed" and out["regenerated"] is True
    assert len([c for c in llm.calls if c["purpose"] == "outreach.redraft"]) == 1  # only one retry
    db.expire_all()
    assert db.get(OutreachMessage, out["outreach_id"]).status == "needs_review"  # never auto-approved


def test_guard_duplicate_initial(db):
    company, _, contact = _seed(db)
    db.add(OutreachMessage(contact_id=contact.id, company_id=company.id, kind="initial", body="x"))
    db.commit()
    llm = FakeLLM()
    out, _ = _run(contact.id, llm)
    assert out["skipped"] == "duplicate" and llm.calls == []


def test_guard_do_not_contact(db):
    _, _, contact = _seed(db, do_not_contact=True)
    out, _ = _run(contact.id, FakeLLM())
    assert out["skipped"] == "do_not_contact"


def test_guard_company_cap(db):
    company, _, contact = _seed(db)
    for i in range(2):
        other = Contact(company_id=company.id, name=f"Other {i}", role_category="engineer")
        db.add(other)
        db.flush()
        db.add(OutreachMessage(contact_id=other.id, company_id=company.id, kind="initial", body="x"))
    db.commit()
    out, _ = _run(contact.id, FakeLLM())
    assert out["skipped"] == "company_cap"


def test_guard_daily_cap_defers(db):
    _, _, contact = _seed(db)
    update_section(db, "automation", {"max_outreach_drafts_per_day": 1})
    other = Contact(name="Elsewhere", role_category="engineer")
    db.add(other)
    db.flush()
    db.add(OutreachMessage(contact_id=other.id, kind="initial", body="x"))
    db.commit()
    with pytest.raises(DeferTask):
        _run(contact.id, FakeLLM())


def test_guard_no_channel(db):
    _, _, contact = _seed(db, email=None, contact_status="unavailable", email_source=None)
    out, _ = _run(contact.id, FakeLLM())
    assert out["skipped"] == "no_channel"


def test_follow_up_stops_after_response_and_cap(db):
    company, _, contact = _seed(db)
    sent_at = datetime.now(UTC) - timedelta(days=10)
    db.add(OutreachMessage(contact_id=contact.id, company_id=company.id, kind="initial", body="x", status="sent",
                           sent_at=sent_at))
    contact.last_response_at = sent_at + timedelta(days=1)
    db.commit()
    out, _ = _run(contact.id, FakeLLM(), kind="follow_up")
    assert out["skipped"] == "contact_responded"

    contact.last_response_at = None
    for _ in range(2):
        db.add(OutreachMessage(contact_id=contact.id, company_id=company.id, kind="follow_up", body="x",
                               status="sent", sent_at=sent_at + timedelta(days=2)))
    db.commit()
    out, _ = _run(contact.id, FakeLLM(), kind="follow_up")
    assert out["skipped"] == "max_follow_ups"


def test_application_follow_up_requires_awaiting_application(db):
    company, job, contact = _seed(db)
    app = Application(job_id=job.id, company_id=company.id, status="interview",
                      submitted_at=datetime.now(UTC) - timedelta(days=12))
    db.add(app)
    db.commit()
    out, _ = _run(contact.id, FakeLLM(), kind="application_follow_up", job_id=job.id, application_id=app.id)
    assert out["skipped"] == "application_not_awaiting_response"


def test_waits_for_company_research_then_drafts_without_it(db):
    company, job, contact = _seed(db, research=False)
    out_llm = FakeLLM()
    payload = {"contact_id": contact.id, "job_id": job.id}
    ctx = make_ctx("outreach.draft", "outreach", payload, out_llm)
    with pytest.raises(DeferTask):
        draft_outreach(ctx, payload)
    assert ctx.progress["research_waits"] == 1 and out_llm.calls == []
    research_task = db.scalar(select(Task).where(Task.kind == "company.research"))
    assert research_task.dedupe_key == f"research:{company.id}" and research_task.payload["company_id"] == company.id

    # After the maximum number of waits it drafts from the job posting alone and says so.
    job_evidence = [{"claim": "Acme builds agents for logistics", "source_url": "https://boards.greenhouse.io/acme/jobs/1",
                     "quote": "We build agents for logistics"}]
    body = ("Hi Sara,\n\nYour AI Engineer posting says \"We build agents for logistics\". I build agentic workflows "
            "at Tidewater Logistics with LangGraph and Python.\n\nWould you be open to a short call about the role?\n\n"
            "Best,\nZainab Hashmi")
    llm = FakeLLM({"outreach.draft": {**GOOD, "body": body, "personalization_evidence": job_evidence},
                   "qa.fact_check": NO_FACT_ISSUES})
    ctx2 = make_ctx("outreach.draft", "outreach", payload, llm)
    ctx2.progress = {"research_waits": 3}
    out = draft_outreach(ctx2, payload)
    assert out["outreach_id"] and out["regenerated"] is False, out
    db.expire_all()
    report = db.get(OutreachMessage, out["outreach_id"]).qa_report
    assert any("without company research" in i["message"] for i in report["issues"])


def test_linkedin_draft_with_post_acceptance_follow_up(db):
    _, job, contact = _seed(db, email="sara@acme.ai", contact_status="inferred_email", email_source=None,
                            linkedin_url="https://www.linkedin.com/in/sara-khan")
    note = ("Hi Sara, your post on routing freight quotes through a planner agent matches the agentic workflows I "
            "build at Tidewater Logistics with LangGraph. Open to connecting?")
    follow = ("Thanks for connecting, Sara. I build agentic workflows at Tidewater Logistics with LangGraph and Python. Would you "
              "be open to a short call about AI engineering roles on your team?")
    llm = FakeLLM({"outreach.draft": {**GOOD, "subject": "", "body": note, "linkedin_followup_message": follow},
                   "qa.fact_check": NO_FACT_ISSUES})
    out, _ = _run(contact.id, llm, job_id=job.id)
    assert out["channel"] == "linkedin" and out["linkedin_followup_id"], out
    db.expire_all()
    msg = db.get(OutreachMessage, out["outreach_id"])
    child = db.get(OutreachMessage, out["linkedin_followup_id"])
    assert msg.to_address == "https://www.linkedin.com/in/sara-khan" and msg.subject is None and len(msg.body) <= 300
    assert child.parent_id == msg.id and child.kind == "follow_up" and child.status == "needs_review"
