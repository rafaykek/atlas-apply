"""application.prepare against a respx-mocked Greenhouse job board API (no real network, no Claude, no submit)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.agents.application import (
    answer_key_for,
    apply_bank_answer,
    apply_field_answer,
    detect_method,
    greenhouse_form,
    match_option,
    prepare_application,
)
from app.automation.schema import FormField
from app.core.settings_store import update_section
from app.db import session_scope
from app.models import Application, Company, Document, HumanRequest, Job
from tests.conftest import FakeLLM, make_ctx

GH = "https://boards-api.greenhouse.io/v1/boards"


def _yes_no(qid: int, label: str) -> dict:
    return {"label": label, "required": True, "fields": [{
        "name": f"question_{qid}", "type": "multi_value_single_select",
        "values": [{"label": "Yes", "value": 1}, {"label": "No", "value": 0}]}]}


def gh_payload(gid: int, title: str, *, cover_required: bool = False) -> dict:
    return {
        "id": gid, "internal_job_id": gid + 1, "title": title,
        "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{gid}",
        "location": {"name": "Berlin, Germany"}, "updated_at": "2026-12-01T10:00:00-05:00",
        "content": "&lt;p&gt;Build LLM agents in Python.&lt;/p&gt;",
        "questions": [
            {"label": "First Name", "required": True, "fields": [{"name": "first_name", "type": "input_text"}]},
            {"label": "Last Name", "required": True, "fields": [{"name": "last_name", "type": "input_text"}]},
            {"label": "Email", "required": True, "fields": [{"name": "email", "type": "input_text"}]},
            {"label": "Phone", "required": False, "fields": [{"name": "phone", "type": "input_text"}]},
            {"label": "Resume/CV", "required": True, "fields": [
                {"name": "resume", "type": "input_file"}, {"name": "resume_text", "type": "textarea"}]},
            {"label": "Cover Letter", "required": cover_required, "fields": [
                {"name": "cover_letter", "type": "input_file"}, {"name": "cover_letter_text", "type": "textarea"}]},
            {"label": "LinkedIn Profile", "required": False, "fields": [
                {"name": "question_1001", "type": "input_text"}]},
            _yes_no(1002, "Are you legally authorized to work in Germany?"),
            _yes_no(1003, "Will you now or in the future require visa sponsorship?"),
            {"label": "What are your salary expectations?", "required": True,
             "fields": [{"name": "question_1004", "type": "input_text"}]},
            {"label": "Why do you want to work here?", "required": False,
             "fields": [{"name": "question_1005", "type": "textarea"}]},
        ],
        "location_questions": [],
        "compliance": [{"type": "eeoc", "questions": [{"label": "Gender", "required": False, "fields": [{
            "name": "gender", "type": "multi_value_single_select",
            "values": [{"label": "Male", "value": 1}, {"label": "Female", "value": 2},
                       {"label": "Decline To Self Identify", "value": 3}]}]}]}],
        "data_compliance": [{"type": "gdpr", "requires_consent": True, "requires_processing_consent": True,
                             "requires_retention_consent": False, "retention_period": None}],
    }


@pytest.fixture(autouse=True)
def _fast_and_offline(monkeypatch):
    from app.core import http as h
    from app.documents import pdf

    monkeypatch.setattr(h.PoliteHttp, "_throttle", lambda self, host: None)

    def no_pdf(*a, **k):
        raise pdf.PdfRenderError("PDF rendering disabled in this test")

    monkeypatch.setattr(pdf, "html_to_pdf_fitted", no_pdf)  # DOCX is the upload; PDF tested in tests/documents
    monkeypatch.setattr(pdf, "run_pdf_job", no_pdf)  # CV layout fitting (tests/documents/test_fit.py)


def make_job(slug: str, gid: int, title: str = "AI Engineer", company: str | None = None) -> int:
    with session_scope() as s:
        name = company or slug.title()
        c = s.scalar(select(Company).where(Company.ats_slug == slug))
        if c is None:
            c = Company(name=name, normalized_name=name.lower(), ats_type="greenhouse", ats_slug=slug)
            s.add(c)
            s.flush()
        url = f"https://boards.greenhouse.io/{slug}/jobs/{gid}"
        job = Job(company_id=c.id, company_name=c.name, source="greenhouse", source_job_id=f"{slug}:{gid}",
                  source_url=url, apply_url=url, title=title, location_raw="Berlin, Germany", countries=["DE"],
                  description_text="We build LLM agents and RAG pipelines in Python with FastAPI on AWS.",
                  last_verified_at=datetime.now(UTC))
        s.add(job)
        s.flush()
        return job.id


def mock_gh(router: respx.Router, slug: str, gid: int, title: str = "AI Engineer", **kw) -> None:
    router.get(url__regex=rf"^{re.escape(GH)}/{slug}/jobs/{gid}(\?.*)?$").mock(
        return_value=httpx.Response(200, json=gh_payload(gid, title, **kw)))


def run_prepare(job_id: int, llm=None) -> dict:
    ctx = make_ctx("application.prepare", "application", {"job_id": job_id}, llm=llm)
    return prepare_application(ctx, {"job_id": job_id})


def answers_by_label(app: Application) -> dict[str, dict]:
    return {q["label"]: q for q in app.questions}


def test_prepare_greenhouse_end_to_end_and_bank_answers():
    a_id, b_id = make_job("acme", 4001), make_job("betaco", 5001, "Machine Learning Engineer")
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4001)
        mock_gh(router, "betaco", 5001, "Machine Learning Engineer")
        ra, rb = run_prepare(a_id), run_prepare(b_id)
    assert ra["status"] == rb["status"] == "needs_review", (ra, rb)
    assert ra["form_source"] == "greenhouse_api"

    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == a_id))
        assert app.method == "greenhouse" and app.prepared_at is not None
        qs = answers_by_label(app)
        # standard fields straight from the KB, with provenance
        assert qs["First Name"]["answer"] == "Zainab" and qs["Last Name"]["answer"] == "Hashmi"
        assert qs["Email"]["answer"] and qs["Email"]["answer_source"] == "profile"
        assert qs["Email"]["provenance"].startswith("cv:v1 basics.email")
        assert qs["LinkedIn Profile"]["answer"].startswith("https://")
        assert qs["First Name"]["field_ref"]["name"] == "first_name"
        assert qs["LinkedIn Profile"]["field_ref"]["ats_question_id"] == 1001
        # resume = tailored CV document
        resume = qs["Resume/CV"]
        assert resume["answer_source"] == "document" and resume["answer"].endswith(".docx")
        cv = s.get(Document, app.cv_document_id)
        assert cv.kind == "tailored_cv" and cv.application_id == app.id
        # EEO declined; GDPR consent given (required to apply)
        assert qs["Gender"]["answer"] == "Decline To Self Identify" and qs["Gender"]["sensitive"]
        consent = next(q for q in app.questions if q["kind"] == "consent")
        assert consent["answer"] == "Yes"
        # eligibility + salary are never guessed
        wa = qs["Are you legally authorized to work in Germany?"]
        sp = qs["Will you now or in the future require visa sponsorship?"]
        sal = qs["What are your salary expectations?"]
        for q in (wa, sp, sal):
            assert q["needs_user_input"] and q["answer"] in (None, "") and q["sensitive"]
        assert wa["answer_key"] == "work_authorization:DE"
        assert sp["answer_key"] == "requires_sponsorship:DE"
        assert sal["answer_key"] == "salary_expectation:DE:EUR"
        assert app.unresolved_count == 3
        assert app.readiness["ready"] is False
        keys = {i["key"]: i for i in app.readiness["items"]}
        assert not keys["sensitive"]["ok"] and keys["job_open"]["ok"]
        assert keys["contacts"].get("info") is True
        # Optional free text without Claude: left blank, not blocking
        assert not qs["Why do you want to work here?"]["needs_user_input"]

        # ONE HumanRequest per answer key across both applications
        reqs = s.scalars(select(HumanRequest).where(HumanRequest.dedupe_key.like("answer:%"))).all()
        by_key = {}
        for r in reqs:
            by_key.setdefault(r.dedupe_key, []).append(r)
        assert set(by_key) == {"answer:work_authorization:DE", "answer:requires_sponsorship:DE",
                               "answer:salary_expectation:DE:EUR"}
        assert all(len(v) == 1 for v in by_key.values())
        wa_req = by_key["answer:work_authorization:DE"][0]
        assert wa_req.kind == "declaration" and wa_req.answer_target == "bank:work_authorization:DE"
        assert wa_req.options == ["Yes", "No"]
        assert by_key["answer:salary_expectation:DE:EUR"][0].kind == "question"

        # answering once fills both applications and closes the request
        assert apply_bank_answer(s, "work_authorization:DE", "No") == 2
        assert apply_bank_answer(s, "salary_expectation:DE:EUR", "EUR 75,000 per year") == 2
        s.refresh(wa_req)
        assert wa_req.status == "answered"
        for jid in (a_id, b_id):
            other = s.scalar(select(Application).where(Application.job_id == jid))
            q = answers_by_label(other)["Are you legally authorized to work in Germany?"]
            assert q["answer"] == "No" and q["answer_source"] == "answer_bank" and not q["needs_user_input"]
            assert other.unresolved_count == 1  # sponsorship still open

        apply_field_answer(s, app.id, "question_1003", "yes")
        assert answers_by_label(app)["Will you now or in the future require visa sponsorship?"]["answer"] == "Yes"
        assert app.unresolved_count == 0
        with pytest.raises(ValueError):
            apply_field_answer(s, app.id, "question_1002", "Maybe")


def test_rerun_is_noop_and_recent_duplicate_guard():
    j1 = make_job("acme", 4001)
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4001)
        assert run_prepare(j1)["status"] == "needs_review"
        again = run_prepare(j1)
    assert again["status"] == "exists"
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == j1))
        app.status, app.submitted_at = "submitted", datetime.now(UTC) - timedelta(days=10)
    j2 = make_job("acme", 4002, "AI Engineer (LLM Agents)")
    res = run_prepare(j2)
    assert res["status"] == "skipped" and "similar role" in res["reason"]
    with session_scope() as s:
        assert s.scalar(select(Application).where(Application.job_id == j2)) is None


def test_closed_posting_marks_job_expired():
    jid = make_job("acme", 4009)
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=rf"^{re.escape(GH)}/acme/jobs/4009(\?.*)?$").mock(return_value=httpx.Response(404))
        res = run_prepare(jid)
    assert res["status"] == "expired"
    with session_scope() as s:
        job = s.get(Job, jid)
        assert job.is_active is False and job.stage == "expired"
        assert s.scalar(select(Application).where(Application.job_id == jid)) is None


def test_closed_page_text_on_generic_form():
    with session_scope() as s:
        job = Job(company_name="Gamma", source="careers_page", source_job_id="g-1", title="AI Engineer",
                  apply_url="https://gamma.example/careers/ai-engineer",
                  source_url="https://gamma.example/careers/ai-engineer", last_verified_at=datetime.now(UTC))
        s.add(job)
        s.flush()
        jid = job.id
    with respx.mock(assert_all_called=False) as router:
        router.get("https://gamma.example/robots.txt").mock(return_value=httpx.Response(404))
        router.get("https://gamma.example/careers/ai-engineer").mock(return_value=httpx.Response(
            200, text="<html><body><h1>AI Engineer</h1><p>This job is no longer accepting applications.</p>"))
        res = run_prepare(jid)
    assert res["status"] == "expired"


def _letter():
    para = ("At Tidewater Logistics I built and shipped LLM agent workflows in Python, and I want to bring that "
            "production experience to this team's agent platform. ")
    return {"paragraphs": [para * 3, para * 3, "I am based in Karachi, Pakistan and open to relocating."],
            "kb_ids_used": [], "dossier_points_used": []}


@pytest.mark.parametrize(("policy", "required", "llm", "expect_letter"), [
    ("when_allowed", False, True, True),
    ("when_required", False, True, False),
    ("never", False, True, False),
    ("when_allowed", False, False, False),  # no Claude -> skipped with a readiness note, not blocking
])
def test_cover_letter_policy(policy, required, llm, expect_letter):
    with session_scope() as s:
        update_section(s, "automation", {"cover_letter_policy": policy})
    jid = make_job("acme", 4001)
    def no_tailoring(**kw):
        raise RuntimeError("tailoring not exercised here")  # -> deterministic fallback

    fake = FakeLLM({"documents.cover_letter": _letter(), "cv.tailor": no_tailoring,
                    "application.answers": {"answers": []}}) if llm else None
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4001, cover_required=required)
        res = run_prepare(jid, llm=fake)
    assert res["status"] == "needs_review"
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == jid))
        assert (app.cover_letter_document_id is not None) is expect_letter
        cl = answers_by_label(app)["Cover Letter"]
        if expect_letter:
            assert cl["answer_source"] == "document" and cl["provenance"] == f"document:{app.cover_letter_document_id}"
        else:
            assert not cl["answer"] and not cl["needs_user_input"]
        if not llm:
            item = next(i for i in app.readiness["items"] if i["key"] == "cover_letter")
            assert "Claude" in item["detail"] and item["blocking"] is False


def test_required_cover_letter_without_claude_needs_user():
    with session_scope() as s:
        update_section(s, "automation", {"cover_letter_policy": "when_required"})
    jid = make_job("acme", 4001)
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4001, cover_required=True)
        run_prepare(jid)
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == jid))
        assert answers_by_label(app)["Cover Letter"]["needs_user_input"]
        item = next(i for i in app.readiness["items"] if i["key"] == "cover_letter")
        assert item["blocking"] and not item["ok"]


def test_answer_keys_and_helpers():
    class J:
        countries = ["NL"]
        location_raw = "Amsterdam"
        company_name = "Acme AI"
        remote_type = "onsite"
        category = "relocation"
        salary_currency = None
        id = 1
        title = "AI Engineer"

    def f(label, **kw):
        return FormField(id="x", label=label, **kw)

    assert answer_key_for(f("Do you require sponsorship to work in the UK?"), J) == "requires_sponsorship:GB"
    assert answer_key_for(f("Are you eligible to work in the country where this job is located?"), J) \
        == "work_authorization:NL"
    assert answer_key_for(f("Desired salary (EUR)"), J) == "salary_expectation:NL:EUR"
    assert answer_key_for(f("Have you previously worked for Acme AI?"), J) == "previously_employed:acme-ai"
    assert answer_key_for(f("Gender", kind="eeo"), J) == "eeo:gender"
    assert answer_key_for(f("Email"), J) is None
    assert answer_key_for(f("How many years of experience do you have with Kubernetes?"), J) \
        == "years_experience:kubernetes"
    assert match_option("yes", ["Yes, I am", "No, I am not"]) == "Yes, I am"
    assert match_option("Decline to self-identify", ["Male", "I don't wish to answer"]) is None
    assert detect_method("https://jobs.lever.co/acme/123") == "lever"
    assert detect_method("https://www.linkedin.com/jobs/view/1") == "manual"
    assert detect_method("https://acme.wd5.myworkdayjobs.com/x") == "workday"
    form = greenhouse_form(gh_payload(1, "AI Engineer"), "https://x")
    resume = next(f for f in form.fields if f.standard_key == "resume")
    assert resume.type == "file" and resume.field_ref["alternatives"] == ["resume_text"]
    assert form.accepts_cover_letter


def test_greenhouse_hidden_location_inputs_are_not_questions():
    """Latitude/longitude are hidden inputs the location picker fills; asking for them blocked QA on real forms."""
    payload = gh_payload(4200, "AI Engineer")
    payload["location_questions"] = [
        {"label": "Location (City)", "required": True, "fields": [{"name": "location", "type": "input_text"}]},
        {"label": "Latitude", "required": True, "fields": [{"name": "latitude", "type": "input_hidden"}]},
        {"label": "Longitude", "required": True, "fields": [{"name": "longitude", "type": "input_hidden"}]},
    ]
    form = greenhouse_form(payload, "https://boards.greenhouse.io/acme/jobs/4200")
    ids = {f.id for f in form.fields}
    assert "location" in ids and not {"latitude", "longitude"} & ids
    location = next(f for f in form.fields if f.id == "location")
    assert location.field_ref["set_by_widget"] == ["latitude", "longitude"]


def test_same_role_in_another_city_is_recorded_not_prepared_twice():
    title = "Senior ML Engineer (Agentic Search)"
    london, zurich = make_job("acme", 4101, title), make_job("acme", 4102, title)
    with session_scope() as s:
        s.get(Job, london).location_raw, s.get(Job, zurich).location_raw = "London", "Zurich"
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4101, title)
        mock_gh(router, "acme", 4102, title)
        assert run_prepare(london)["status"] == "needs_review"
        res = run_prepare(zurich)
    assert res["status"] == "skipped" and "same role" in res["reason"]
    with session_scope() as s:
        assert s.scalar(select(Application).where(Application.job_id == zurich)) is None
        z, ldn = s.get(Job, zurich), s.get(Job, london)
        assert z.duplicate_of_id == london and z.stage == "duplicate"
        assert any(e.get("location") == "Zurich" for e in ldn.also_seen_on)


def test_listing_that_resolves_to_an_already_prepared_form_is_merged():
    first = make_job("acme", 4301, "AI Engineer")
    url = "https://boards.greenhouse.io/acme/jobs/4301"
    with session_scope() as s:
        c = s.scalar(select(Company).where(Company.ats_slug == "acme"))
        twin = Job(company_id=c.id, company_name=c.name, source="arbeitnow", source_job_id="an:1", source_url=url,
                   apply_url=url, title="AI Engineer - Zurich", location_raw="Zurich", countries=["CH"],
                   description_text="LLM agents.", last_verified_at=datetime.now(UTC))
        s.add(twin)
        s.flush()
        twin_id = twin.id
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4301)
        assert run_prepare(first)["status"] == "needs_review"
        res = run_prepare(twin_id)
    assert res["status"] == "skipped" and "already prepared" in res["reason"]
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Application)) == 1
        assert s.get(Job, twin_id).duplicate_of_id == first


def test_regenerate_rebuilds_documents_and_keeps_your_answers():
    """Dashboard "Regenerate" on a prepared application: "all" rebuilds the CV and cover letter with Claude,
    re-drafts the answers but keeps the ones you typed; "answers" keeps existing documents."""
    jid = make_job("acme", 4101)
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4101)
        assert run_prepare(jid)["status"] == "needs_review"  # no Claude: deterministic CV, no letter
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == jid))
        app_id, cv_v1 = app.id, app.cv_document_id
        assert app.cover_letter_document_id is None
        qs = [dict(q) for q in app.questions]
        for q in qs:
            if q["label"] == "Why do you want to work here?":
                q.update(answer="Your own words.", answer_source="user", needs_user_input=False)
        app.questions = qs

    def no_tailoring(**kw):
        raise RuntimeError("tailoring not exercised here")

    fake = FakeLLM({"documents.cover_letter": _letter(), "cv.tailor": no_tailoring,
                    "application.answers": {"answers": []}})

    def regenerate(what: str) -> dict:
        payload = {"job_id": jid, "application_id": app_id, "regenerate": what}
        return prepare_application(make_ctx("application.prepare", "application", payload, llm=fake), payload)

    # A plain re-run (scheduler, duplicate enqueue) still leaves a prepared application alone.
    assert run_prepare(jid)["status"] == "exists"
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4101)
        assert regenerate("answers")["status"] == "needs_review"
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.cv_document_id == cv_v1  # existing CV kept
        cl_v1 = app.cover_letter_document_id  # the letter that was missing (no Claude before) is written now
        assert cl_v1 is not None
        assert answers_by_label(app)["Why do you want to work here?"]["answer"] == "Your own words."

    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4101)
        res = regenerate("all")
    assert res["status"] == "needs_review"
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.status == "needs_review"
        assert app.cv_document_id != cv_v1 and s.get(Document, cv_v1).status == "superseded"
        assert s.get(Document, app.cv_document_id).version == 2
        assert app.cover_letter_document_id not in (None, cl_v1)
        assert s.get(Document, cl_v1).status == "superseded"
        by_label = answers_by_label(app)
        assert by_label["Why do you want to work here?"]["answer"] == "Your own words."
        assert by_label["Why do you want to work here?"]["answer_source"] == "user"
        assert by_label["Cover Letter"]["provenance"] == f"document:{app.cover_letter_document_id}"


def test_rewriting_the_cover_letter_updates_the_form_answer():
    from app.agents.cv_optimizer import generate_document_task

    jid = make_job("acme", 4201)

    def no_tailoring(**kw):
        raise RuntimeError("tailoring not exercised here")

    fake = FakeLLM({"documents.cover_letter": _letter(), "cv.tailor": no_tailoring,
                    "application.answers": {"answers": []}})
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4201)
        assert run_prepare(jid, llm=fake)["status"] == "needs_review"
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == jid))
        app_id, old_letter = app.id, app.cover_letter_document_id
    payload = {"application_id": app_id, "job_id": jid, "kind": "cover_letter"}
    res = generate_document_task(make_ctx("documents.generate", "cv_optimizer", payload, llm=fake), payload)
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.cover_letter_document_id == res["document_id"] != old_letter
        assert answers_by_label(app)["Cover Letter"]["provenance"] == f"document:{res['document_id']}"


def test_re_preparing_closes_questions_that_no_longer_need_you():
    from app.models.enums import HumanRequestStatus

    jid = make_job("acme", 4301)
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4301)
        assert run_prepare(jid)["status"] == "needs_review"
    with session_scope() as s:
        app = s.scalar(select(Application).where(Application.job_id == jid))
        app_id = app.id
        why = answers_by_label(app)["Why do you want to work here?"]["id"]
        for fid in (why, "gone_from_the_form"):  # e.g. asked while Claude wasn't configured
            s.add(HumanRequest(kind="question", status="open", title=f"Acme: {fid}", entity_type="application",
                               entity_id=app_id, answer_target=f"application:{app_id}:field:{fid}"))
        salary = s.scalar(select(func.count(HumanRequest.id)).where(HumanRequest.status == "open",
                                                                    HumanRequest.answer_target.not_like("application:%")))

    fake = FakeLLM({"documents.cover_letter": _letter(), "application.answers": {"answers": [
        {"field_id": why, "answer": "I build LLM agents in Python, which is the core of this role.",
         "needs_user_input": False, "note": None, "kb_ids_used": [], "confidence": 0.8}]}})
    payload = {"job_id": jid, "application_id": app_id, "regenerate": "answers"}
    with respx.mock(assert_all_called=False) as router:
        mock_gh(router, "acme", 4301)
        assert prepare_application(make_ctx("application.prepare", "application", payload, llm=fake),
                                   payload)["status"] == "needs_review"
    with session_scope() as s:
        mine = s.scalars(select(HumanRequest).where(HumanRequest.answer_target.like(f"application:{app_id}:field:%")))
        assert {hr.status for hr in mine} == {HumanRequestStatus.DISMISSED.value}
        # questions only you can answer (salary, legal) stay open
        assert s.scalar(select(func.count(HumanRequest.id)).where(
            HumanRequest.status == "open", HumanRequest.answer_target.not_like("application:%"))) == salary


def test_greenhouse_company_site_uses_embed_form_and_live_fields_win():
    """Company career pages (…?gh_jid=) are applied to through Greenhouse's embed form; the live form decides
    which fields exist (seen Dec 2026: Country, Location (City) and a consent box the API doesn't list)."""
    from app.agents.application import greenhouse_form_url, merge_greenhouse_forms
    from app.agents.cv_optimizer import JobInfo
    from app.automation.schema import FormSchema

    job = JobInfo(id=1, title="AI Engineer", company_name="MongoDB", source="greenhouse",
                  source_job_id="mongodb:8447081", apply_url="https://www.mongodb.com/careers/job/?gh_jid=8447081")
    assert greenhouse_form_url(job, job.apply_url) == \
        "https://job-boards.greenhouse.io/embed/job_app?for=mongodb&token=8447081"
    board = "https://job-boards.greenhouse.io/anthropic/jobs/5426933008"
    assert greenhouse_form_url(job, board) == board  # already Greenhouse's own page

    api = greenhouse_form(gh_payload(8447081, "AI Engineer"), job.apply_url)
    api.fields.append(FormField(id="gdpr_processing_consent", label="I consent to the processing of my personal data",
                                type="checkbox", required=True, kind="consent", standard_key="privacy_consent",
                                field_ref={"name": "data_compliance[gdpr_processing_consent_given]"}))
    live = FormSchema(url="https://job-boards.greenhouse.io/embed/job_app?for=mongodb&token=8447081",
                      method="greenhouse", fields=[
        FormField(id="first_name", label="First Name", type="text", required=True, standard_key="first_name",
                  field_ref={"css": "#first_name", "control": "text"}),
        FormField(id="country", label="Country", type="select", required=True, standard_key="country",
                  field_ref={"css": "#country", "control": "combobox"}),
        FormField(id="candidate-location", label="Location (City)", type="select", required=True,
                  standard_key="location", field_ref={"css": "#candidate-location", "control": "combobox"}),
        FormField(id="question_1002", label="Are you legally authorized to work in Germany?", type="select",
                  required=False, field_ref={"css": "#question_1002", "control": "combobox"}),
        FormField(id="gdpr_demographic_data_consent_given_1", label="By checking this box, I consent", type="checkbox",
                  required=True, field_ref={"css": "#gdpr_demographic_data_consent_given_1", "control": "checkbox"}),
    ])
    merged = {f.id: f for f in merge_greenhouse_forms(api, live).fields}
    # live-only required fields are asked; API details enrich the shared question; live locators win
    assert {"country", "candidate-location", "gdpr_demographic_data_consent_given_1"} <= set(merged)
    q = merged["question_1002"]
    assert q.required and q.options == ["Yes", "No"] and q.field_ref["css"] == "#question_1002"
    assert q.field_ref["ats_question_id"] == 1002
    assert merged["first_name"].field_ref["css"] == "#first_name"
    # the API's legacy-named consent isn't on today's form: left out instead of failing at submission
    assert "gdpr_processing_consent" not in merged
    # custom questions the browser didn't map are kept (the pre-submit check catches them)
    assert "question_1003" in merged and "question_1004" in merged


def test_required_privacy_acknowledgement_is_confirmed_and_smartrecruiters_is_manual():
    """A real form (Dec 2026): a required "Please review our Privacy Notice" box whose only option is "Confirm".
    SmartRecruiters: its pages turn automated browsers away, so Atlas Apply prepares documents but never opens them."""
    from app.agents.application import CONSENT_YES_RE, get_form_schema
    from app.agents.cv_optimizer import JobInfo

    assert CONSENT_YES_RE.search("Confirm") and CONSENT_YES_RE.search("I have read the Privacy Notice")
    assert not CONSENT_YES_RE.search("I do not consent") and not CONSENT_YES_RE.search("No")
    job = JobInfo(id=1, title="AI Engineer", company_name="Delivery Hero", source="smartrecruiters")
    schema, source, notes = get_form_schema(job, "smartrecruiters", "https://jobs.smartrecruiters.com/DeliveryHero/1")
    assert source == "standard_fallback" and any("blocks automated browsers" in n for n in notes)
    assert {"first_name", "email", "resume"} <= {f.standard_key for f in schema.fields}
