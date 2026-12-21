"""End-to-end submission against the LOCAL mock ATS through the ``application.submit`` handler."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.automation.forms import extract_form
from app.models import Application, AuditLog, Correspondence, HumanRequest, Notification
from app.orchestrator.errors import DeferTask
from tests.automation.conftest import CV_NAME, PROFILE_ANSWERS, answers_for, make_application
from tests.conftest import make_ctx

pytestmark = pytest.mark.browser

GH_CUSTOM = {"Why do you want to join": "I build production LLM systems and Acme's agent platform fits that.",
             "Which of these areas": ["LLM applications", "Data engineering"]}
LEVER_CUSTOM = {"Why are you interested": "Applied AI at scale.", "Which tools": ["Anthropic API", "LangChain"]}
ASHBY_CUSTOM = {"Why do you want to work": "Evaluation-driven LLM engineering.", "Which areas": ["Agents"],
                "Have you built LLM evaluation": ["No"]}


def _run(app_id: int) -> dict:
    from app.agents.submission import submit

    ctx = make_ctx("application.submit", "application", {"application_id": app_id})
    return submit(ctx, {"application_id": app_id})


def _prepare(db, ats, path: str, method: str, custom: dict, **kw) -> int:
    url = ats.url(path)
    schema = extract_form(url, method)
    return make_application(db, url=url, method=method, questions=answers_for(schema, PROFILE_ANSWERS, custom), **kw)


def _app(db, app_id: int) -> Application:
    db.expire_all()
    return db.get(Application, app_id)


def test_greenhouse_submission_with_evidence(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345", "greenhouse", GH_CUSTOM, with_cover_letter=True)
    out = _run(app_id)
    assert out["status"] == "submitted", out
    sub = ats.submissions[-1]
    assert sub["accepted"] and sub["ats"] == "greenhouse"
    f = sub["fields"]
    assert f["first_name"] == "Zainab" and f["last_name"] == "Hashmi" and f["email"] == "zainab@example.com"
    assert f["country"] == "Pakistan" and f["question_30003"] == "No" and f["question_30004"] == "Yes"
    assert f["question_30001"].endswith("zainab-hashmi") and f["gdpr_consent"] == "1"
    assert f["question_30006[]"] == ["LLM applications", "Data engineering"]
    assert f["gender"] == "Decline to self-identify"
    assert sub["files"]["resume"]["filename"] == CV_NAME and sub["files"]["resume"]["size"] > 100
    assert sub["files"]["cover_letter"]["filename"].startswith("Zainab_Hashmi_Cover_Letter")

    app = _app(db, app_id)
    ev = app.submission_evidence
    assert app.status == "submitted" and app.submitted_at is not None and app.submission_attempts == 1
    assert ev["type"] == "confirmation_page" and "thank you for applying" in ev["text"].lower()
    assert ev["url"].endswith("/confirmation") and ev["detected_at"]
    from app.config import get_settings

    data_dir = Path(get_settings().data_dir)
    assert (data_dir / ev["screenshot_path"]).stat().st_size > 1000
    assert "Thank you for applying" in (data_dir / ev["html_path"]).read_text()
    assert app.next_follow_up_at is not None and app.next_follow_up_at > datetime.now(UTC)
    corr = db.scalar(select(Correspondence).where(Correspondence.application_id == app_id))
    assert corr.direction == "outbound" and "Application submitted" in corr.subject
    assert db.scalar(select(AuditLog).where(AuditLog.action == "application.submitted", AuditLog.entity_id == app_id))
    note = db.scalar(select(Notification).where(Notification.kind == "application_submitted"))
    assert note.severity == "important"


def test_lever_slow_confirmation(db, ats, live_submit):
    app_id = _prepare(db, ats, "/lever/acme/abc-123/apply?variant=slow", "lever", LEVER_CUSTOM)
    assert _run(app_id)["status"] == "submitted"
    f = ats.submissions[-1]["fields"]
    card = "cards[11111111-2222-3333-4444-555555555555]"
    assert f["name"] == "Zainab Hashmi" and f["urls[LinkedIn]"].startswith("https://www.linkedin.com")
    assert f[f"{card}[field0]"] == "No" and f[f"{card}[field2]"] == "7+"
    assert sorted(f[f"{card}[field3]"]) == ["Anthropic API", "LangChain"]
    assert f["consent[store]"] == "1" and ats.submissions[-1]["files"]["resume"]["filename"] == CV_NAME
    assert "Application submitted" in _app(db, app_id).submission_evidence["text"]


def test_ashby_spa_confirmation_without_url_change(db, ats, live_submit):
    app_id = _prepare(db, ats, "/ashby/acme/9f8e/application", "ashby", ASHBY_CUSTOM)
    assert _run(app_id)["status"] == "submitted"
    f = ats.submissions[-1]["fields"]
    assert f["_systemfield_name"] == "Zainab Hashmi" and f["a1b2c3d4-sponsor"] == "Yes"
    assert f["a1b2c3d4-location"] == "Karachi, Pakistan" and f["a1b2c3d4-start"] == "2027-02-01"
    assert f["a1b2c3d4-source"] == "Company website" and f["a1b2c3d4-areas"] == "Agents"
    # two checkbox groups whose boxes are both named "Yes"/"No": each answer lands in its own question
    assert f["reloc-path"] == "Yes" and f["evals-path"] == "No"
    ev = _app(db, app_id).submission_evidence
    assert ev["matched"].startswith("text:") and ev["url"].endswith("/application")


def test_ashby_waits_for_cv_upload_before_clicking_submit(db, ats, live_submit):
    # Seen Dec 2026: Atlas Apply clicked while the CV still showed a spinner; Ashby ignored the click.
    app_id = _prepare(db, ats, "/ashby/acme/9f8e/application?variant=slow_upload", "ashby", ASHBY_CUSTOM)
    assert _run(app_id)["status"] == "submitted"
    assert ats.submissions[-1]["files"]["_systemfield_resume"]["filename"] == CV_NAME


def test_ashby_unanswered_required_yes_no_stops_before_submit(db, ats, live_submit):
    # Seen Dec 2026: the Yes/No questions were never extracted, so nothing answered them and Atlas Apply clicked
    # anyway. Even when a question is missing from the prepared answers, the pre-submit check must catch it.
    url = ats.url("/ashby/acme/9f8e/application")
    questions = [q for q in answers_for(extract_form(url, "ashby"), PROFILE_ANSWERS, ASHBY_CUSTOM)
                 if q.get("standard_key") != "requires_sponsorship"]
    app_id = make_application(db, url=url, method="ashby", questions=questions)
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "unfilled", out
    assert ats.requests == []  # nothing was sent
    app = _app(db, app_id)
    assert "visa sponsorship" in app.last_error
    assert "Regenerate" in app.status_reason and "Nothing was submitted" in app.status_reason


def test_embedded_greenhouse_iframe(db, ats, live_submit):
    app_id = _prepare(db, ats, "/careers/acme", "generic_form", {})
    assert _run(app_id)["status"] == "submitted"
    sub = ats.submissions[-1]
    assert sub["ats"] == "greenhouse_embed" and sub["fields"]["job_application[answers_attributes][0][boolean_value]"] == "1"


def test_captcha_challenge_needs_human(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=captcha", "greenhouse", GH_CUSTOM)
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "captcha"
    assert ats.requests == []  # the challenge blocked submission; Atlas Apply did not try to solve it
    app = _app(db, app_id)
    assert app.status == "needs_human" and not app.submission_evidence and app.submitted_at is None
    hr = db.scalar(select(HumanRequest).where(HumanRequest.entity_type == "application", HumanRequest.entity_id == app_id))
    assert hr.kind == "verification" and "CAPTCHA" in hr.title and hr.status == "open"
    assert db.scalar(select(Notification).where(Notification.kind == "application_needs_human")).severity == "urgent"


def test_server_validation_error_fails_with_field_errors(db, ats, live_submit):
    app_id = _prepare(db, ats, "/lever/acme/abc-123/apply?variant=validation", "lever", LEVER_CUSTOM)
    out = _run(app_id)
    assert out["status"] == "failed", out
    app = _app(db, app_id)
    assert app.status == "failed" and "valid phone number" in app.last_error.lower()
    assert not app.submission_evidence


def test_verification_code_step_needs_human(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=mfa", "greenhouse", GH_CUSTOM)
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "verification"


def test_uncertain_outcome_never_reports_submitted(db, ats, live_submit, monkeypatch):
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "OUTCOME_TIMEOUT_S", 3.0)
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=uncertain", "greenhouse", GH_CUSTOM)
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "uncertain"
    app = _app(db, app_id)
    assert app.status == "needs_human" and "verify" in app.status_reason.lower() and not app.submission_evidence


def test_dry_run_fills_but_never_submits(db, ats):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345", "greenhouse", GH_CUSTOM)
    out = _run(app_id)
    assert out["status"] == "dry_run" and out["errors"] == [], out
    assert ats.requests == [] and ats.submissions == []
    app = _app(db, app_id)
    assert app.status == "needs_human" and "dry run" in app.status_reason.lower()
    assert out["screenshots"] and CV_NAME in out["uploaded"]


def test_unapproved_application_is_never_submitted(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345", "greenhouse", GH_CUSTOM, status="needs_review")
    assert _run(app_id) == {"skipped": "needs_review"}
    assert ats.requests == [] and _app(db, app_id).status == "needs_review"


def test_missing_required_answer_blocks_submission(db, ats, live_submit):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345", "greenhouse", {})  # no "why Acme" answer
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "unfilled"
    assert any("Why do you want to join Acme" in e for e in out["errors"])
    assert ats.requests == []


def test_assisted_mode_waits_for_user_click(db, ats, live_submit, monkeypatch):
    import app.automation.submit as submit_mod
    from app.automation.submit import submit_application
    from app.core.settings_store import update_section

    monkeypatch.setattr(submit_mod, "ASSISTED_WAIT_S", 40.0)
    update_section(db, "automation", {"submission_mode": "assisted"})
    db.commit()
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345?variant=autoclick", "greenhouse", GH_CUSTOM)
    calls = []
    result = submit_application(app_id, headless=True, on_human_needed=lambda *a: calls.append(a))
    assert result.status == "submitted" and result.mode == "assisted" and not result.submit_clicked
    assert calls and calls[0][0] == "assisted"


def test_manual_method_and_daily_cap(db, ats, live_submit, monkeypatch):
    manual_id = make_application(db, url="https://example.com/careers/42", method="manual", questions=[])
    out = _run(manual_id)
    assert out == {"status": "needs_human", "reason": "manual"}
    hr = db.scalar(select(HumanRequest).where(HumanRequest.entity_type == "application", HumanRequest.entity_id == manual_id))
    assert hr.title.startswith("Apply manually via link") and "https://example.com/careers/42" in hr.prompt

    from app.core.settings_store import update_section

    update_section(db, "automation", {"max_submissions_per_day": 1})
    other = make_application(db, url="https://example.com/x", method="manual", questions=[], company="Beta")
    row = db.get(Application, other)
    row.status, row.submitted_at = "submitted", datetime.now(UTC)
    capped = make_application(db, url=ats.url("/generic/apply"), method="generic_form", questions=[], company="Gamma")
    db.commit()
    with pytest.raises(DeferTask):
        _run(capped)
    assert _app(db, capped).status == "approved" and ats.requests == []

    # "Open prefilled form" is the user submitting themselves: the cap on automatic submissions doesn't hold it back
    calls = []

    def _stub(app_id, **kw):  # noqa: ANN001, ANN003, ANN202
        calls.append(kw.get("mode"))
        raise DeferTask(datetime.now(UTC), "stub: stop before opening a browser")

    monkeypatch.setattr("app.automation.submit.submit_application", _stub)
    from app.agents.submission import submit

    payload = {"application_id": capped, "assisted": True}
    try:  # (this page then fails Atlas Apply's form-page check, which is fine: the cap let it through)
        submit(make_ctx("application.submit", "application", payload), payload)
    except DeferTask as exc:
        assert "cap" not in exc.reason, exc.reason
    assert calls in ([], ["assisted"])


def test_bot_protection_page_goes_to_the_user_without_retry(db, ats, live_submit):
    """A block page ("Access is temporarily restricted") is reported as such — not as a missing form — and the
    application isn't retried: Atlas Apply never works around bot protection."""
    schema = extract_form(ats.url("/generic/apply"), "generic_form")
    app_id = make_application(db, url=ats.url("/blocked/Acme/744000165671309"), method="generic_form",
                              questions=answers_for(schema, PROFILE_ANSWERS, {}))
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "blocked", out
    assert ats.requests == ["GET blocked Acme/744000165671309"]  # one look, no retries
    app = _app(db, app_id)
    assert app.status == "needs_human" and "bot protection" in app.status_reason
    assert "Access is temporarily restricted" in app.status_reason and "Nothing was submitted" in app.status_reason
    hr = db.scalar(select(HumanRequest).where(HumanRequest.entity_type == "application", HumanRequest.entity_id == app_id))
    assert "blocks automated browsers" in hr.title


def test_block_page_after_clicking_submit_is_not_a_submission(db, ats, live_submit):
    app_id = _prepare(db, ats, "/generic/apply?variant=blocked", "generic_form",
                      {"Are you willing to relocate": "Yes"})
    out = _run(app_id)
    assert out["status"] == "needs_human" and out["reason"] == "blocked", out
    assert ats.requests == ["POST generic blocked"]
    app = _app(db, app_id)
    assert not app.submission_evidence and app.submitted_at is None
    assert "most likely did not go through" in app.status_reason


def test_cookie_wall_is_declined_before_filling(db, ats, live_submit):
    app_id = _prepare(db, ats, "/generic/apply?variant=cookies", "generic_form", {"Are you willing to relocate": "Yes"})
    out = _run(app_id)
    assert out["status"] == "submitted", out
    f = ats.submissions[-1]["fields"]
    assert f["cookie_choice"] == "rejected"  # optional cookies declined, never accepted
    assert f["fullname"] == "Zainab Hashmi" and f["relocate"] == "Yes"


def test_smartrecruiters_is_not_opened_in_the_browser(db, live_submit, monkeypatch):
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "submit_application", lambda *a, **k: pytest.fail("browser must not open"))
    app_id = make_application(db, url="https://jobs.smartrecruiters.com/Acme/744000165671309", method="smartrecruiters",
                              questions=[])
    assert _run(app_id) == {"status": "needs_human", "reason": "blocked"}
    app = _app(db, app_id)
    assert "SmartRecruiters blocks automated browsers" in app.status_reason and "apply via the link" in app.status_reason


def test_workday_without_session_asks_to_sign_in(db, live_submit):
    app_id = make_application(db, url="https://acme.wd1.myworkdayjobs.com/External/job/R1", method="workday",
                              questions=[])
    assert _run(app_id)["reason"] == "sign_in"
    hr = db.scalar(select(HumanRequest).where(HumanRequest.entity_type == "application", HumanRequest.entity_id == app_id))
    assert hr.dedupe_key == "signin:acme.wd1.myworkdayjobs.com" and "Sign in once" in hr.title



def test_stale_posting_is_reverified_before_submitting(db, monkeypatch) -> None:
    """A posting not checked for >24 h is re-verified live; a closed one goes to the user and is not submitted."""
    from datetime import timedelta

    from app.agents import submission
    from app.db import session_scope
    from app.models import Job

    app_id = make_application(db, url="https://jobs.example.com/apply/7", method="greenhouse", questions=[])
    app = db.get(Application, app_id)
    db.get(Job, app.job_id).last_verified_at = datetime.now(UTC) - timedelta(days=3)
    db.commit()
    calls: list[int] = []

    def fake_verify(job_id: int) -> dict:
        calls.append(job_id)
        with session_scope() as s:
            s.get(Job, job_id).is_active = False
        return {"status": "closed"}

    monkeypatch.setattr("app.agents.discovery.verify_job", fake_verify)
    out = submission.submit(make_ctx("application.submit", "application", {"application_id": app_id}),
                            {"application_id": app_id})
    assert calls == [app.job_id]
    assert out == {"status": "needs_human", "reason": "job_closed"}


def test_listing_page_or_newsletter_form_is_never_submitted(db) -> None:
    from app.agents import submission

    email_only = [{"id": "emailAddress", "label": "Email address", "type": "email", "standard_key": "email",
                   "answer": "candidate@example.com", "answer_source": "profile"}]
    for url, method in (("https://www.arbeitnow.com/jobs/companies/acme/ai-engineer-1", "generic_form"),
                        ("https://acme.example.com/careers/ai-engineer", "generic_form")):
        app_id = make_application(db, url=url, method=method, questions=email_only, company=f"Co {url[-6:]}")
        out = submission.submit(make_ctx("application.submit", "application", {"application_id": app_id}),
                                {"application_id": app_id})
        assert out == {"status": "needs_human", "reason": "not_an_application_form"}
        db.expire_all()
        assert db.get(Application, app_id).status == "needs_human"


def test_browser_refuses_navigation_to_local_addresses(ats, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the SSRF guard on, the automation browser can't open this computer, even via a redirect."""
    from app.automation.browser import BrowserSession
    from app.config import reset_settings_cache

    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "false")
    reset_settings_cache()
    with BrowserSession(persistent=False, headless=True) as bs, pytest.raises(Exception, match="ERR_BLOCKED_BY_CLIENT"):
        bs.page.goto(ats.url("/greenhouse/job"))
