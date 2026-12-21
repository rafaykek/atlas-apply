"""QA agent: fabrication, slop, sensitive-answer provenance, outreach recipient checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.agents.qa import (
    Issues,
    check_text,
    error_messages,
    kb_view,
    qa_application,
    qa_document,
    qa_outreach,
)
from app.models.tables import Application, Company, CompanyResearch, Contact, Document, Job, OutreachMessage
from app.profile.service import get_profile
from tests.conftest import FakeLLM, make_ctx

CLEAN_LETTER = (
    "Dear Hiring Team,\n\n"
    "Your posting for an AI Engineer asks for someone who has shipped LLM-based agents to production. At Tidewater "
    "Logistics I work as a Machine Learning Engineer, where I build LLM pipelines that extract fields from shipping "
    "documents with LangGraph and Python.\n\n"
    "Before that I was an NLP Engineer at Saffron Health, and I hold a Bachelor of Science in Computer Science from "
    "Karachi Institute of Computing.\n\n"
    "I would welcome a conversation about the role.\n\n"
    "Best regards,\nZainab Hashmi"
)


def _company_job(db, *, title: str = "AI Engineer", verified: datetime | None = None) -> tuple[Company, Job]:
    company = Company(name="Acme AI", normalized_name="acme ai", domain="acme.ai", website="https://acme.ai")
    db.add(company)
    db.flush()
    job = Job(company_id=company.id, company_name="Acme AI", source="greenhouse", source_job_id=f"j-{title}",
              source_url="https://boards.greenhouse.io/acme/jobs/1", title=title,
              description_text="We build agents for logistics. Python, LangGraph, RAG.",
              last_verified_at=verified or datetime.now(UTC))
    db.add(job)
    db.flush()
    return company, job


def _letter(db, text: str) -> Document:
    doc = Document(kind="cover_letter", title="Cover letter", text=text)
    db.add(doc)
    db.flush()
    return doc


def test_clean_letter_has_no_errors(db):
    report = qa_document(db, _letter(db, CLEAN_LETTER), get_profile(db))
    assert report["counts"]["error"] == 0, error_messages(report)


def test_fabricated_metric_is_an_error(db):
    text = CLEAN_LETTER.replace("with LangGraph and Python.", "with LangGraph and Python, cutting review time by 73%.")
    doc = _letter(db, text)
    report = qa_document(db, doc, get_profile(db))
    assert report["status"] == "failed"
    assert any("73" in m for m in error_messages(report))
    assert doc.qa_status == "failed" and doc.qa_report["status"] == "failed"


def test_invented_employer_is_an_error(db):
    text = CLEAN_LETTER.replace("Before that I was an NLP Engineer at Saffron Health",
                                "Before that I worked at Google as an NLP Engineer")
    report = qa_document(db, _letter(db, text), get_profile(db))
    assert any("Google" in m for m in error_messages(report))


def test_working_with_a_team_is_not_an_employer_claim(db):
    text = CLEAN_LETTER.replace("I would welcome a conversation about the role.",
                                "Working with Fraud analysts and with Platform teams is the next step I want. "
                                "I also worked with Initech on a pilot.")
    errors = error_messages(qa_document(db, _letter(db, text), get_profile(db)))
    assert not any("Fraud" in m or "Platform" in m for m in errors), errors
    assert any("Initech" in m for m in errors)  # an unknown organisation is still caught


def test_unresolved_confirmation_term_is_an_error(db):
    text = CLEAN_LETTER.replace("Before that I was an NLP Engineer at Saffron Health",
                                "Before that I built logistics dashboards at Harbourline")
    report = qa_document(db, _letter(db, text), get_profile(db))
    assert any("Harbourline" in m for m in error_messages(report))


def test_slop_phrases_are_flagged(db):
    kb = kb_view(get_profile(db))
    issues = Issues()
    check_text(issues, "I hope this email finds you well. I am passionate about cutting-edge AI and would love to "
                       "leverage my skills.", kb, location="body", mode="outreach")
    messages = " | ".join(i["message"] for i in issues.sorted())
    assert "I hope this email finds you well" in messages
    assert issues.count("error") >= 1  # generic opener in outreach / 3+ slop phrases


def test_fact_check_unsupported_claims_become_errors(db):
    llm = FakeLLM({"qa.fact_check": {"unsupported_claims": [
        {"claim": "led a team of engineers", "reason": "No leadership role in the knowledge base"}]}})
    report = qa_document(db, _letter(db, CLEAN_LETTER), get_profile(db), llm=llm)
    assert any("led a team of engineers" in m for m in error_messages(report))
    assert llm.calls and llm.calls[0]["purpose"].startswith("qa.fact_check")


# --------------------------------------------------------------------------------------- applications


def _application(db, questions: list[dict], *, verified: datetime | None = None) -> Application:
    company, job = _company_job(db, verified=verified)
    app = Application(job_id=job.id, company_id=company.id, status="needs_review", questions=questions)
    db.add(app)
    db.flush()
    return app


def test_llm_sourced_work_authorization_answer_is_an_error(db):
    app = _application(db, [{
        "id": "q1", "label": "Are you legally authorized to work in Germany?", "kind": "select", "required": True,
        "answer": "Yes", "answer_source": "llm", "sensitive": True,
    }])
    report = qa_application(db, app, get_profile(db))
    assert report["status"] == "failed"
    assert any("authorized to work" in m and "generated" in m for m in error_messages(report))


def test_profile_sourced_sponsorship_answer_needs_confirmed_profile(db):
    app = _application(db, [{
        "id": "q1", "label": "Will you require visa sponsorship?", "kind": "select", "required": True,
        "answer": "No", "answer_source": "profile", "sensitive": True,
    }])
    report = qa_application(db, app, get_profile(db))
    assert any("sponsorship need is not confirmed" in m for m in error_messages(report))


def test_user_answer_passes_and_stale_job_warns(db):
    app = _application(db, [{
        "id": "q1", "label": "Will you require visa sponsorship?", "kind": "select", "required": True,
        "answer": "Yes", "answer_source": "user", "sensitive": True,
    }], verified=datetime.now(UTC) - timedelta(days=5))
    report = qa_application(db, app, get_profile(db))
    assert not any("sponsor" in m.lower() for m in error_messages(report))
    assert any(i["severity"] == "warning" and "verified" in i["message"].lower() for i in report["issues"])


def test_required_question_unanswered_is_an_error(db):
    app = _application(db, [{"id": "q1", "label": "Why do you want to join?", "kind": "textarea", "required": True,
                             "answer": None}])
    report = qa_application(db, app, get_profile(db))
    assert any("Why do you want to join" in m for m in error_messages(report))


def test_duplicate_application_same_company_similar_title_warns(db):
    company, job = _company_job(db, title="Senior AI Engineer")
    db.add(Application(job_id=job.id, company_id=company.id, status="submitted",
                       submitted_at=datetime.now(UTC) - timedelta(days=20)))
    job2 = Job(company_id=company.id, company_name="Acme AI", source="lever", source_job_id="x2",
               title="AI Engineer (Senior)", last_verified_at=datetime.now(UTC))
    db.add(job2)
    db.flush()
    app2 = Application(job_id=job2.id, company_id=company.id, status="needs_review", questions=[])
    db.add(app2)
    db.flush()
    report = qa_application(db, app2, get_profile(db))
    assert any(i["severity"] == "warning" and "Acme AI" in i["message"] for i in report["issues"]), report["issues"]


# --------------------------------------------------------------------------------------------- outreach


def _contact(db, company: Company, **kw) -> Contact:
    c = Contact(company_id=company.id, name="Sara Khan", title="Head of Engineering", role_category="engineering_manager",
                **kw)
    db.add(c)
    db.flush()
    return c


def _outreach(db, contact: Contact, company: Company, body: str, **kw) -> OutreachMessage:
    msg = OutreachMessage(contact_id=contact.id, company_id=company.id, kind="initial", channel="email",
                          subject="Agents for freight quoting", body=body, **kw)
    db.add(msg)
    db.flush()
    return msg


GOOD_BODY = (
    "Hi Sara,\n\n"
    "I read your post on routing freight quotes with agents, especially the line that \"every quote now passes "
    "through a planner agent\". I build similar agentic workflows at Tidewater Logistics with LangGraph and Python.\n\n"
    "Would you be open to a short call about AI engineering roles on your team?\n\n"
    "Best,\nZainab Hashmi"
)


def _research(db, company: Company) -> None:
    db.add(CompanyResearch(company_id=company.id, summary="Acme AI builds agents for freight logistics.",
                           dossier={"recent_news": [{"text": "Every quote now passes through a planner agent.",
                                                     "url": "https://acme.ai/blog/planner"}]},
                           sources=[{"url": "https://acme.ai/blog/planner", "title": "Planner agents"}]))
    db.flush()


EVIDENCE = [{"claim": "Acme routes freight quotes through a planner agent",
             "source_url": "https://acme.ai/blog/planner", "quote": "every quote now passes through a planner agent"}]


def test_outreach_to_inferred_email_is_an_error(db):
    company, _ = _company_job(db)
    _research(db, company)
    contact = _contact(db, company, email="sara@acme.ai", contact_status="inferred_email")
    msg = _outreach(db, contact, company, GOOD_BODY, to_address="sara@acme.ai", personalization_evidence=EVIDENCE)
    report = qa_outreach(db, msg, get_profile(db))
    assert report["status"] == "failed"
    assert any("verified" in m.lower() for m in error_messages(report))


def test_outreach_with_verified_email_and_sourced_evidence_passes(db):
    company, _ = _company_job(db)
    _research(db, company)
    contact = _contact(db, company, email="sara@acme.ai", contact_status="verified_email",
                       email_source="https://acme.ai/team")
    msg = _outreach(db, contact, company, GOOD_BODY, to_address="sara@acme.ai", personalization_evidence=EVIDENCE)
    report = qa_outreach(db, msg, get_profile(db))
    assert report["counts"]["error"] == 0, error_messages(report)


def test_outreach_unsourced_evidence_and_product_claim_are_errors(db):
    company, _ = _company_job(db)
    _research(db, company)
    contact = _contact(db, company, email="sara@acme.ai", contact_status="verified_email")
    body = GOOD_BODY.replace("I build similar", "I have used Acme every day for a year, and I build similar")
    evidence = [{**EVIDENCE[0], "source_url": "https://example.com/made-up"}]
    msg = _outreach(db, contact, company, body, to_address="sara@acme.ai", personalization_evidence=evidence)
    errors = error_messages(qa_outreach(db, msg, get_profile(db)))
    assert any("example.com" in m for m in errors), errors
    assert any("used" in m.lower() for m in errors), errors


def test_qa_outreach_task_persists_report(db):
    company, _ = _company_job(db)
    _research(db, company)
    contact = _contact(db, company, email="sara@acme.ai", contact_status="inferred_email")
    msg = _outreach(db, contact, company, GOOD_BODY, to_address="sara@acme.ai", personalization_evidence=EVIDENCE)
    db.commit()
    from app.agents.qa import qa_outreach_task

    out = qa_outreach_task(make_ctx("qa.outreach", "qa", {"outreach_id": msg.id}), {"outreach_id": msg.id})
    assert out["status"] == "failed"
    db.expire_all()
    assert db.get(OutreachMessage, msg.id).qa_status == "failed"
