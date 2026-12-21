"""CV optimizer: tailoring writes a job-specific CV from cited knowledge-base sources; every line Claude
writes is validated (fabrications dropped, master wording restored), and the deterministic fallback only
reorders, adapts the headline and adds verified facts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.agents.cv_optimizer import (
    JobInfo,
    build_document,
    build_tailored_cv,
    tailor_deterministic,
    tailor_with_llm,
)
from app.db import session_scope
from app.documents.render import cv_to_markdown
from app.models import Application, Company, Document, HumanRequest, Job
from app.orchestrator.errors import PermanentError
from app.profile.schema import AnswerBankEntry
from app.profile.service import get_profile, save_profile
from tests.conftest import FakeLLM

JOB = JobInfo(
    id=1, title="AI Engineer, LLM Agents", company_name="Acme AI", countries=["DE"], location_raw="Berlin",
    description_text=("We build multi-agent LLM systems with LangGraph and RAG pipelines. You will ship "
                      "Python/FastAPI services on Azure, evaluate agents, and own document AI extraction."),
)
GO_JOB = JobInfo(
    id=2, title="Senior Software Engineer (Golang) - Payments", company_name="PayCo",
    description_text="Build payment services in Go and Kotlin on Kubernetes. Python and PostgreSQL a plus.",
    skills_required=["Go", "Kotlin", "Python", "PostgreSQL", "Kubernetes"],
)
WORKSHOP_JOB = JobInfo(
    id=3, title="Applied AI Engineer, Customers", company_name="Acme AI",
    description_text="Customer-facing role: build LLM agents with customers and run technical workshops.",
    skills_required=["AI Agents", "LangGraph", "Python"],
)


@pytest.fixture(autouse=True)
def _no_pdf(monkeypatch):
    from app.documents import pdf

    def no_pdf(*a, **k):
        raise pdf.PdfRenderError("disabled in unit tests")

    monkeypatch.setattr(pdf, "html_to_pdf_fitted", no_pdf)
    monkeypatch.setattr(pdf, "run_pdf_job", no_pdf)


def _all_bullets(cv):
    return {h.id: h.text for item in [*cv.experience, *cv.projects] for h in item.highlights}


def test_deterministic_tailoring_adapts_headline_drops_side_role_and_keeps_wording():
    profile = get_profile()
    master = profile.cv
    cv, changes, prio = tailor_deterministic(master, JOB, profile)
    assert cv.basics.headline == "AI Engineer, LLM Agents"
    # the part-time instructor role overlapping full-time work is left out for an industry engineering job
    assert [e.id for e in cv.experience] == [e.id for e in master.experience if e.id != "exp-codecollective"]
    assert any(c["item_id"] == "exp-codecollective" and c["change"] == "left out role" for c in changes)
    for e in cv.experience:  # master metadata and every master bullet, verbatim
        m = next(x for x in master.experience if x.id == e.id)
        assert (e.company, e.title, e.start, e.end) == (m.company, m.title, m.start, m.end)
        assert {h.text for h in m.highlights} <= {h.text for h in e.highlights}
        for h in e.highlights:  # anything added is a verified fact about THIS role, optional for the layout
            if h.id not in {x.id for x in m.highlights}:
                fact = next(f for f in profile.facts if f.id == h.source)
                assert fact.relates_to == e.id and prio[h.id] == 3
    assert prio["exp-tidewater-1"] in (1, 2) and min(prio[h.id] for h in cv.experience[0].highlights) == 1
    assert cv.summary == master.summary
    assert {s for g in cv.skills for s in g.skills} == {s for g in master.skills for s in g.skills}
    assert [(c.name, c.date) for c in cv.certifications] == [(c.name, c.date) for c in master.certifications]
    assert "harbourline" not in cv_to_markdown(cv).lower()
    assert all(c.get("reason") for c in changes)


def test_deterministic_keeps_teaching_role_when_the_job_values_it():
    profile = get_profile()
    cv, _, _ = tailor_deterministic(profile.cv, WORKSHOP_JOB, profile)
    assert "exp-codecollective" in [e.id for e in cv.experience]


def _draft(**over):
    base = {"headline": "", "summary": "", "summary_sources": [], "experience": [], "projects": [], "education": [],
            "skills": [], "keywords_used": [], "changes": []}
    base.update(over)
    return base


GOOD_SUMMARY = ("Machine Learning Engineer with 7 years of experience. At Tidewater Logistics, builds LLM pipelines "
                "that extract fields from bills of lading and customs forms, and cut per-document processing time from "
                "90 seconds to 12–15 seconds by batching and caching extraction calls. Previously fine-tuned "
                "transformer models with LoRA and built clinical NLP models at Saffron Health.")


def test_llm_draft_is_applied_with_sources_priorities_and_reasons():
    profile = get_profile()
    llm = FakeLLM({"cv.tailor": _draft(
        headline="AI Engineer, LLM Agents", headline_reason="Matches the role's focus",
        summary=GOOD_SUMMARY, summary_sources=["exp-tidewater-1", "exp-tidewater-4", "exp-saffron-2"],
        experience=[
            {"item_id": "exp-tidewater", "include": True, "bullets": [
                {"text": "Build LLM agents that read bills of lading, customs declarations and carrier emails, "
                         "replacing manual data entry for the operations team.",
                 "sources": ["exp-tidewater-1", "f-tidewater-agents"], "priority": 1},
                {"text": "Cut per-document processing time from 90 seconds to 12–15 seconds by batching and "
                         "caching extraction calls.",
                 "sources": ["exp-tidewater-4", "f-tidewater-batching"], "priority": 1},
                {"text": "The extraction pipeline processes about 3,000 shipping documents a day.", "sources": ["f-tidewater-scale"], "priority": 3},
            ]},
            {"item_id": "exp-codecollective", "include": True, "bullets": [
                {"text": "Taught machine learning foundations to career switchers.",
                 "sources": ["exp-codecollective-1"], "priority": 3}]},
            {"item_id": "exp-saffron", "bullets": [
                {"text": "Fine-tuned transformer models with LoRA to extract medication names and dosages from "
                         "scanned prescriptions.", "sources": ["exp-saffron-2"],
                 "priority": 1}]},
        ],
        projects=[{"item_id": "proj-monsoon", "bullets": [
            {"text": "Built an XGBoost model that combines rainfall forecasts and drainage data to flag "
                     "streets at risk of flooding six hours ahead.", "sources": ["proj-monsoon-1"], "priority": 2}]}],
        education=[{"text": "Ranked in the top 5% of the BS Computer Science class.", "sources": ["f-top5"],
                    "priority": 3}],
    )})
    cv, changes, prio = tailor_with_llm(profile.cv, JOB, profile, llm=llm)
    assert cv.basics.headline == "AI Engineer, LLM Agents"
    assert cv.summary == GOOD_SUMMARY
    tidewater = cv.experience[0]
    assert [h.id for h in tidewater.highlights] == ["exp-tidewater-t1", "exp-tidewater-t2", "exp-tidewater-t3"]
    assert tidewater.highlights[1].metrics == ["90 seconds to 12–15 seconds"]
    assert tidewater.highlights[0].source == "tailored:exp-tidewater-1,f-tidewater-agents"
    assert prio["exp-tidewater-t1"] == 1 and prio["exp-tidewater-t3"] == 3
    # Karachi Code Collective is left out for this job even though the draft included it
    assert "exp-codecollective" not in [e.id for e in cv.experience]
    # titles, dates and companies come from the master CV
    assert [(e.company, e.title, e.start, e.end) for e in cv.experience] == \
        [(e.company, e.title, e.start, e.end) for e in profile.cv.experience if e.id != "exp-codecollective"]
    assert len(cv.projects) >= 2 and cv.projects[0].id == "proj-monsoon"
    assert any("top 5%" in h.text for h in cv.education[0].highlights)
    assert any(c["section"] == "keywords" for c in changes)
    assert not [c for c in changes if c["change"] == "bullet dropped"], changes


def test_llm_fabrications_are_dropped_and_master_wording_restored():
    profile = get_profile()
    master = _all_bullets(profile.cv)
    llm = FakeLLM({"cv.tailor": _draft(
        headline="Senior Golang Engineer at PayCo",
        summary="Engineer at Google with 5 years building payment systems in Go; improved accuracy by 73%.",
        experience=[
            {"item_id": "exp-tidewater", "bullets": [
                {"text": "Deployed Tidewater agents on Kubernetes with Go microservices.",
                 "sources": ["exp-tidewater-3"], "priority": 1},
                {"text": "Reduced latency by 30–40% across the Tidewater platform.", "sources": ["exp-tidewater-2"],
                 "priority": 1},
                {"text": "Cut per-document processing time from 90s to 12s with batching.",
                 "sources": ["exp-tidewater-4"], "priority": 1},
            ]},
            {"item_id": "exp-saffron", "bullets": [
                {"text": "Built a search engine at Google.", "sources": ["exp-induscart-1"], "priority": 2},
                {"text": "Led Harbourline logistics dashboards.", "sources": ["exp-saffron-1"], "priority": 2}]},
        ],
    )})
    cv, changes, prio = tailor_with_llm(profile.cv, GO_JOB, profile, llm=llm)
    md = cv_to_markdown(cv)
    for bad in ("Google", "Harbourline", "Kubernetes with Go", "73%", "Golang", "Kotlin", "90s"):
        assert bad not in md, bad
    dropped = [c for c in changes if c["change"] == "bullet dropped"]
    assert len(dropped) == 5, dropped
    reasons = " ".join(c["reason"] for c in dropped)
    assert "unknown_entity" in reasons and "unverified_number" in reasons
    assert "no valid source" in reasons and "metric not kept verbatim" in reasons
    # what the failed bullets covered comes back in the master's wording
    bullets = _all_bullets(cv)
    for hid in ("exp-tidewater-2", "exp-tidewater-3", "exp-tidewater-4", "exp-saffron-1"):
        assert bullets[hid] == master[hid]
    assert cv.basics.headline == "Software Engineer, Payments" or "Golang" not in cv.basics.headline
    assert any(c["section"] == "headline" and "not used" in c["change"] for c in changes)
    assert cv.summary == profile.cv.summary
    assert any(c["change"] == "summary rewrite rolled back to master" for c in changes)
    kw = next(c for c in changes if c["section"] == "keywords")
    assert "Go" in kw["reason"] and "Kotlin" in kw["reason"]


def test_teaching_role_kept_when_job_values_it_and_full_time_roles_never_dropped():
    profile = get_profile()
    llm = FakeLLM({"cv.tailor": _draft(experience=[
        {"item_id": "exp-codecollective", "include": True, "bullets": [
            {"text": "Taught a 12-week machine learning foundations course for career switchers, covering "
                     "Python, scikit-learn and model evaluation.", "sources": ["exp-codecollective-1"], "priority": 2}]},
        {"item_id": "exp-induscart", "include": False, "bullets": []},
    ])})
    cv, changes, _ = tailor_with_llm(profile.cv, WORKSHOP_JOB, profile, llm=llm)
    ids = [e.id for e in cv.experience]
    assert "exp-codecollective" in ids and "exp-induscart" in ids
    assert any(c["item_id"] == "exp-induscart" and c["change"] == "kept role" for c in changes)


def test_skills_are_limited_to_existing_groups_and_evidenced_skills():
    profile = get_profile()
    llm = FakeLLM({"cv.tailor": _draft(skills=[
        {"name": "Languages", "skills": ["Python", "FastAPI", "Go"]},
        {"name": "LLM Applications", "skills": ["RAG", "Agent Workflows"]},
        {"name": "Machine Learning", "skills": ["PyTorch", "Haskell"]},
        {"name": "Data & MLOps", "skills": ["Docker"]},
        {"name": "Invented Group", "skills": ["Python"]},
    ])})
    cv, changes, _ = tailor_with_llm(profile.cv, GO_JOB, profile, llm=llm)
    skills = {s for g in cv.skills for s in g.skills}
    groups = {g.name for g in cv.skills}
    assert "FastAPI" in skills  # evidenced by a verified fact
    assert "Go" not in skills and "Haskell" not in skills and "Invented Group" not in groups
    assert {"PostgreSQL", "Kubernetes"} <= skills  # listed skills the job asks for are never dropped
    assert len(skills) >= 20  # thin selections are topped up for keyword matching
    assert groups <= {g.name for g in profile.cv.skills}


def test_unresolved_employer_never_leaks_even_from_facts():
    profile = get_profile()
    assert any(c.id == "c-harbourline" and c.blocking and not c.answer for c in profile.confirmations)
    cv, _, _ = tailor_deterministic(profile.cv, JOB, profile)
    assert "harbourline" not in cv_to_markdown(cv).lower()


def _make_app() -> int:
    with session_scope() as s:
        c = Company(name="Acme AI", normalized_name="acme ai")
        s.add(c)
        s.flush()
        job = Job(company_id=c.id, company_name="Acme AI", source="greenhouse", source_job_id="acme:1",
                  title="AI Engineer, LLM Agents", description_text=JOB.description_text, countries=["DE"],
                  location_raw="Berlin, Germany", last_verified_at=datetime.now(UTC))
        s.add(job)
        s.flush()
        app = Application(job_id=job.id, company_id=c.id, status="drafting", method="greenhouse", questions=[])
        s.add(app)
        s.flush()
        return app.id


def test_build_tailored_cv_versions_and_supersedes():
    app_id = _make_app()
    first = build_tailored_cv(app_id)
    second = build_tailored_cv(app_id)
    assert first["method"] == "deterministic" and first["files"].get("docx") and first["files"].get("md")
    with session_scope() as s:
        d1, d2 = s.get(Document, first["document_id"]), s.get(Document, second["document_id"])
        assert d1.status == "superseded" and d2.version == 2 and d2.parent_id == d1.id
        assert s.get(Application, app_id).cv_document_id == d2.id
        assert d2.files["docx"].startswith("documents/app-")
        assert d2.qa_status in ("passed", "warnings", "failed", "pending")


def test_documents_need_claude_and_salary_is_never_invented():
    app_id = _make_app()
    with pytest.raises(PermanentError):
        build_document("cover_letter", application_id=app_id)
    res = build_document("salary_response", application_id=app_id)
    assert res["status"] == "needs_input" and res["answer_key"] == "salary_expectation:DE:EUR"
    with session_scope() as s:
        hr = s.get(HumanRequest, res["human_request_id"])
        assert hr.answer_target == "bank:salary_expectation:DE:EUR"
        profile = get_profile(s)
        profile.answer_bank.append(AnswerBankEntry(key="salary_expectation:DE", question="Salary (Germany)",
                                                   answer="EUR 72,000 gross per year"))
        save_profile(s, profile, changed_by="test", reason="bank")
    llm = FakeLLM({"documents.salary_response": {
        "paragraphs": ["Thank you for asking. My expectation for this role is EUR 72,000 gross per year, and I am "
                       "happy to discuss the overall package."], "kb_ids_used": [], "dossier_points_used": []}})
    res2 = build_document("salary_response", application_id=app_id, llm=llm)
    with session_scope() as s:
        doc = s.get(Document, res2["document_id"])
        assert "72,000" in doc.text
        assert s.scalars(select(Document).where(Document.kind == "salary_response")).all()


def test_letter_address_uses_one_place_not_an_eligibility_list():
    from app.agents.cv_optimizer import letter_address_location

    assert letter_address_location("Berlin, Germany") == "Berlin, Germany"
    assert letter_address_location("London; Remote") == "London"
    for not_a_place in ("Worldwide", "Remote - EMEA", "Afghanistan, Albania, Algeria, Andorra, Angola, Anguilla",
                        "Bangladesh, Egypt, Ghana, India, Kenya", "", None):
        assert letter_address_location(not_a_place) is None


# --- Claude fact-check during preparation -------------------------------------------------------------------

OVERCLAIM = GOOD_SUMMARY.replace("builds LLM pipelines", "runs LLM pipelines")
FLAG = "runs LLM pipelines that extract fields"


def _fact_checked_llm(*, fixed_on_rewrite: bool) -> FakeLLM:
    def tailor(user, **_):
        rewrite = "FACT-CHECK OF YOUR PREVIOUS DRAFT" in user
        summary = GOOD_SUMMARY if rewrite and fixed_on_rewrite else OVERCLAIM
        return _draft(headline="AI Engineer, LLM Agents", summary=summary,
                      summary_sources=["exp-tidewater-1", "exp-tidewater-4", "exp-saffron-2"])

    def check(user, **_):
        claims = [{"claim": FLAG, "reason": "the knowledge base says builds, not runs"}] if FLAG in user else []
        return {"unsupported_claims": claims}

    return FakeLLM({"cv.tailor": tailor, "qa.fact_check": check})


def test_fact_check_flags_trigger_one_rewrite_that_is_kept_when_clean():
    llm = _fact_checked_llm(fixed_on_rewrite=True)
    result = build_tailored_cv(_make_app(), llm=llm)
    purposes = [c["purpose"] for c in llm.calls]
    assert purposes == ["cv.tailor", "qa.fact_check:tailored_cv", "cv.tailor", "qa.fact_check:tailored_cv"]
    rewrite_prompt = llm.calls[2]["user"]
    assert "FACT-CHECK OF YOUR PREVIOUS DRAFT" in rewrite_prompt and FLAG in rewrite_prompt
    with session_scope() as s:
        doc = s.get(Document, result["document_id"])
        assert FLAG not in doc.text and "builds LLM pipelines" in doc.text
        assert doc.qa_report["fact_check"] is True
        assert not [i for i in doc.qa_report["issues"] if i.get("location") == "fact_check"]
        assert any("rewrote the CV after a fact-check flagged 1 claim" in c["change"] for c in doc.changes)


def test_claims_still_flagged_after_the_rewrite_fail_qa():
    llm = _fact_checked_llm(fixed_on_rewrite=False)
    result = build_tailored_cv(_make_app(), llm=llm)
    with session_scope() as s:
        doc = s.get(Document, result["document_id"])
        assert FLAG in doc.text
        assert doc.qa_status == "failed" and doc.qa_report["fact_check"] is True
        assert any(FLAG in i["message"] for i in doc.qa_report["issues"] if i["severity"] == "error")


def test_clean_draft_needs_one_check_and_no_rewrite():
    llm = FakeLLM({"cv.tailor": _draft(headline="AI Engineer, LLM Agents", summary=GOOD_SUMMARY,
                                       summary_sources=["exp-tidewater-1", "exp-tidewater-4", "exp-saffron-2"]),
                   "qa.fact_check": {"unsupported_claims": []}})
    result = build_tailored_cv(_make_app(), llm=llm)
    assert [c["purpose"] for c in llm.calls] == ["cv.tailor", "qa.fact_check:tailored_cv"]
    with session_scope() as s:
        assert s.get(Document, result["document_id"]).qa_report["fact_check"] is True


def test_claims_on_lines_the_layout_dropped_are_not_reported():
    from app.agents.cv_optimizer import _claim_present

    text = "## Summary\n\n**AI Engineer** with 3+ years building document pipelines."
    assert _claim_present('Unsupported claim (fact-check): "AI Engineer with 3+ years" — reason', text)
    assert not _claim_present('Unsupported claim (fact-check): "led a team of 5" — not in the KB', text)
    assert _claim_present("message without a quoted claim", text)
