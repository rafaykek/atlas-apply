"""Application agent — submission step (``application.submit``).

Approval gate in code: the handler re-reads the application and only acts on ``status == approved``.
Order of checks: approved → job still active → daily submission cap (DeferTask) → method
(manual / email / Workday-without-session ⇒ needs_human + HumanRequest) → ``submitting`` →
``app.automation.submit.submit_application`` → status/evidence/follow-up/notifications.

``submitted`` is only recorded with confirmation evidence. An interrupted previous attempt (status still
``submitting``) is never blindly re-submitted: it becomes ``needs_human`` ("verify whether it went
through") to avoid duplicate applications.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.automation.adapters import get_adapter
from app.automation.timeutil import add_business_days, next_utc_midnight, start_of_utc_day
from app.core.activity import audit, notify
from app.core.settings_store import AutomationPrefs, get_section
from app.models import (
    Application,
    ApplicationStatus,
    Correspondence,
    HumanRequest,
    HumanRequestKind,
    HumanRequestStatus,
    Severity,
    SubmissionMethod,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, RetryableError
from app.orchestrator.registry import task

ACTOR = "agent:application"

HUMAN_TITLES = {
    "captcha": "Complete the CAPTCHA to submit your {company} application",
    "verification": "Verify your email / code to finish the {company} application",
    "uncertain": "Please verify whether your {company} application went through",
    "sign_in": "Sign in once to {host} so Atlas Apply can apply",
    "unfilled": "Finish the {company} application form",
    "no_form": "Application form not found for {company}",
    "assisted": "Review and submit the {company} application in the browser window",
    "assisted_timeout": "Submit the {company} application (assisted mode timed out)",
    "browser_closed": "Check the {company} application (browser closed before confirmation)",
    "no_display": "Apply to {company} manually (no display for assisted mode)",
    "no_submit_button": "Submit the {company} application manually",
    "interrupted": "Verify whether your {company} application was submitted",
    "manual": "Apply manually via link: {title} at {company}",
    "email": "Apply by email: {title} at {company}",
    "blocked": "Apply to {company} yourself (the portal blocks automated browsers)",
    "handoff_cancelled": "The {company} application is waiting (you cancelled the hand-off)",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _company(app: Application) -> str:
    job = app.job
    return job.company.name if job.company is not None else job.company_name


def _human_request(db: Session, app: Application, reason: str, prompt: str, *,
                   kind: HumanRequestKind = HumanRequestKind.VERIFICATION, host: str = "",
                   dedupe_key: str | None = None) -> HumanRequest:
    key = dedupe_key or f"submit:{app.id}:{reason}"
    existing = db.scalar(select(HumanRequest).where(HumanRequest.dedupe_key == key,
                                                    HumanRequest.status == HumanRequestStatus.OPEN.value))
    title = HUMAN_TITLES.get(reason, "Action needed for your {company} application").format(
        company=_company(app), title=app.job.title, host=host or "the portal")
    if existing is not None:
        existing.prompt = prompt
        return existing
    hr = HumanRequest(kind=kind.value, title=title[:300], prompt=prompt, entity_type="application", entity_id=app.id,
                      answer_target=f"application:{app.id}:submission", dedupe_key=key, remember_answer=False)
    db.add(hr)
    db.flush()
    return hr


def _resolve_requests(db: Session, app_id: int, note: str) -> None:
    for hr in db.scalars(select(HumanRequest).where(HumanRequest.dedupe_key.like(f"submit:{app_id}:%"),
                                                    HumanRequest.status == HumanRequestStatus.OPEN.value)):
        hr.status = HumanRequestStatus.ANSWERED.value
        hr.answer = note
        hr.answered_at = _now()


def _needs_human(db: Session, app: Application, reason: str, message: str, *, errors: list[str] | None = None,
                 kind: HumanRequestKind = HumanRequestKind.VERIFICATION, host: str = "",
                 dedupe_key: str | None = None, screenshots: list[str] | None = None) -> None:
    app.status = ApplicationStatus.NEEDS_HUMAN.value
    app.status_reason = message[:2000]
    app.last_error = "; ".join(errors)[:4000] if errors else None
    link = app.apply_url or app.job.apply_url or ""
    prompt = message + (f"\n\nApplication link: {link}" if link else "")
    if errors:
        prompt += "\n\nDetails:\n" + "\n".join(f"- {e}" for e in errors[:10])
    if screenshots:
        prompt += "\n\nScreenshot: " + screenshots[-1]
    _human_request(db, app, reason, prompt, kind=kind, host=host, dedupe_key=dedupe_key)
    notify("application_needs_human", HUMAN_TITLES.get(reason, "Action needed: {company} application").format(
               company=_company(app), title=app.job.title, host=host or "the portal"),
           message[:1000], severity=Severity.URGENT, entity_type="application", entity_id=app.id,
           action_url=f"/applications/{app.id}", dedupe_key=f"needs_human:{app.id}:{reason}", db=db)
    audit(ACTOR, "application.needs_human", "application", app.id, {"reason": reason, "errors": errors or []}, db=db)


def _session_ready(db: Session, url: str) -> bool:
    host = urlparse(url).hostname or ""
    return db.scalar(select(HumanRequest.id).where(HumanRequest.dedupe_key == f"signin:{host}",
                                                   HumanRequest.status == HumanRequestStatus.ANSWERED.value)) is not None


def submitted_today(db: Session, now: datetime) -> int:
    return int(db.scalar(select(func.count(Application.id)).where(Application.submitted_at >= start_of_utc_day(now)))
               or 0)


def _not_an_application_target(method: str, url: str | None, questions: list | None) -> bool:
    """Defence in depth: never submit to an aggregator listing, or to a generic form that isn't an application."""
    from app.agents.application import looks_like_application_form
    from app.automation.schema import FormField, FormSchema
    from app.sources.apply_links import is_listing_only

    if is_listing_only(url):
        return True
    if method != SubmissionMethod.GENERIC_FORM.value:
        return False
    fields = []
    for q in questions or []:
        try:
            fields.append(FormField.model_validate(q))
        except Exception:  # noqa: BLE001 - malformed rows simply don't count
            continue
    return not looks_like_application_form(FormSchema(url=url or "", method=method, fields=fields))


REVERIFY_AFTER = timedelta(hours=24)


def _reverify_posting(ctx: TaskContext, app_id: int, now: datetime) -> None:
    """Approval can come days after preparation: re-check the posting is still live before a real submission.
    A closed posting is marked inactive by ``verify_job`` and the status check below routes it to the user.
    Liveness failures (network) never block submission — the stored state is used instead."""
    with ctx.session() as s:
        app = s.get(Application, app_id)
        if app is None or app.status != ApplicationStatus.APPROVED.value or not app.job.is_active:
            return
        last = app.job.last_verified_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if last is not None and now - last < REVERIFY_AFTER:
            return
        job_id = app.job_id
    try:
        from app.agents.discovery import verify_job

        result = verify_job(job_id)
        ctx.log(f"Re-verified posting before submitting: {result.get('status')}", entity_type="application",
                entity_id=app_id)
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Could not re-verify the posting ({type(exc).__name__}); using stored status", level="warn",
                entity_type="application", entity_id=app_id)


@task(kinds.APPLICATION_SUBMIT, agent="application", concurrency=1, timeout_s=1800, max_attempts=2)
def submit(ctx: TaskContext, payload: dict) -> dict[str, Any]:
    """Submit an approved application through the browser (evidence-backed)."""
    from app.automation.submit import submit_application

    app_id = int(payload["application_id"])
    now = _now()
    _reverify_posting(ctx, app_id, now)
    with ctx.session() as s:
        app = s.get(Application, app_id)
        if app is None:
            ctx.log(f"Application {app_id} no longer exists — nothing to submit", level="warn")
            return {"skipped": "missing"}
        company, title = _company(app), app.job.title
        if app.status == ApplicationStatus.SUBMITTING.value:
            _needs_human(s, app, "interrupted",
                         "A previous submission attempt was interrupted before its outcome was recorded. Atlas Apply will "
                         "not re-submit automatically (to avoid a duplicate application): check the portal or your "
                         "inbox, then mark it submitted or retry.")
            ctx.log(f"Interrupted submission for {company} needs verification", level="warn",
                    entity_type="application", entity_id=app_id)
            return {"status": "needs_human", "reason": "interrupted"}
        if app.status != ApplicationStatus.APPROVED.value:
            ctx.log(f"Not submitting {title} at {company}: status is '{app.status}', not approved",
                    level="warn", entity_type="application", entity_id=app_id)
            return {"skipped": app.status}
        if not app.job.is_active:
            _needs_human(s, app, "job_closed",
                         f"The {title} posting at {company} is no longer active. Verify the listing, then retry or "
                         "discard the application.", kind=HumanRequestKind.DECISION)
            return {"status": "needs_human", "reason": "job_closed"}
        prefs = get_section(s, "automation", AutomationPrefs)
        # The cap paces automatic submissions. "Open prefilled form" is the user submitting themselves, now.
        if not payload.get("assisted") and submitted_today(s, now) >= prefs.max_submissions_per_day:
            raise DeferTask(next_utc_midnight(now) + timedelta(minutes=random.randint(0, 30)),
                            f"daily submission cap ({prefs.max_submissions_per_day}) reached")
        url = app.apply_url or app.job.apply_url
        method = app.method or SubmissionMethod.GENERIC_FORM.value
        if method in (SubmissionMethod.MANUAL.value, SubmissionMethod.EMAIL.value) or not url:
            reason = "email" if method == SubmissionMethod.EMAIL.value else "manual"
            msg = (f"Atlas Apply cannot submit this application automatically ({'apply by email' if reason == 'email' else 'no supported online form'}). "
                   "Your documents are ready: apply via the link, then use “Mark submitted”.")
            _needs_human(s, app, reason, msg)
            ctx.log(f"{company}: manual application required ({method})", level="warn", entity_type="application",
                    entity_id=app_id)
            return {"status": "needs_human", "reason": reason}
        if _not_an_application_target(method, url, app.questions):
            msg = (f"The saved application page for {title} at {company} is a job-board listing or a form that "
                   "doesn't look like a job application (no CV upload or name fields). Atlas Apply won't submit it. "
                   "Re-prepare the application (Regenerate) or apply via the link, then use “Mark submitted”.")
            _needs_human(s, app, "not_an_application_form", msg)
            ctx.log(f"{company}: refused to submit to a non-application page ({url})", level="warn",
                    entity_type="application", entity_id=app_id)
            return {"status": "needs_human", "reason": "not_an_application_form"}
        blocked_by = get_adapter(method, url).automation_blocked
        if blocked_by:
            _needs_human(s, app, "blocked",
                         f"{blocked_by}, so Atlas Apply doesn't open this form (it never works around bot protection). "
                         f"Your documents for {title} at {company} are ready: apply via the link, then use "
                         "“Mark submitted”. Nothing was submitted.")
            ctx.log(f"{company}: {blocked_by} — manual application required", level="warn",
                    entity_type="application", entity_id=app_id)
            return {"status": "needs_human", "reason": "blocked"}
        if method == SubmissionMethod.WORKDAY.value and not _session_ready(s, url):
            host = urlparse(url).hostname or ""
            _needs_human(s, app, "sign_in",
                         f"{host} (Workday) needs a candidate account. Sign in once on this machine with "
                         f"`python -m app.automation.browser login {url}` and answer this request with “done”; "
                         "Atlas Apply then fills the form in assisted mode for you to submit.",
                         host=host, dedupe_key=f"signin:{host}")
            return {"status": "needs_human", "reason": "sign_in"}
        app.status = ApplicationStatus.SUBMITTING.value
        app.submission_attempts = (app.submission_attempts or 0) + 1
        app.status_reason = None
        via = get_adapter(method, url).label

    ctx.log(f"Submitting application to {company} via {via}", entity_type="application", entity_id=app_id)

    def on_human(reason: str, message: str, screenshots: list[str]) -> None:
        with ctx.session() as s2:
            a = s2.get(Application, app_id)
            if a is not None:
                _human_request(s2, a, reason, message + (f"\n\nScreenshot: {screenshots[-1]}" if screenshots else ""))
                notify("application_needs_human", HUMAN_TITLES.get(reason, "Action needed").format(
                    company=company, title=title, host=""), message[:1000], severity=Severity.URGENT,
                    entity_type="application", entity_id=app_id, action_url=f"/applications/{app_id}",
                    dedupe_key=f"needs_human:{app_id}:{reason}", db=s2)
        ctx.log(f"Waiting for you: {message[:160]}", level="warn",
                entity_type="application", entity_id=app_id)

    from app.automation.handoff import DbHandoffBridge

    bridge = DbHandoffBridge(app_id, ctx.task_id)
    try:
        result = submit_application(app_id, on_human_needed=on_human, bridge=bridge,
                                    mode="assisted" if payload.get("assisted") else None)
    except DeferTask:
        _restore(ctx, app_id, ApplicationStatus.APPROVED, undo_attempt=True)
        raise
    except Exception as exc:  # unexpected crash before an outcome: nothing confirmed
        if ctx.attempt < 2:
            _restore(ctx, app_id, ApplicationStatus.APPROVED, error=f"{type(exc).__name__}: {exc}")
            raise RetryableError(f"submission crashed: {exc}") from exc
        _restore(ctx, app_id, ApplicationStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
        raise
    return _apply_result(ctx, app_id, result, company=company, title=title, via=via)


def _restore(ctx: TaskContext, app_id: int, status: ApplicationStatus, *, error: str | None = None,
             undo_attempt: bool = False) -> None:
    with ctx.session() as s:
        app = s.get(Application, app_id)
        if app is None or app.status != ApplicationStatus.SUBMITTING.value:
            return
        app.status = status.value
        if error:
            app.last_error = error[:4000]
        if undo_attempt:
            app.submission_attempts = max(0, (app.submission_attempts or 1) - 1)


def _apply_result(ctx: TaskContext, app_id: int, result: Any, *, company: str, title: str, via: str) -> dict[str, Any]:
    now = _now()
    summary = {"status": result.status, "reason": result.reason, "errors": result.errors,
               "screenshots": result.screenshots, "uploaded": result.uploaded, "mode": result.mode}
    with ctx.session() as s:
        app = s.get(Application, app_id)
        assert app is not None
        if result.status == "submitted" and result.evidence:
            prefs = get_section(s, "automation", AutomationPrefs)
            app.status = ApplicationStatus.SUBMITTED.value
            app.submitted_at = now
            app.submission_evidence = dict(result.evidence)
            app.last_error = None
            app.status_reason = None
            days = prefs.follow_up_business_days[0] if prefs.follow_up_business_days else 5
            app.next_follow_up_at = add_business_days(now, days)
            s.add(Correspondence(
                direction="outbound", channel="other", company_id=app.company_id, application_id=app.id,
                to_address=(result.evidence.get("url") or "")[:1000] or None,
                subject=f"Application submitted: {title} at {company}",
                body_text=(f"Submitted via {via} ({result.mode} mode). Uploaded: {', '.join(result.uploaded) or 'none'}.\n"
                           f"Confirmation: {result.evidence.get('text', '')[:500]}"),
                occurred_at=now, classification="other",
                meta={"kind": "application_submission", "evidence": dict(result.evidence)},
            ))
            _resolve_requests(s, app.id, "Submission confirmed automatically")
            audit(ACTOR, "application.submitted", "application", app.id, {"evidence": dict(result.evidence),
                                                                            "method": app.method}, db=s)
            notify("application_submitted", f"Applied: {title} at {company}",
                   f"Confirmation captured: {result.evidence.get('text', '')[:300]}", severity=Severity.IMPORTANT,
                   entity_type="application", entity_id=app.id, action_url=f"/applications/{app.id}",
                   dedupe_key=f"submitted:{app.id}", db=s)
        elif result.status == "dry_run":
            app.status = ApplicationStatus.NEEDS_HUMAN.value
            app.status_reason = result.message[:2000]
            app.last_error = "; ".join(result.errors)[:4000] if result.errors else None
            notify("application_dry_run", f"Dry run: {title} at {company} filled, not submitted", result.message,
                   severity=Severity.INFO, entity_type="application", entity_id=app.id,
                   action_url=f"/applications/{app.id}", db=s)
            audit(ACTOR, "application.dry_run", "application", app.id, summary, db=s)
        elif result.status == "failed" and result.retryable and not result.submit_clicked and ctx.attempt < 2:
            app.status = ApplicationStatus.APPROVED.value
            app.last_error = "; ".join(result.errors)[:4000]
        elif result.status == "failed":
            app.status = ApplicationStatus.FAILED.value
            app.last_error = "; ".join(result.errors or [result.message])[:4000]
            app.status_reason = result.message[:2000] or None
            notify("application_failed", f"Submission failed: {title} at {company}",
                   (result.message + "\n" + "\n".join(result.errors[:5]))[:1000], severity=Severity.IMPORTANT,
                   entity_type="application", entity_id=app.id, action_url=f"/applications/{app.id}",
                   dedupe_key=f"failed:{app.id}", db=s)
            audit(ACTOR, "application.submit_failed", "application", app.id, summary, db=s)
        else:  # needs_human (or "submitted" without evidence, which must never be trusted)
            reason = result.reason or "uncertain"
            _needs_human(s, app, reason, result.message or "Please verify this application.",
                         errors=result.errors, screenshots=result.screenshots)
        status = app.status

    if result.status == "failed" and result.retryable and not result.submit_clicked and status == "approved":
        raise RetryableError("; ".join(result.errors) or "page could not be loaded")
    if status == ApplicationStatus.SUBMITTED.value:
        ctx.log("Submission confirmed — confirmation page captured", level="success", entity_type="application",
                entity_id=app_id, evidence=result.evidence)
    elif result.status == "dry_run":
        ctx.log(f"Dry run for {company}: {result.message}", entity_type="application", entity_id=app_id, **summary)
    else:
        ctx.log(f"{company} application {status.replace('_', ' ')}: {result.message[:200]}",
                level="warn" if status == "needs_human" else "error", entity_type="application", entity_id=app_id,
                **summary)
    return summary
