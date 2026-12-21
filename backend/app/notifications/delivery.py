"""External notification delivery (Telegram / email-to-self) and the daily digest.

``notifications.deliver`` {notification_id[, force]}: honours ``NotificationPrefs`` — channel toggles,
``push_min_severity`` (``force`` bypasses it, used by the digest) and ``quiet_hours_pkt`` (Asia/Karachi;
non-urgent pushes are deferred to the end of quiet hours). Unconfigured channels are skipped silently;
results are recorded in ``Notification.delivered`` ({"telegram": iso, "email": iso, "<channel>_error": msg}).
Already-delivered channels are never re-sent (at-least-once task delivery).

``notifications.digest``: summary of the last 24 h → in-app notification + push when configured; skipped
when nothing happened.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.automation.timeutil import PKT, in_quiet_hours, quiet_hours_end
from app.core.activity import notify
from app.core.settings_store import NotificationPrefs, get_section
from app.models import (
    Application,
    ApplicationStatus,
    Correspondence,
    HumanRequest,
    HumanRequestStatus,
    Job,
    JobStage,
    Notification,
    Severity,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, RetryableError
from app.orchestrator.queue import enqueue
from app.orchestrator.registry import task

SEVERITY_RANK = {"info": 0, "important": 1, "urgent": 2}
MAX_ATTEMPTS = 3
CATEGORY_LABELS = {
    "relocation_visa": "Relocation + visa",
    "remote_to_relocation": "Remote → relocation",
    "remote_pk_eligible": "International remote (PK eligible)",
    "contractor": "International contractor",
    "remote_unclear": "Remote, eligibility unclear",
    "local_intl_comp": "Local, international pay",
}
RESPONSE_CLASSES = ("recruiter_reply", "interview_invite", "assessment", "offer", "rejection", "referral", "scheduling")
INTERVIEW_STATUSES = (ApplicationStatus.INTERVIEW.value, ApplicationStatus.TECHNICAL_ASSESSMENT.value,
                      ApplicationStatus.FINAL_INTERVIEW.value)


def _now() -> datetime:
    return datetime.now(UTC)


def _link(action_url: str | None) -> str:
    if not action_url:
        return ""
    from app.config import get_settings

    return get_settings().base_url.rstrip("/") + action_url


def format_message(n: Notification) -> tuple[str, str]:
    """(subject/headline, body) for external channels — plain text, no markup."""
    prefix = {"urgent": "[Urgent] ", "important": "[Important] "}.get(n.severity, "")
    headline = f"{prefix}{n.title}"
    body = "\n\n".join(p for p in (n.body.strip() if n.body else "", _link(n.action_url)) if p)
    return headline, body


@task(kinds.NOTIFY_DELIVER, agent="notifier", concurrency=2, max_attempts=MAX_ATTEMPTS, timeout_s=120)
def deliver(ctx: TaskContext, payload: dict) -> dict[str, Any]:
    """Push one notification to Telegram and/or email per the user's preferences."""
    from app.integrations import is_configured

    nid = int(payload["notification_id"])
    force = bool(payload.get("force"))
    now = _now()
    with ctx.session() as s:
        n = s.get(Notification, nid)
        if n is None:
            return {"skipped": "missing"}
        prefs = get_section(s, "notifications", NotificationPrefs)
        if not force and SEVERITY_RANK.get(n.severity, 0) < SEVERITY_RANK[prefs.push_min_severity]:
            return {"skipped": "below_threshold"}
        channels = []
        if prefs.telegram and is_configured("telegram") and not (n.delivered or {}).get("telegram"):
            channels.append("telegram")
        if prefs.email and is_configured("smtp") and not (n.delivered or {}).get("email"):
            channels.append("email")
        if not channels:
            return {"skipped": "no_channels"}
        if n.severity != Severity.URGENT.value and in_quiet_hours(now, prefs.quiet_hours_pkt, PKT):
            raise DeferTask(quiet_hours_end(now, prefs.quiet_hours_pkt, PKT), "quiet hours (Asia/Karachi)")
        headline, body = format_message(n)

    results: dict[str, str] = {}
    for channel in channels:
        try:
            if channel == "telegram":
                from app.integrations.telegram import send_message

                ok = send_message(f"{headline}\n\n{body}" if body else headline)
                results[channel] = "ok" if ok else "Telegram API call failed"
            else:
                from app.integrations import get_credentials
                from app.integrations.email_smtp import send_email

                creds = get_credentials("smtp")
                to = creds.get("from_address") or creds.get("username")
                send_email(str(to), f"[Atlas Apply] {headline}", body or headline)
                results[channel] = "ok"
        except Exception as exc:  # noqa: BLE001 - delivery problems are recorded, never raised loudly
            results[channel] = f"{type(exc).__name__}: {exc}"[:300]

    stamp = _now().isoformat()
    with ctx.session() as s:
        n = s.get(Notification, nid)
        delivered = dict(n.delivered or {})
        for channel, outcome in results.items():
            if outcome == "ok":
                delivered[channel] = stamp
                delivered.pop(f"{channel}_error", None)
            else:
                delivered[f"{channel}_error"] = outcome
        n.delivered = delivered
    failed = [c for c, r in results.items() if r != "ok"]
    if failed and len(failed) == len(results) and ctx.attempt < MAX_ATTEMPTS:
        raise RetryableError(f"delivery failed on {', '.join(failed)}")
    return {"delivered": [c for c, r in results.items() if r == "ok"], "failed": failed}


def build_digest(s: Any, now: datetime) -> tuple[str, str, int] | None:
    """(title, body, activity_count) for the last 24 h, or None when nothing happened."""
    since = now - timedelta(hours=24)
    jobs = s.execute(
        select(Job.category, Job.title, Job.company_name, Job.priority_score).where(
            Job.discovered_at >= since, Job.stage == JobStage.HIGH_PRIORITY.value, Job.is_active.is_(True)
        ).order_by(Job.priority_score.desc().nulls_last())
    ).all()
    by_cat: dict[str, list[str]] = defaultdict(list)
    for cat, title, company, _p in jobs:
        by_cat[cat].append(f"{title} — {company}")
    submitted = s.execute(
        select(Job.title, Job.company_name).join(Application, Application.job_id == Job.id)
        .where(Application.submitted_at >= since)
    ).all()
    responses = s.execute(
        select(Correspondence.subject, Correspondence.from_address, Correspondence.classification).where(
            Correspondence.direction == "inbound", Correspondence.occurred_at >= since,
            Correspondence.classification.in_(RESPONSE_CLASSES))
    ).all()
    interviews = sum(1 for r in responses if r[2] in ("interview_invite", "scheduling")) + int(s.scalar(
        select(func.count(Application.id)).where(Application.status.in_(INTERVIEW_STATUSES),
                                                 Application.updated_at >= since)) or 0)
    awaiting = int(s.scalar(select(func.count(Application.id)).where(
        Application.status == ApplicationStatus.NEEDS_REVIEW.value)) or 0)
    new_awaiting = int(s.scalar(select(func.count(Application.id)).where(
        Application.status == ApplicationStatus.NEEDS_REVIEW.value, Application.prepared_at >= since)) or 0)
    questions = int(s.scalar(select(func.count(HumanRequest.id)).where(
        HumanRequest.status == HumanRequestStatus.OPEN.value)) or 0)
    new_questions = int(s.scalar(select(func.count(HumanRequest.id)).where(
        HumanRequest.status == HumanRequestStatus.OPEN.value, HumanRequest.created_at >= since)) or 0)
    activity = len(jobs) + len(submitted) + len(responses) + interviews + new_awaiting + new_questions
    if activity == 0:
        return None

    lines: list[str] = []
    if jobs:
        lines.append(f"New high-priority jobs: {len(jobs)}")
        for cat, items in sorted(by_cat.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {CATEGORY_LABELS.get(cat, cat.replace('_', ' '))}: {len(items)}")
            lines += [f"    - {t}" for t in items[:3]]
    if awaiting:
        lines.append(f"Applications awaiting your approval: {awaiting}")
    if submitted:
        lines.append(f"Applications submitted: {len(submitted)}")
        lines += [f"  - {t} — {c}" for t, c in submitted[:5]]
    if responses:
        lines.append(f"Recruiter responses: {len(responses)}")
        lines += [f"  - {subj or '(no subject)'} ({frm})" for subj, frm, _ in responses[:5]]
    if interviews:
        lines.append(f"Interview activity: {interviews}")
    if questions:
        lines.append(f"Open questions for you: {questions}")
    parts = [f"{len(jobs)} new high-priority job{'s' if len(jobs) != 1 else ''}"]
    if submitted:
        parts.append(f"{len(submitted)} submitted")
    if responses:
        parts.append(f"{len(responses)} response{'s' if len(responses) != 1 else ''}")
    if awaiting:
        parts.append(f"{awaiting} awaiting approval")
    return "Daily digest: " + ", ".join(parts), "\n".join(lines), activity


@task(kinds.NOTIFY_DIGEST, agent="notifier", concurrency=1, timeout_s=120)
def digest(ctx: TaskContext, payload: dict) -> dict[str, Any]:
    """Daily summary of the last 24 hours (in-app + push when configured)."""
    now = _now()
    with ctx.session() as s:
        prefs = get_section(s, "notifications", NotificationPrefs)
        if not prefs.daily_digest:
            return {"skipped": "disabled"}
        built = build_digest(s, now)
        if built is None:
            ctx.log("Daily digest skipped — nothing new in the last 24 hours")
            return {"skipped": "nothing_new"}
        title, body, activity = built
        n = notify("daily_digest", title, body, severity=Severity.INFO, action_url="/",
                   dedupe_key=f"digest:{now.astimezone(PKT).date().isoformat()}", dedupe_hours=20, db=s)
        if n is None:
            return {"skipped": "already_sent"}
        if prefs.telegram or prefs.email:
            enqueue(kinds.NOTIFY_DELIVER, {"notification_id": n.id, "force": True}, agent="notifier",
                    dedupe_key=f"notify:{n.id}", db=s)
        nid = n.id
    ctx.log(f"Daily digest ready: {title}")
    return {"notification_id": nid, "activity": activity}
