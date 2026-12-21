"""Browser submission of an *approved* application.

``submit_application(application_id) -> SubmissionResult`` opens the apply URL, fills every
``PreparedAnswer`` (see ``filler``), uploads the tailored CV / cover letter PDFs, verifies required
fields and captures a screenshot. Then:

* ``settings.submission_dry_run`` → stop before the final click → ``dry_run``;
* ``AutomationPrefs.submission_mode == "assisted"`` (and Workday) → a visible window is left filled and
  Atlas Apply waits (``ASSISTED_WAIT_S``) for the *user* to click submit, watching for confirmation;
* otherwise Atlas Apply clicks submit and reads the outcome.

Outcomes: confirmation page/text → ``submitted`` with evidence (screenshot + HTML + text + URL);
CAPTCHA challenge / MFA / email-code step → ``needs_human`` (never solved or bypassed; in a headed
session Atlas Apply waits for the user to finish); a bot-protection block page → ``needs_human`` ``blocked`` (never
retried or worked around); inline validation errors → ``failed`` with the messages;
anything uncertain → ``needs_human`` ("please verify"). ``submitted`` is NEVER returned without a
detected confirmation.

This module does not check approval status — ``app.agents.submission`` (the only caller) does.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from app.automation.adapters import Adapter, get_adapter, submit_candidates
from app.automation.browser import BrowserSession, BrowserUnavailable, capture, display_available
from app.automation.filler import FillReport, FormFiller
from app.automation.forms import decline_cookie_banner, locate_form_frame, resolve_adapter, settle
from app.automation.handoff import (
    FRAME_INTERVAL_S,
    CodeEntry,
    HandoffBridge,
    code_state,
    dispatch_input,
    enter_code,
    find_code_entry,
    mac_notify,
    mask_email,
    normalize_code,
    write_frame,
)
from app.automation.pagestate import (
    Outcome,
    PageState,
    blocked_page,
    classify,
    collect_state,
    interactive_captcha,
    sign_in_wall,
)
from app.automation.schema import PreparedAnswer
from app.core.netguard import blocked_reason

log = logging.getLogger("atlas.submit")

# Tunables (tests shorten them)
FORM_WAIT_S = 20.0
UPLOAD_WAIT_S = 45.0  # how long a file field may show an upload in progress before Atlas Apply gives up (no click)
OUTCOME_TIMEOUT_S = 60.0
ASSISTED_WAIT_S = 900.0  # assisted mode: how long the filled window waits for the user's click
HUMAN_WAIT_S = 1200.0  # upper bound for waiting on the user to clear a CAPTCHA / code step (prefs pick ≤ this)
POLL_MS = 500

Status = Literal["submitted", "needs_human", "failed", "dry_run"]
HumanCallback = Callable[[str, str, list[str]], None]  # (reason, message, screenshots)


@dataclass
class SubmissionResult:
    status: Status
    evidence: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    screenshots: list[str] = field(default_factory=list)
    # Additional context for the agent / UI
    reason: str | None = None  # captcha|verification|validation|uncertain|sign_in|unfilled|no_form|...
    message: str = ""
    submit_clicked: bool = False
    retryable: bool = False  # safe to retry automatically (nothing was submitted)
    fields: list[dict[str, Any]] = field(default_factory=list)
    uploaded: list[str] = field(default_factory=list)
    url: str | None = None
    mode: str = "auto"


@dataclass
class SubmissionPlan:
    application_id: int
    url: str
    method: str
    company: str
    title: str
    answers: list[PreparedAnswer]
    files: dict[str, Path]
    cover_letter_text: str | None
    mode: str
    dry_run: bool
    problems: list[str] = field(default_factory=list)
    handoff_window: bool = True  # submit in a parked visible window, so a portal check can be handed to the user
    handoff_wait_s: float = 900.0


class PlanError(Exception):
    pass


def _doc_path(doc: Any, data_dir: Path) -> Path | None:
    rel = (doc.files or {}).get("pdf") if doc is not None else None
    if not rel:
        return None
    path = Path(rel)
    path = (path if path.is_absolute() else data_dir / path).resolve()
    if data_dir.resolve() not in path.parents or not path.is_file():
        return None
    return path


def load_plan(application_id: int) -> SubmissionPlan:
    from app.config import get_settings
    from app.core.settings_store import AutomationPrefs, get_section
    from app.db import session_scope
    from app.models import Application, Document

    settings = get_settings()
    with session_scope() as s:
        app = s.get(Application, application_id)
        if app is None:
            raise PlanError(f"application {application_id} not found")
        job = app.job
        url = app.apply_url or job.apply_url or job.source_url
        if not url:
            raise PlanError("no application URL recorded for this job")
        prefs = get_section(s, "automation", AutomationPrefs)
        answers: list[PreparedAnswer] = []
        problems: list[str] = []
        for raw in app.questions or []:
            try:
                answers.append(PreparedAnswer.model_validate(raw))
            except ValidationError as exc:
                problems.append(f"unreadable prepared answer: {str(exc).splitlines()[0]}")
        files: dict[str, Path] = {}
        data_dir = Path(settings.data_dir)
        cv = s.get(Document, app.cv_document_id) if app.cv_document_id else None
        cv_path = _doc_path(cv, data_dir)
        if cv_path:
            files["resume"] = cv_path
        elif cv is not None:
            problems.append("tailored CV PDF file is missing")
        cover_text = None
        if app.cover_letter_document_id and prefs.cover_letter_policy != "never":
            cl = s.get(Document, app.cover_letter_document_id)
            cl_path = _doc_path(cl, data_dir)
            if cl_path:
                files["cover_letter"] = cl_path
            cover_text = (cl.text or None) if cl is not None else None
        company = job.company.name if job.company is not None else job.company_name
        return SubmissionPlan(
            application_id=app.id, url=url, method=app.method or "generic_form", company=company, title=job.title,
            answers=answers, files=files, cover_letter_text=cover_text, mode=prefs.submission_mode,
            dry_run=settings.submission_dry_run, problems=problems, handoff_window=prefs.handoff_window,
            handoff_wait_s=float(max(1, min(20, prefs.handoff_wait_minutes)) * 60),
        )


# --- uploads in progress ------------------------------------------------------------------------------

# A file field still showing a spinner (Ashby: `svg.loadingSvg` next to the file name, "Replace" disabled).
# Ashby ignores a Submit click while an upload is pending — no error, no confirmation.
UPLOADS_PENDING_JS = r"""
(rootSel) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  };
  let root = null;
  for (const s of rootSel) { try { const el = document.querySelector(s); if (el && el.querySelector('input,select,textarea')) { root = el; break; } } catch (e) {} }
  root = root || document.body;
  const BUSY = '[class*="loading" i], [class*="uploading" i], [class*="spinner" i], [aria-busy="true"], [role=progressbar]';
  const out = [];
  for (const input of root.querySelectorAll('input[type=file]')) {
    const box = input.closest('.ashby-application-form-field-entry, .file-upload, .application-question, .field, [data-ui$="-field"], fieldset');
    if (!box || !([...box.querySelectorAll(BUSY)].some(vis))) continue;
    const title = box.querySelector('.ashby-application-form-question-title, label, legend, .application-label');
    out.push(norm(title ? title.textContent : (input.name || 'file upload')).slice(0, 120));
  }
  return [...new Set(out)];
}
"""


def wait_for_uploads(frame: Any, form_selectors: tuple[str, ...], timeout_s: float) -> list[str]:
    """Wait until no file field shows an upload in progress; returns the fields still busy at the timeout."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            busy: list[str] = frame.evaluate(UPLOADS_PENDING_JS, list(form_selectors) + ["form"])
        except Exception:  # noqa: BLE001 - frame navigating: nothing to wait for
            return []
        if not busy or time.monotonic() >= deadline:
            return busy
        frame.page.wait_for_timeout(POLL_MS)


# --- outcome watching ---------------------------------------------------------------------------------


def watch_outcome(page: Any, baseline: PageState | None, timeout_s: float, *, stop_on_problems: bool = True) -> Outcome:
    """Poll the page until a confirmation (or, when ``stop_on_problems``, a CAPTCHA / verification step /
    stable validation errors) is visible, the window is closed, or ``timeout_s`` elapses."""
    deadline = time.monotonic() + timeout_s
    last_errors: list[str] | None = None
    last: Outcome | None = None
    while True:
        if page.is_closed():
            return Outcome("closed", "browser window was closed")
        state = collect_state(page)
        verdict = classify(state, baseline)
        if verdict is not None:
            if verdict.kind == "confirmed":
                return verdict
            last = verdict
            if stop_on_problems:
                if verdict.kind in ("captcha", "verification", "blocked"):
                    return verdict
                if verdict.kind == "errors":
                    if last_errors == verdict.errors:  # stable across two polls: not a transient render
                        return verdict
                    last_errors = verdict.errors
        if time.monotonic() >= deadline:
            detail = "no confirmation detected" + (f" (last seen: {last.kind} — {last.detail})" if last else "")
            return Outcome("uncertain", detail, errors=last.errors if last else [])
        try:
            page.wait_for_timeout(POLL_MS)
        except Exception:  # noqa: BLE001 - window closed mid-wait
            if page.is_closed():
                return Outcome("closed", "browser window was closed")


def find_submit_button(frame: Any, adapter: Adapter) -> Any | None:
    for sel in submit_candidates(adapter):
        loc = frame.locator(sel)
        try:
            count = loc.count()
        except Exception:  # noqa: BLE001
            continue
        for i in range(min(count, 5)):
            el = loc.nth(i)
            try:
                if el.is_visible() and el.is_enabled():
                    return el
            except Exception:  # noqa: BLE001
                continue
    return None


# --- main entry point ---------------------------------------------------------------------------------


HUMAN_MESSAGES = {
    "captcha": "The portal showed a CAPTCHA. Atlas Apply never solves CAPTCHAs: use “Open prefilled form” (Atlas Apply fills "
               "the form in a window, you complete the CAPTCHA and submit) or apply via the link and use “Mark "
               "submitted”.",
    "verification": "The portal asked for a verification step (an emailed / texted code) after Atlas Apply clicked "
                    "Submit. The code only works on the page Atlas Apply had open, which has closed, so the application "
                    "was not submitted. Use “Open prefilled form” (or Retry) when you can check your inbox.",
    "handoff_cancelled": "You cancelled the hand-off, so Atlas Apply closed the page. Nothing was submitted by Atlas Apply.",
    "uncertain": "Atlas Apply clicked submit but could not detect a confirmation. Please verify on the portal (or in "
                 "your inbox) whether the application went through, then mark it submitted or retry.",
    "sign_in": "This portal requires signing in. Sign in once with `python -m app.automation.browser login "
               "<url>` (the session is reused), then retry — or apply manually.",
    "no_form": "Atlas Apply could not find the application form — the posting may be closed or the page changed.",
    "unfilled": "Atlas Apply could not complete every required field (see errors), so it did not click submit. Fill "
                "them in assisted mode or apply manually.",
    "assisted_timeout": "The form was filled and left open, but no confirmation was detected before the "
                        "assisted-mode timeout. Nothing was submitted by Atlas Apply.",
    "browser_closed": "The browser window was closed before a confirmation was detected.",
    "no_display": "Assisted submission needs a visible browser window, which is not available here. Apply "
                  "manually via the link or switch submission mode to auto.",
    "no_submit_button": "The submit button could not be found on the form.",
    "blocked": "The portal turned the automated browser away (bot protection). Atlas Apply doesn't try to get around "
               "that: apply via the link yourself — your CV and answers are ready — then use “Mark submitted”. "
               "Nothing was submitted.",
}


def submit_application(
    application_id: int, *, headless: bool | None = None, on_human_needed: HumanCallback | None = None,
    bridge: HandoffBridge | None = None, mode: str | None = None,
) -> SubmissionResult:
    """Fill and (unless dry-run / assisted) submit the application. Never raises for page-level problems;
    raises ``BrowserBusy`` (DeferTask) when another automation session holds the browser.

    ``bridge``: hand portal checks (CAPTCHA, emailed code) to the user on the live page instead of giving up.
    ``mode="assisted"``: fill in a visible window and wait for the user's own click ("Open prefilled form")."""
    try:
        plan = load_plan(application_id)
    except PlanError as exc:
        return SubmissionResult("needs_human", errors=[str(exc)], reason="no_url", message=str(exc))
    if mode:
        plan.mode = mode
    adapter = get_adapter(plan.method, plan.url)
    if adapter.automation_blocked:
        return SubmissionResult("needs_human", reason="blocked", errors=[adapter.automation_blocked],
                                message=f"{adapter.automation_blocked}. {HUMAN_MESSAGES['blocked']}")
    assisted = plan.mode == "assisted" or adapter.requires_account
    run_mode = "assisted" if assisted else "auto"
    display = display_available()
    if assisted and headless is None and not plan.dry_run and not display and bridge is None:
        return SubmissionResult("needs_human", reason="no_display", message=HUMAN_MESSAGES["no_display"],
                                mode=run_mode)
    park = False
    if headless is not None:
        want_headless = headless
    elif plan.dry_run:
        want_headless = None
    elif assisted:
        want_headless = not display  # no display: the user works through the live view instead
    elif bridge is not None and plan.handoff_window and display:
        want_headless, park = False, True  # a parked window Atlas Apply can raise when a check needs the user
    else:
        want_headless = None
    try:
        with BrowserSession(headless=want_headless, lock_timeout_s=600, park=park) as bs:
            return _run(bs, plan, adapter, assisted=assisted, on_human_needed=on_human_needed, bridge=bridge)
    except BrowserUnavailable as exc:
        return SubmissionResult("failed", errors=[str(exc)], reason="browser_unavailable", message=str(exc),
                                retryable=False, mode=run_mode)


def _run(bs: BrowserSession, plan: SubmissionPlan, adapter: Adapter, *, assisted: bool,
         on_human_needed: HumanCallback | None, bridge: HandoffBridge | None = None) -> SubmissionResult:
    page = bs.page
    mode = "assisted" if assisted else "auto"
    shots: list[str] = []

    def snap(label: str, frame: Any = None) -> dict[str, str | None]:
        cap = capture(page, plan.application_id, label, frame=frame)
        if cap.get("screenshot_path"):
            shots.append(cap["screenshot_path"])  # type: ignore[arg-type]
        return cap

    def result(status: Status, reason: str | None, *, errors: list[str] | None = None, message: str = "",
               report: FillReport | None = None, clicked: bool = False, retryable: bool = False,
               evidence: dict[str, Any] | None = None) -> SubmissionResult:
        url = None
        try:
            url = page.url
        except Exception:  # noqa: BLE001
            pass
        return SubmissionResult(
            status=status, evidence=evidence or {}, errors=errors or [], screenshots=list(shots), reason=reason,
            message=message or HUMAN_MESSAGES.get(reason or "", ""), submit_clicked=clicked, retryable=retryable,
            fields=report.summary() if report else [], uploaded=list(report.uploaded) if report else [],
            url=url, mode=mode,
        )

    target = adapter.form_url(plan.url)
    blocked = blocked_reason(target)
    if blocked:
        return result("failed", "blocked_destination", errors=[f"refused to open {target}: {blocked}"],
                      message="The application link points to this computer or a private network, so Atlas "
                              "Apply won't open it. Check the posting and apply manually if it is genuine.")
    try:
        page.goto(target, wait_until="domcontentloaded")
    except Exception as exc:  # noqa: BLE001 - DNS / timeout / HTTP: nothing submitted, safe to retry
        return result("failed", "load_error", errors=[f"could not open {target}: {str(exc).splitlines()[0][:200]}"],
                      message="The application page could not be loaded.", retryable=True)
    settle(page)
    block = blocked_page(collect_state(page))
    if not block:
        decline_cookie_banner(page)
    frame = None if block else locate_form_frame(page, timeout_s=FORM_WAIT_S)
    state = collect_state(page)
    block = block or (blocked_page(state) if frame is None else None)
    if block:
        snap("blocked")
        return result("needs_human", "blocked", errors=[f"block page: “{block}”"],
                      message=f"{HUMAN_MESSAGES['blocked']} (The page said: “{block}”.)")
    if sign_in_wall(state) or (frame is None and adapter.requires_account):
        snap("sign-in-required")
        return result("needs_human", "sign_in")
    if frame is None:
        snap("no-form")
        return result("needs_human", "no_form")
    adapter = resolve_adapter(adapter, frame)

    filler = FormFiller(frame, form_selectors=adapter.form_selectors, files=plan.files,
                        cover_letter_text=plan.cover_letter_text)
    report = filler.fill_all(plan.answers)
    pending = wait_for_uploads(frame, adapter.form_selectors, UPLOAD_WAIT_S)
    filler.verify()
    problems = list(plan.problems) + report.errors + [
        f"{p}: upload still in progress after {UPLOAD_WAIT_S:.0f} s" for p in pending]
    snap("filled")
    filled_n = sum(1 for o in report.outcomes if o.status == "filled")

    if plan.dry_run:
        return result("dry_run", "dry_run", errors=problems, report=report,
                      message=f"Dry run: {filled_n} field(s) filled"
                      + (f", {len(problems)} problem(s)" if problems else ", form complete")
                      + " — the final submit was not clicked (SUBMISSION_DRY_RUN).")

    baseline = collect_state(page)
    if assisted:
        message = ("Atlas Apply filled the form" + (f" ({len(problems)} field(s) need your attention)" if problems else "")
                   + ". Review it in the open browser window and click Submit yourself.")
        if bridge is not None:
            message = ("Atlas Apply filled the form" + (f" ({len(problems)} field(s) need your attention)" if problems
                                                  else "") + " and stopped before submitting. Check it and click "
                       "the portal's Submit button yourself.")
            return _await_user(bs, page, baseline, "assisted", message, plan, adapter, report, snap, result,
                               on_human_needed, bridge, clicked=False, errors=problems)
        if on_human_needed:
            on_human_needed("assisted", message, list(shots))
        outcome = watch_outcome(page, baseline, ASSISTED_WAIT_S, stop_on_problems=False)
        if outcome.kind == "uncertain":
            return result("needs_human", "assisted_timeout", errors=problems, report=report)
        return _finalize(outcome, plan, adapter, report, snap, result, clicked=False, errors=problems)

    if problems:
        # A required question with no prepared answer at all means the form changed (or was read wrongly) since
        # preparation: retrying can't help, re-reading the form can.
        prepared = {" ".join(a.label.lower().split()) for a in plan.answers}
        unprepared = [m for m in report.missing_required if " ".join(m.lower().split()) not in prepared]
        message = (f"The form has {len(unprepared)} required question(s) with no prepared answer: "
                   f"{'; '.join(unprepared[:5])}. Use Regenerate → Answers so Atlas Apply reads the form again (it asks "
                   "you for anything it can't answer), then approve and retry. Nothing was submitted."
                   if unprepared else HUMAN_MESSAGES["unfilled"])
        return result("needs_human", "unfilled", errors=problems, report=report, message=message)

    pre_captcha = interactive_captcha(baseline)
    if pre_captcha:
        if bridge is not None:
            return _await_user(bs, page, baseline, "captcha", f"{pre_captcha}: complete it, then click Submit",
                               plan, adapter, report, snap, result, on_human_needed, bridge, clicked=False)
        if bs.headed:
            return _human_handoff(page, baseline, "captcha", f"{pre_captcha} must be completed",
                                  plan, adapter, report, snap, result, on_human_needed, clicked=False)
        snap("captcha")
        return result("needs_human", "captcha", errors=[f"{pre_captcha} present before submitting"], report=report)

    button = find_submit_button(frame, adapter)
    if button is None:
        snap("no-submit-button")
        return result("needs_human", "no_submit_button", report=report)
    try:
        button.click(timeout=10_000)
    except Exception as exc:  # noqa: BLE001
        snap("submit-click-failed")
        return result("failed", "click_failed", errors=[f"submit click failed: {str(exc).splitlines()[0][:200]}"],
                      report=report, retryable=True)
    outcome = watch_outcome(page, baseline, OUTCOME_TIMEOUT_S)
    if outcome.kind in ("captcha", "verification") and bridge is not None:
        return _await_user(bs, page, baseline, outcome.kind, outcome.detail, plan, adapter, report, snap, result,
                           on_human_needed, bridge, clicked=True)
    if outcome.kind in ("captcha", "verification") and bs.headed:
        return _human_handoff(page, baseline, outcome.kind, outcome.detail, plan, adapter, report, snap, result,
                              on_human_needed, clicked=True)
    return _finalize(outcome, plan, adapter, report, snap, result, clicked=True)


def _human_handoff(page: Any, baseline: PageState, reason: str, detail: str, plan: SubmissionPlan, adapter: Adapter,
                   report: FillReport, snap: Callable, result: Callable, on_human_needed: HumanCallback | None,
                   *, clicked: bool) -> SubmissionResult:
    """Headed session: leave the window open for the user to clear the human-only step and submit."""
    cap = snap(reason)
    if on_human_needed:
        on_human_needed(reason, f"{HUMAN_MESSAGES[reason]} The filled form is open in the browser window "
                        f"({detail}).", [cap["screenshot_path"]] if cap.get("screenshot_path") else [])
    outcome = watch_outcome(page, baseline, HUMAN_WAIT_S, stop_on_problems=False)
    if outcome.kind == "confirmed":
        return _finalize(outcome, plan, adapter, report, snap, result, clicked=clicked)
    return result("needs_human", reason, errors=[detail], report=report, clicked=clicked)


def _minutes(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    return f"{m} minute{'s' if m != 1 else ''}"


def _handoff_message(kind: str, entry: CodeEntry | None, window: bool, wait_s: float, detail: str) -> str:
    where = ("the Atlas Apply browser window on your Mac (now in front) or the live view on the application page"
             if window else "the live view on the application page")
    if kind == "code":
        to = mask_email(entry.sent_to) if entry else None
        size = f"{entry.length}-character " if entry and entry.length else ""
        n = entry.length if entry else None
        article = "an" if n and (str(n).startswith("8") or n in (11, 18)) else "a"  # "an 8-character code"
        return (f"The portal sent {article} {size}code{f' to {to}' if to else ''} to confirm a human is applying. Paste it on "
                f"the application page in Atlas Apply, or type it in {where}. The page waits {_minutes(wait_s)}; Atlas Apply "
                "never reads your inbox.")
    if kind == "assisted":
        return f"{detail} Use {where}. Atlas Apply waits {_minutes(wait_s)} and records the confirmation."
    return (f"The portal needs a human check ({detail}). Complete it in {where}; Atlas Apply then carries on and records "
            f"the confirmation. The page waits {_minutes(wait_s)}.")


def _expired_result(kind: str, reason: str, plan: SubmissionPlan, report: FillReport, result: Callable,
                    wait_s: float, *, clicked: bool, errors: list[str] | None) -> SubmissionResult:
    waited = _minutes(wait_s)
    if kind == "assisted":
        return result("needs_human", "assisted_timeout", errors=errors, report=report)
    if kind == "code":
        message = (f"The portal asked for the code it emailed you, and none came in within {waited}. The code only "
                   "works on that page, which is closed now, so the application was not submitted. Use “Open "
                   "prefilled form” or Retry when you can check your inbox.")
        return result("needs_human", "verification", errors=["verification code not entered in time"],
                      report=report, clicked=clicked, message=message)
    if clicked:
        message = (f"Atlas Apply clicked Submit, then the portal asked for a human check that wasn't completed within "
                   f"{waited}, so the application most likely did not go through. Check your inbox; if it isn't "
                   "there, use “Open prefilled form”. If you finished it yourself, use “Mark submitted”.")
    else:
        message = (f"The portal showed a human check that wasn't completed within {waited}. Nothing was "
                   "submitted by Atlas Apply. Use “Open prefilled form” when you're at your Mac, or apply via the link.")
    return result("needs_human", reason if reason in ("captcha", "verification") else "captcha",
                  errors=[f"human check not completed within {waited}"], report=report, clicked=clicked,
                  message=message)


def _await_user(bs: BrowserSession, page: Any, baseline: PageState, reason: str, detail: str, plan: SubmissionPlan,
                adapter: Adapter, report: FillReport, snap: Callable, result: Callable,
                on_human_needed: HumanCallback | None, bridge: HandoffBridge, *, clicked: bool,
                errors: list[str] | None = None) -> SubmissionResult:
    """Keep this page open for the user: they clear the check (window, live view or a pasted code) and Atlas Apply
    carries on. Atlas Apply never completes the check itself."""
    entry = find_code_entry(page) if reason != "assisted" else None
    kind = "code" if entry else ("assisted" if reason == "assisted" else "captcha" if reason == "captcha" else "check")
    wait_s = min(plan.handoff_wait_s, HUMAN_WAIT_S if reason != "assisted" else max(HUMAN_WAIT_S, ASSISTED_WAIT_S))
    window = bs.show() if bs.headed else False
    bridge.open(kind=kind, detail=detail, window=window, live=True,
                code_length=entry.length if entry else None, code_sent_to=mask_email(entry.sent_to) if entry else None,
                submit_clicked=clicked, wait_s=wait_s)
    cap = snap("code-requested" if kind == "code" else reason)
    message = _handoff_message(kind, entry, window, wait_s, detail)
    if on_human_needed:
        on_human_needed(reason, message, [cap["screenshot_path"]] if cap.get("screenshot_path") else [])
    mac_notify(f"{plan.company}: your turn", "Enter the emailed code in Atlas Apply" if kind == "code"
               else "Review and submit in the Atlas Apply window" if kind == "assisted" else "Complete the check in the "
               "Atlas Apply window")

    frame_path = bridge.frame_path()
    deadline = time.monotonic() + wait_s
    last_frame = last_code_scan = 0.0
    code_at: float | None = None
    attempts = 0
    try:
        while True:
            if page.is_closed():
                bridge.close("cancelled", "the browser window was closed")
                return result("needs_human", "browser_closed", errors=errors, report=report, clicked=clicked)
            verdict = classify(collect_state(page), baseline)
            if verdict is not None and verdict.kind == "confirmed":
                bridge.close("resolved", "submission confirmed")
                bs.park()
                return _finalize(verdict, plan, adapter, report, snap, result, clicked=clicked, errors=errors)
            now = time.monotonic()
            if entry is None and kind != "code" and now - last_code_scan >= 1.0:
                last_code_scan = now  # a code step can appear after the user (or Atlas Apply) clicks Submit
                entry = find_code_entry(page)
                if entry is not None:
                    kind = "code"
                    bridge.update(kind="code", code_length=entry.length, code_sent_to=mask_email(entry.sent_to))
            if code_at is not None and entry is not None and now - code_at >= 2.0:
                state = code_state(entry)
                if state["error"]:
                    bridge.update(status="waiting", code_error=state["error"][:300])
                    code_at = None
                elif now - code_at >= 25.0:
                    bridge.update(status="waiting")
                    code_at = None
            for ev in bridge.events():
                if ev.kind == "cancel":
                    bridge.close("cancelled", "cancelled by you")
                    snap("handoff-cancelled")
                    bs.park()
                    return result("needs_human", "handoff_cancelled", errors=errors, report=report, clicked=clicked)
                if ev.kind == "show":
                    bs.show()
                elif ev.kind == "code":
                    code = normalize_code(str(ev.payload.get("code") or ""))
                    entry = entry or find_code_entry(page)
                    if not code or entry is None:
                        bridge.update(code_error="That doesn't look like the code, or the page has no code field "
                                                 "right now" if entry is None else "That doesn't look like a code")
                        continue
                    if not enter_code(entry, code):
                        bridge.update(code_error="Atlas Apply couldn't type the code into the page; type it in the "
                                                 "window or the live view instead")
                        continue
                    attempts += 1
                    bridge.update(status="checking_code", code_attempts=attempts, code_error=None)
                    if _press_submit_after_code(page, entry, adapter, baseline):
                        clicked = True
                    code_at = time.monotonic()
                elif ev.kind in ("click", "type", "key", "scroll"):
                    try:
                        dispatch_input(page, ev.kind, ev.payload)
                    except Exception as exc:  # noqa: BLE001 - a stale coordinate etc.; the user can try again
                        log.info("live view input %s failed: %s", ev.kind, exc)
            if frame_path is not None and bridge.viewer_active() and now - last_frame >= FRAME_INTERVAL_S:
                write_frame(page, frame_path)
                last_frame = now
            if time.monotonic() >= deadline:
                bridge.close("expired", "no response in time")
                snap("handoff-expired")
                bs.park()
                return _expired_result(kind, reason, plan, report, result, wait_s, clicked=clicked, errors=errors)
            page.wait_for_timeout(150 if frame_path is not None and bridge.viewer_active() else 300)
    except Exception as exc:
        bridge.close("failed", f"{type(exc).__name__}: {str(exc)[:200]}")
        raise


def _press_submit_after_code(page: Any, entry: CodeEntry, adapter: Adapter, baseline: PageState) -> bool:
    """After the user's code is in: press the form's submit button unless the page already moved on."""
    page.wait_for_timeout(700)
    verdict = classify(collect_state(page), baseline)
    if verdict is not None and verdict.kind == "confirmed":
        return False
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:  # Greenhouse enables "Submit application" once every box holds a character
        button = find_submit_button(entry.frame, adapter)
        if button is not None:
            try:
                button.click(timeout=5000)
                return True
            except Exception as exc:  # noqa: BLE001
                log.info("submit after code failed: %s", exc)
                return False
        page.wait_for_timeout(250)
    return False


def _finalize(outcome: Outcome, plan: SubmissionPlan, adapter: Adapter, report: FillReport, snap: Callable,
              result: Callable, *, clicked: bool, errors: list[str] | None = None) -> SubmissionResult:
    if outcome.kind == "confirmed":
        cap = snap("confirmation", frame=outcome.frame)
        evidence = {
            "type": "confirmation_page",
            "text": outcome.snippet[:1000],
            "url": None,
            "screenshot_path": cap.get("screenshot_path"),
            "html_path": cap.get("html_path"),
            "detected_at": datetime.now(UTC).isoformat(),
            "matched": outcome.detail,
            "ats": adapter.name,
            "uploaded": list(report.uploaded),
            "fields_filled": sum(1 for o in report.outcomes if o.status == "filled"),
        }
        res = result("submitted", None, report=report, clicked=clicked, evidence=evidence,
                     message="Submission confirmed — confirmation page captured")
        res.evidence["url"] = res.url
        return res
    if outcome.kind == "blocked":
        snap("blocked")
        return result("needs_human", "blocked", errors=[f"block page: “{outcome.detail}”"], report=report,
                      clicked=clicked,
                      message=f"After Atlas Apply clicked submit the portal showed a bot-protection page (“{outcome.detail}”), "
                      "so the application most likely did not go through. Check the portal or your inbox; if it isn't "
                      "there, apply via the link yourself, then use “Mark submitted”.")
    if outcome.kind == "errors":
        snap("validation-errors")
        return result("failed", "validation", errors=outcome.errors or [outcome.detail], report=report,
                      clicked=clicked, message="The portal rejected the submission: " + outcome.detail)
    reason = {"captcha": "captcha", "verification": "verification", "closed": "browser_closed"}.get(outcome.kind,
                                                                                                     "uncertain")
    snap(reason)
    return result("needs_human", reason, errors=(errors or []) + ([outcome.detail] if outcome.detail else []),
                  report=report, clicked=clicked)
