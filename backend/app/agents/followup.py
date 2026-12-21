"""Follow-up agent: follow-up timing, inbox sync + linking, and reply classification. Never auto-replies.

* ``followup.check`` {} — applications (submitted, no response) and contacts (outreach sent, no reply) get a
  follow-up after ``AutomationPrefs.follow_up_business_days`` (cumulative from the first send: 5, then 10),
  at most ``max_follow_ups``. Drafting goes through ``outreach.draft`` (approval gated); applications
  without a suitable contact get one reminder notification per follow-up. Disappeared jobs get a note.
* ``inbox.sync`` {} — reads new mail via ``app.integrations.email_imap.fetch_messages`` (cursor in settings
  ``_inbox_cursor``), stores job-related messages as ``Correspondence`` linked to outreach / contact /
  company / application, and enqueues ``correspondence.classify``. Unrelated personal mail is not stored.
* ``correspondence.classify`` {correspondence_id} — rules first, then Claude (if configured) for summaries /
  unclear mail; updates application status, contact CRM stage, cancels now-pointless follow-up drafts and
  notifies (urgent: interview/assessment/offer/scheduling; important: replies/referrals; info: rejections).

Business days are Monday–Friday (no public-holiday calendar).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.prompts.followup import CLASSIFY_INSTRUCTIONS
from app.core.activity import notify
from app.core.settings_store import AutomationPrefs, get_section
from app.core.untrusted import wrap
from app.models import (
    ACTIVE_APPLICATION_STATUSES,
    Application,
    ApplicationStatus,
    Company,
    Contact,
    Correspondence,
    CorrespondenceClass,
    CRMStage,
    Job,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
    Setting,
    Severity,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import PermanentError
from app.orchestrator.registry import task

FOLLOW_UP_KINDS = {OutreachKind.FOLLOW_UP.value, OutreachKind.APPLICATION_FOLLOW_UP.value}
INACTIVE_OUTREACH = {OutreachStatus.REJECTED.value, OutreachStatus.CANCELLED.value}
PENDING_OUTREACH = {OutreachStatus.NEEDS_REVIEW.value, OutreachStatus.APPROVED.value, OutreachStatus.SENDING.value}
AWAITING = {ApplicationStatus.SUBMITTED.value, ApplicationStatus.FOLLOW_UP_DUE.value}
NON_RESPONSE_CLASSES = {CorrespondenceClass.APPLICATION_ACK.value}
CURSOR_KEY = "_inbox_cursor"
INITIAL_LOOKBACK = timedelta(days=14)
CLOSED_NOTE_TAG = "[posting closed]"

# ---------------------------------------------------------------------------------------------------
# Business days
# ---------------------------------------------------------------------------------------------------


def add_business_days(start: datetime, n: int) -> datetime:
    """``start`` + n weekdays (Mon–Fri), keeping the time of day."""
    current = start
    added = 0
    while added < n:
        current += timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


def business_days_between(start: datetime, end: datetime) -> int:
    """Weekdays after ``start``'s date up to and including ``end``'s date."""
    if end <= start:
        return 0
    days = 0
    d = start.date()
    while d < end.date():
        d += timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def _threshold(prefs: AutomationPrefs, k: int) -> int:
    t = [x for x in (prefs.follow_up_business_days or []) if x > 0] or [5, 10]
    if k < len(t):
        return t[k]
    step = (t[-1] - t[-2]) if len(t) > 1 else t[-1]
    return t[-1] + step * (k - len(t) + 1)


def _gap(prefs: AutomationPrefs, k: int) -> int:
    return _threshold(prefs, k) - (_threshold(prefs, k - 1) if k > 0 else 0)


# ---------------------------------------------------------------------------------------------------
# followup.check
# ---------------------------------------------------------------------------------------------------

_CONTACT_RANK = {"technical_recruiter": 30, "talent_acquisition": 30, "hiring_manager": 25,
                 "engineering_manager": 20}


def best_contact(db: Session, app: Application) -> Contact | None:
    """Recruiter/TA > hiring manager > engineering manager, with a usable channel and not opted out."""
    from app.agents.outreach import choose_channel

    company_id = app.company_id or (app.job.company_id if app.job else None)
    if not company_id:
        return None
    best, best_score = None, -1
    for c in db.scalars(select(Contact).where(Contact.company_id == company_id)).all():
        if c.do_not_contact or c.crm_stage in (CRMStage.DO_NOT_CONTACT.value, CRMStage.CLOSED.value):
            continue
        rank = _CONTACT_RANK.get(c.role_category)
        if rank is None or choose_channel(c) is None:
            continue
        score = rank + (5 if c.job_id == app.job_id or app.job_id in (c.related_job_ids or []) else 0)
        score += 2 if choose_channel(c)[0] == "email" else 0
        if score > best_score:
            best, best_score = c, score
    return best


def _app_has_response(db: Session, app: Application) -> bool:
    since = app.submitted_at or app.created_at
    rows = db.scalars(select(Correspondence).where(
        Correspondence.direction == "inbound", Correspondence.occurred_at >= since,
        (Correspondence.application_id == app.id)
        | ((Correspondence.company_id == app.company_id) & Correspondence.contact_id.is_not(None)),
    )).all() if app.company_id else db.scalars(select(Correspondence).where(
        Correspondence.direction == "inbound", Correspondence.occurred_at >= since,
        Correspondence.application_id == app.id)).all()
    return any(r.classification not in NON_RESPONSE_CLASSES for r in rows)


def run_followup_check(db: Session, now: datetime, prefs: AutomationPrefs) -> tuple[dict[str, int], list[str]]:
    """Core of ``followup.check`` with an explicit clock (testable). Returns (summary, log lines)."""
    summary = {"applications_due": 0, "contacts_due": 0, "drafts_enqueued": 0, "reminders": 0, "notes": 0}
    logs: list[str] = []
    max_fu = max(0, prefs.max_follow_ups)

    for app in db.scalars(select(Application).where(Application.status.in_(AWAITING),
                                                    Application.submitted_at.is_not(None))).all():
        job = app.job
        label = f"{job.title} at {job.company_name}" if job else f"application #{app.id}"
        if job is not None and (not job.is_active or job.closed_at is not None) and \
                CLOSED_NOTE_TAG not in (app.notes or ""):
            closed = f" (closed {job.closed_at:%Y-%m-%d})" if job.closed_at else ""
            note = (f"{CLOSED_NOTE_TAG} {now:%Y-%m-%d}: the job posting is no longer live{closed}. This often means "
                    "the role is filled or paused — it is not necessarily a rejection.")
            app.notes = f"{app.notes}\n{note}" if app.notes else note
            summary["notes"] += 1
            logs.append(f"Job posting for {label} disappeared — noted on the application")
        if _app_has_response(db, app):
            app.next_follow_up_at = None
            continue
        if app.status == ApplicationStatus.FOLLOW_UP_DUE.value:
            latest = db.scalar(select(OutreachMessage).where(
                OutreachMessage.application_id == app.id,
                OutreachMessage.kind == OutreachKind.APPLICATION_FOLLOW_UP.value,
                OutreachMessage.status.notin_(INACTIVE_OUTREACH)).order_by(OutreachMessage.created_at.desc()))
            if latest is not None and latest.sent_at is not None:
                app.status = ApplicationStatus.SUBMITTED.value  # follow-up sent: waiting again
        k = app.follow_up_count or 0
        if k >= max_fu:
            app.next_follow_up_at = None
            continue
        due = app.next_follow_up_at or add_business_days(app.submitted_at, _threshold(prefs, k))
        if app.next_follow_up_at is None:
            app.next_follow_up_at = due
        if now < due:
            continue
        app.status = ApplicationStatus.FOLLOW_UP_DUE.value
        app.follow_up_count = k + 1
        app.next_follow_up_at = None if k + 1 >= max_fu else max(
            add_business_days(app.submitted_at, _threshold(prefs, k + 1)),
            add_business_days(now, _gap(prefs, k + 1)))
        summary["applications_due"] += 1
        days = business_days_between(app.submitted_at, now)
        contact = best_contact(db, app)
        if contact is not None and prefs.auto_draft_outreach:
            from app.orchestrator.queue import enqueue

            enqueue(kinds.OUTREACH_DRAFT, {"contact_id": contact.id, "job_id": app.job_id, "application_id": app.id,
                                           "kind": OutreachKind.APPLICATION_FOLLOW_UP.value},
                    dedupe_key=f"outreach_draft:{contact.id}:application_follow_up", entity_type="contact",
                    entity_id=contact.id, title=f"Drafting application follow-up to {contact.name}", db=db)
            summary["drafts_enqueued"] += 1
            logs.append(f"Follow-up #{k + 1} due for {label} ({days} business days) — drafting a note to "
                        f"{contact.name}")
        else:
            who = f" Suggested contact: {contact.name}." if contact is not None else (
                " No recruiter or hiring-manager contact is known — a short note through the application portal "
                "or a LinkedIn message to the team's recruiter works well.")
            created = notify(
                "application_follow_up",
                f"Follow up on your application: {label}",
                f"{days} business days since you applied ({app.submitted_at:%Y-%m-%d}) with no reply.{who}",
                severity=Severity.INFO, entity_type="application", entity_id=app.id,
                action_url=f"/applications/{app.id}", dedupe_key=f"app_followup:{app.id}:{k + 1}",
                dedupe_hours=24 * 120, db=db,
            )
            if created is not None:
                summary["reminders"] += 1
            logs.append(f"Follow-up #{k + 1} due for {label} — reminder created (no contact to draft to)")

    stages = (CRMStage.OUTREACH_SENT.value, CRMStage.FOLLOW_UP_DUE.value)
    for c in db.scalars(select(Contact).where(Contact.crm_stage.in_(stages), Contact.do_not_contact.is_(False))).all():
        msgs = [m for m in db.scalars(select(OutreachMessage).where(OutreachMessage.contact_id == c.id)).all()
                if m.status not in INACTIVE_OUTREACH]
        sent = [m.sent_at for m in msgs if m.sent_at is not None]
        if not sent:
            continue
        first, last = min(sent), max(sent)
        replied = (c.last_response_at is not None and c.last_response_at >= first) or db.scalar(
            select(Correspondence.id).where(Correspondence.contact_id == c.id, Correspondence.direction == "inbound",
                                            Correspondence.occurred_at >= first).limit(1)) is not None
        if replied:
            c.next_follow_up_at = None
            continue
        if any(m.kind in FOLLOW_UP_KINDS and m.status in PENDING_OUTREACH for m in msgs):
            continue
        k = sum(1 for m in msgs if m.kind == OutreachKind.FOLLOW_UP.value)
        if k >= max_fu:
            c.next_follow_up_at = None
            continue
        due = add_business_days(first, _threshold(prefs, k))
        if k > 0:
            due = max(due, add_business_days(last, _gap(prefs, k)))
        c.next_follow_up_at = due
        if now < due:
            continue
        c.crm_stage = CRMStage.FOLLOW_UP_DUE.value
        summary["contacts_due"] += 1
        if prefs.auto_draft_outreach:
            from app.orchestrator.queue import enqueue

            enqueue(kinds.OUTREACH_DRAFT, {"contact_id": c.id, "kind": OutreachKind.FOLLOW_UP.value},
                    dedupe_key=f"outreach_draft:{c.id}:follow_up", entity_type="contact", entity_id=c.id,
                    title=f"Drafting follow-up to {c.name}", db=db)
            summary["drafts_enqueued"] += 1
            logs.append(f"No reply from {c.name} after {business_days_between(first, now)} business days — drafting "
                        f"follow-up #{k + 1}")
        else:
            notify("contact_follow_up", f"Follow-up due: {c.name}", "No reply yet to your message. Auto-drafting is "
                   "off — draft a follow-up from the contact page if you want one.", severity=Severity.INFO,
                   entity_type="contact", entity_id=c.id, action_url=f"/contacts/{c.id}",
                   dedupe_key=f"contact_followup:{c.id}:{k + 1}", dedupe_hours=24 * 120, db=db)
    return summary, logs


@task(kinds.FOLLOWUP_CHECK, agent="followup", concurrency=1, timeout_s=600)
def followup_check(ctx: TaskContext, payload: dict) -> dict:
    """Detect inactivity and prepare follow-ups (applications and contacts)."""
    with ctx.session() as s:
        prefs = get_section(s, "automation", AutomationPrefs)
        summary, logs = run_followup_check(s, datetime.now(UTC), prefs)
    for line in logs:
        ctx.log(line)
    if not logs:
        ctx.log("No follow-ups due")
    return summary


# ---------------------------------------------------------------------------------------------------
# inbox.sync
# ---------------------------------------------------------------------------------------------------

FREE_MAIL = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "me.com",
    "proton.me", "protonmail.com", "aol.com", "gmx.de", "gmx.net", "web.de", "mail.com", "yandex.com", "zoho.com",
}
ATS_DOMAINS = (
    "greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "ashby.io", "workablemail.com", "workable.com",
    "smartrecruiters.com", "smartrecruiters.io", "myworkday.com", "myworkdayjobs.com", "workday.com",
    "bamboohr.com", "recruitee.com", "personio.de", "personio.com", "teamtailor.com", "teamtailor-mail.com",
    "jobvite.com", "icims.com", "breezy.hr", "jazzhr.com", "applytojob.com", "rippling.com", "gem.com",
    "pinpointhq.com", "comeet.com", "recruiterbox.com", "hirehive.com",
)
ALERT_DOMAINS = ("linkedin.com", "indeed.com", "glassdoor.com", "wellfound.com", "otta.com", "ziprecruiter.com")
_JOB_KEYWORDS_RE = re.compile(
    r"\b(?:interview|your application|application (?:for|to|status|update)|position|candidacy|recruit(?:er|ing)|"
    r"hiring|offer letter|assessment|take[- ]home|job opportunity|the role)\b", re.I)


def _domain(addr: str | None) -> str:
    addr = parseaddr(addr or "")[1] or (addr or "")
    return addr.rsplit("@", 1)[-1].lower().strip() if "@" in addr else ""


def _host(value: str | None) -> str:
    v = (value or "").lower().strip()
    v = re.sub(r"^[a-z]+://", "", v).split("/")[0]
    return v.removeprefix("www.")


def _matches_domain(domain: str, company_domain: str) -> bool:
    return bool(domain and company_domain) and (domain == company_domain or domain.endswith("." + company_domain))


def _own_addresses(db: Session, profile_email: str | None) -> set[str]:
    out = {profile_email.lower()} if profile_email else set()
    try:
        from app.integrations import get_credentials

        for provider, keys in (("imap", ("username",)), ("smtp", ("username", "from_address"))):
            creds = get_credentials(provider, db)
            for k in keys:
                addr = parseaddr(str(creds.get(k) or ""))[1]
                if "@" in addr:
                    out.add(addr.lower())
    except Exception:  # noqa: BLE001 - integrations module optional
        pass
    return out


def _company_by_name(db: Session, text: str) -> Company | None:
    """Company (with an application, active first) whose name appears in an ATS email."""
    rows = db.execute(select(Company, Application).join(Application, Application.company_id == Company.id)
                      .order_by(Application.updated_at.desc())).all()
    best, best_score = None, 0
    for company, app in rows:
        name = company.name.strip()
        if len(name) < 3:
            continue
        hits = len(re.findall(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.I))
        if not hits:
            continue
        score = hits * 2 + (3 if app.status in {s.value for s in ACTIVE_APPLICATION_STATUSES} else 0)
        if score > best_score:
            best, best_score = company, score
    return best


def _application_for(db: Session, company_id: int, text: str) -> Application | None:
    active = {s.value for s in ACTIVE_APPLICATION_STATUSES} | {ApplicationStatus.APPROVED.value,
                                                              ApplicationStatus.SUBMITTING.value}
    apps = db.scalars(select(Application).where(Application.company_id == company_id,
                                                Application.status.in_(active))
                      .order_by(Application.submitted_at.desc().nulls_last())).all()
    if len(apps) <= 1:
        return apps[0] if apps else None
    low = text.lower()
    for app in apps:
        if app.job and app.job.title and app.job.title.lower() in low:
            return app
    return apps[0]


def link_email(db: Session, em: Any) -> dict[str, Any]:
    """Resolve outreach / contact / company / application for an inbound email."""
    links: dict[str, Any] = {"outreach_id": None, "contact_id": None, "company_id": None, "application_id": None,
                             "channel": "email", "via": []}
    from_addr = (parseaddr(em.from_address or "")[1] or em.from_address or "").lower()
    from_name = getattr(em, "from_name", "") or parseaddr(em.from_address or "")[0]
    domain = _domain(from_addr)
    thread_ids = [*(getattr(em, "references", None) or []), *([em.in_reply_to] if em.in_reply_to else [])]
    if thread_ids:
        msg = db.scalar(select(OutreachMessage).where(OutreachMessage.provider_message_id.in_(thread_ids)).limit(1))
        if msg is not None:
            links.update(outreach_id=msg.id, contact_id=msg.contact_id, company_id=msg.company_id,
                         application_id=msg.application_id)
            links["via"].append("in_reply_to")
    if links["contact_id"] is None and from_addr:
        contact = db.scalar(select(Contact).where(Contact.email.is_not(None))
                            .where(Contact.email.ilike(from_addr)).limit(1))
        if contact is not None:
            links.update(contact_id=contact.id, company_id=links["company_id"] or contact.company_id)
            links["via"].append("contact_email")
    text = f"{from_name}\n{em.subject or ''}\n{(em.text or '')[:4000]}"
    if domain.endswith("linkedin.com") and links["contact_id"] is None:
        # LinkedIn message notifications: match a contact we messaged on LinkedIn by full name
        for c in db.scalars(select(Contact).where(Contact.linkedin_url.is_not(None))).all():
            if c.name and len(c.name.split()) >= 2 and c.name.lower() in f"{from_name} {em.subject}".lower():
                links.update(contact_id=c.id, company_id=c.company_id, channel="linkedin")
                links["via"].append("linkedin_notification")
                break
    if links["company_id"] is None and domain and domain not in FREE_MAIL:
        if any(_matches_domain(domain, d) for d in ATS_DOMAINS):
            company = _company_by_name(db, text)
            if company is not None:
                links["company_id"] = company.id
                links["via"].append("ats_company_name")
            links["ats"] = True
        else:
            for company in db.scalars(select(Company).where(
                    (Company.domain.is_not(None)) | (Company.website.is_not(None)))).all():
                if _matches_domain(domain, _host(company.domain)) or _matches_domain(domain, _host(company.website)):
                    links["company_id"] = company.id
                    links["via"].append("sender_domain")
                    break
            if links["company_id"] is None:
                for c in db.scalars(select(Contact).where(Contact.email.ilike(f"%@{domain}"))).all():
                    if c.company_id:
                        links["company_id"] = c.company_id
                        links["via"].append("contact_domain")
                        break
    if links["application_id"] is None and links["company_id"] is not None:
        app = _application_for(db, links["company_id"], text)
        if app is not None:
            links["application_id"] = app.id
    return links


def store_inbound(db: Session, messages: list[Any], own: set[str]) -> tuple[list[int], int]:
    """Store relevant inbound messages (dedupe by Message-ID). Returns (new correspondence ids, skipped)."""
    new_ids: list[int] = []
    skipped = 0
    for em in messages:
        from_addr = (parseaddr(em.from_address or "")[1] or em.from_address or "").lower()
        if from_addr in own:
            skipped += 1  # our own sent mail
            continue
        message_id = (em.message_id or "").strip() or "<{}@atlas.local>".format(hashlib.sha1(
            f"{from_addr}|{em.subject}|{em.date}".encode()).hexdigest())
        if db.scalar(select(Correspondence.id).where(Correspondence.message_id == message_id)) is not None:
            skipped += 1
            continue
        links = link_email(db, em)
        domain = _domain(from_addr)
        linked = any(links[k] for k in ("outreach_id", "contact_id", "company_id", "application_id"))
        job_related = bool(links.get("ats")) or (
            not domain.endswith(ALERT_DOMAINS) and bool(_JOB_KEYWORDS_RE.search(f"{em.subject}\n{em.text[:3000]}")))
        if not linked and not job_related:
            skipped += 1  # unrelated personal mail is never stored or sent to Claude
            continue
        refs = list(getattr(em, "references", None) or [])
        occurred = em.date if isinstance(em.date, datetime) else datetime.now(UTC)
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=UTC)
        row = Correspondence(
            direction="inbound", channel=links["channel"], contact_id=links["contact_id"],
            company_id=links["company_id"], application_id=links["application_id"], outreach_id=links["outreach_id"],
            from_address=from_addr[:320], to_address=(em.to_address or "")[:1000], subject=(em.subject or "")[:500],
            body_text=(em.text or "")[:100000], message_id=message_id[:500],
            in_reply_to=(em.in_reply_to or None), thread_key=(refs[0] if refs else em.in_reply_to or message_id)[:500],
            occurred_at=occurred,
            meta={"source": "imap", "from_name": getattr(em, "from_name", "") or "", "linked_via": links["via"],
                  "ats": bool(links.get("ats")), "references": refs[:20]},
        )
        db.add(row)
        db.flush()
        new_ids.append(row.id)
    return new_ids, skipped


@task(kinds.INBOX_SYNC, agent="followup", concurrency=1, timeout_s=600)
def inbox_sync(ctx: TaskContext, payload: dict) -> dict:
    """Sync the mailbox and queue classification of recruiter replies."""
    try:
        from app.integrations.email_imap import fetch_messages
    except ImportError:
        return _imap_not_configured(ctx, "IMAP integration module not available")
    now = datetime.now(UTC)
    with ctx.session() as s:
        row = s.get(Setting, CURSOR_KEY)
        cursor = dict(row.value) if row else {}
    since = None
    if cursor.get("since"):
        try:
            since = datetime.fromisoformat(cursor["since"])
        except ValueError:
            since = None
    since = since or now - INITIAL_LOOKBACK
    try:
        messages = fetch_messages(folder="INBOX", since=since, limit=200)
    except Exception as exc:  # noqa: BLE001 - classify "not configured" vs transient errors
        if "NotConfigured" in type(exc).__name__ or "not configured" in str(exc).lower():
            return _imap_not_configured(ctx, str(exc))
        raise
    from app.profile.service import get_profile

    with ctx.session() as s:
        own = _own_addresses(s, get_profile(s).cv.basics.email)
        new_ids, skipped = store_inbound(s, messages, own)
        for cid in new_ids:
            from app.orchestrator.queue import enqueue

            enqueue(kinds.CORRESPONDENCE_CLASSIFY, {"correspondence_id": cid}, dedupe_key=f"classify:{cid}",
                    entity_type="correspondence", entity_id=cid, title="Classifying email", db=s)
        dates = [m.date for m in messages if isinstance(m.date, datetime)]
        newest = max([since, *dates]) if dates else since
        value = {"since": min(newest, now).isoformat(), "last_run_at": now.isoformat(), "fetched": len(messages),
                 "stored": len(new_ids), "not_configured_logged": False}
        row = s.get(Setting, CURSOR_KEY)
        if row is None:
            s.add(Setting(key=CURSOR_KEY, value=value))
        else:
            row.value = value
    ctx.log(f"Inbox sync: {len(messages)} message(s) read, {len(new_ids)} stored for classification, "
            f"{skipped} skipped (duplicates, own or unrelated mail)")
    return {"fetched": len(messages), "stored": len(new_ids), "skipped": skipped, "correspondence_ids": new_ids}


def _imap_not_configured(ctx: TaskContext, reason: str) -> dict:
    with ctx.session() as s:
        row = s.get(Setting, CURSOR_KEY)
        value = dict(row.value) if row else {}
        first_time = not value.get("not_configured_logged")
        value["not_configured_logged"] = True
        if row is None:
            s.add(Setting(key=CURSOR_KEY, value=value))
        else:
            row.value = value
    if first_time:
        ctx.log(f"Inbox sync skipped: IMAP is not configured (Settings → Integrations). {reason}"[:400], level="warn")
    return {"skipped": "imap_not_configured"}


# ---------------------------------------------------------------------------------------------------
# correspondence.classify
# ---------------------------------------------------------------------------------------------------

_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("offer", re.compile(
        r"\b(?:offer letter|(?:pleased|happy|delighted|excited) to (?:extend|offer you)|extend(?:ing)? (?:you )?an? "
        r"(?:formal |verbal )?offer|offer of employment|(?:formal|verbal|written) offer)\b", re.I)),
    ("rejection", re.compile(
        r"\b(?:regret to inform|(?:decided|chosen|chose) (?:not to|to not) (?:move|proceed|progress)|(?:not|won't|"
        r"will not) be (?:moving|proceeding|progressing) (?:forward|further)|(?:decided|chosen) to (?:move|proceed|go) "
        r"forward with (?:other|another)|pursue other candidates|(?:position|role) has (?:already )?been filled|"
        r"(?:have|were) not been selected|unable to offer you|not (?:the right |a )?(?:fit|match) (?:at this time|for "
        r"this role)|will not be progressing|unfortunately,? (?:we|after|at this|the))", re.I)),
    ("assessment", re.compile(
        r"\b(?:hackerrank|codility|codesignal|coderpad|testgorilla|hackerearth|take[- ]home|technical (?:assessment|"
        r"test|challenge|exercise|assignment)|coding (?:challenge|assessment|test|exercise)|online assessment|home "
        r"assignment)\b", re.I)),
    ("interview_invite", re.compile(
        r"\b(?:invit(?:e|ation|ing) you (?:to|for) (?:an? )?(?:interview|technical interview|phone screen|screening)|"
        r"interview (?:invitation|invite)|(?:schedule|set up|arrange|book) (?:an? |the |your )?(?:interview|phone "
        r"screen|screening call|technical interview)|(?:like|love) to (?:invite|interview) you|phone screen|screening "
        r"call|technical interview|next (?:step|round) (?:is|will be|would be) (?:an? )?(?:interview|call)|on-?site "
        r"interview|final (?:round|interview))\b", re.I)),
    ("scheduling", re.compile(
        r"(?:calendly\.com|cal\.com/|goodtime\.io|calendar\.app\.google|\b(?:pick|choose|select|book) a (?:time|slot)"
        r"\b|\bshare (?:your|some) availability\b|\bavailable time ?slots?\b|\breschedul)", re.I)),
    ("referral", re.compile(
        r"\b(?:happy to refer|i(?:'ve| have) referred you|submitted (?:a|your) referral|i can refer you|referred you "
        r"for|put your name forward|internal referral)\b", re.I)),
    ("application_ack", re.compile(
        r"\b(?:thank(?:s| you) for (?:your )?(?:applying|application|interest in)|we(?:'ve| have) received your "
        r"application|application (?:has been )?received|received your application|this is an automated|do not reply "
        r"to this|we will review your application|(?:our|the) (?:hiring )?team will review)\b", re.I)),
]
_PRECEDENCE = ["offer", "rejection", "assessment", "interview_invite", "scheduling", "referral", "application_ack"]
_FINAL_RE = re.compile(r"\bfinal (?:round|interview|stage)\b", re.I)
_FEEDBACK_RE = re.compile(r"\b(?:feedback|because|looking for|more experience|stronger|background|skills?|"
                          r"however|decided|closer match|requirements?)\b", re.I)
SEVERITY_BY_CLASS = {
    "interview_invite": Severity.URGENT, "assessment": Severity.URGENT, "offer": Severity.URGENT,
    "scheduling": Severity.URGENT, "recruiter_reply": Severity.IMPORTANT, "referral": Severity.IMPORTANT,
    "rejection": Severity.INFO,
}
STATUS_BY_CLASS = {
    "interview_invite": ApplicationStatus.INTERVIEW.value, "scheduling": ApplicationStatus.INTERVIEW.value,
    "assessment": ApplicationStatus.TECHNICAL_ASSESSMENT.value, "offer": ApplicationStatus.OFFER.value,
    "rejection": ApplicationStatus.REJECTED.value, "recruiter_reply": ApplicationStatus.RECRUITER_RESPONSE.value,
}
_STATUS_RANK = {"submitted": 0, "follow_up_due": 0, "approved": 0, "submitting": 0, "recruiter_response": 1,
                "interview": 2, "technical_assessment": 2, "final_interview": 3, "offer": 4}
_CRM_RANK = {s.value: i for i, s in enumerate([
    CRMStage.DISCOVERED, CRMStage.RESEARCHED, CRMStage.OUTREACH_DRAFTED, CRMStage.OUTREACH_APPROVED,
    CRMStage.OUTREACH_SENT, CRMStage.RESPONSE_RECEIVED, CRMStage.CONVERSATION_ACTIVE, CRMStage.REFERRAL_OFFERED,
    CRMStage.OPPORTUNITY_RECEIVED])}
_CRM_RANK[CRMStage.FOLLOW_UP_DUE.value] = _CRM_RANK[CRMStage.OUTREACH_SENT.value]


class EmailClassification(BaseModel):
    classification: Literal["interview_invite", "assessment", "offer", "rejection", "recruiter_reply", "referral",
                            "application_ack", "scheduling", "other"]
    summary: str
    requires_attention: bool
    suggested_status: Literal["none", "recruiter_response", "interview", "technical_assessment", "final_interview",
                              "offer", "rejected"]
    interview_datetime: str
    feedback: str


def classify_rules(subject: str, body: str, *, from_known: bool) -> tuple[str | None, bool, list[str]]:
    """(classification, strong, matched rule names). Ambiguous offer+rejection ⇒ (None, False)."""
    text = f"{subject or ''}\n{body or ''}"
    matched = [name for name, rx in _RULES if rx.search(text)]
    if "offer" in matched and "rejection" in matched:
        return None, False, matched
    for name in _PRECEDENCE:
        if name in matched:
            return name, True, matched
    if from_known:
        return CorrespondenceClass.RECRUITER_REPLY.value, False, matched
    return None, False, matched


def _feedback(body: str) -> str:
    picked = [s.strip() for s in re.split(r"(?<=[.!?])\s+", body or "") if _FEEDBACK_RE.search(s)
              and not re.search(r"thank you for (?:your )?(?:applying|interest)|unsubscribe", s, re.I)]
    return " ".join(picked[:2])[:400]


def _cancel_pending(db: Session, *, contact_id: int | None, application_id: int | None, when: datetime) -> int:
    conds = []
    if contact_id:
        conds.append(OutreachMessage.contact_id == contact_id)
    if application_id:
        conds.append(OutreachMessage.application_id == application_id)
    if not conds:
        return 0
    cancelled = 0
    q = select(OutreachMessage).where(OutreachMessage.kind.in_(FOLLOW_UP_KINDS),
                                      OutreachMessage.status.in_((OutreachStatus.NEEDS_REVIEW.value,
                                                                  OutreachStatus.APPROVED.value)))
    for m in db.scalars(q.where(conds[0] if len(conds) == 1 else (conds[0] | conds[1]))).all():
        m.status = OutreachStatus.CANCELLED.value
        m.error = f"Cancelled automatically: a reply arrived on {when:%Y-%m-%d}"
        cancelled += 1
    return cancelled


def apply_classification(db: Session, corr: Correspondence, result: dict[str, Any]) -> dict[str, Any]:
    """Persist a classification and its effects (status, CRM stage, follow-ups, notification)."""
    cls = result["classification"]
    now = datetime.now(UTC)
    corr.classification = cls
    corr.summary = result.get("summary") or corr.summary
    corr.requires_attention = bool(result.get("requires_attention"))
    corr.processed_at = now
    corr.meta = {**(corr.meta or {}), "method": result.get("method"), "rules": result.get("rules", []),
                 "suggested_status": result.get("suggested_status"),
                 "interview_datetime": result.get("interview_datetime") or None}
    effects: dict[str, Any] = {"classification": cls}
    is_response = cls not in (CorrespondenceClass.APPLICATION_ACK.value, CorrespondenceClass.OTHER.value)
    app = db.get(Application, corr.application_id) if corr.application_id else None
    contact = db.get(Contact, corr.contact_id) if corr.contact_id else None
    company = db.get(Company, corr.company_id) if corr.company_id else None
    job = db.get(Job, app.job_id) if app else None

    if app is not None and cls != CorrespondenceClass.APPLICATION_ACK.value:
        current = app.status
        target = STATUS_BY_CLASS.get(cls)
        suggested = result.get("suggested_status")
        if suggested and suggested != "none" and cls not in ("rejection", "offer"):
            target = suggested if suggested in _STATUS_RANK else target
        if target == ApplicationStatus.INTERVIEW.value and _FINAL_RE.search(f"{corr.subject}\n{corr.body_text}"):
            target = ApplicationStatus.FINAL_INTERVIEW.value
        updatable = current in _STATUS_RANK
        if target and updatable and target != current:
            if target == ApplicationStatus.REJECTED.value or target == ApplicationStatus.OFFER.value:
                app.status = target
            elif _STATUS_RANK.get(target, -1) > _STATUS_RANK[current] or (
                    _STATUS_RANK.get(target, -1) == _STATUS_RANK[current] >= 2):
                app.status = target
        if app.status != current:
            app.status_reason = f"{cls.replace('_', ' ')} email {corr.occurred_at:%Y-%m-%d}"
            effects["application_status"] = app.status
        if is_response:
            app.last_contact_at = corr.occurred_at
            app.next_follow_up_at = None
        if cls == CorrespondenceClass.REJECTION.value:
            reason = result.get("feedback") or _feedback(corr.body_text) or "no reason given"
            note = f"[{corr.occurred_at:%Y-%m-%d}] Rejected via email ({corr.from_address}): {reason}"
            app.outcome_notes = f"{app.outcome_notes}\n{note}" if app.outcome_notes else note
        if is_response:
            effects["cancelled_follow_ups"] = _cancel_pending(db, contact_id=None, application_id=app.id,
                                                              when=corr.occurred_at)

    if contact is not None and is_response:
        stage = contact.crm_stage
        if stage not in (CRMStage.CLOSED.value, CRMStage.DO_NOT_CONTACT.value):
            rank = _CRM_RANK.get(stage, 0)
            if cls in ("offer", "interview_invite", "assessment"):
                new = CRMStage.OPPORTUNITY_RECEIVED.value
            elif cls == "referral":
                new = CRMStage.REFERRAL_OFFERED.value
            elif cls == "scheduling" or rank >= _CRM_RANK[CRMStage.RESPONSE_RECEIVED.value]:
                new = CRMStage.CONVERSATION_ACTIVE.value
            else:
                new = CRMStage.RESPONSE_RECEIVED.value
            if _CRM_RANK.get(new, 0) > rank:
                contact.crm_stage = new
                effects["crm_stage"] = new
        contact.last_response_at = corr.occurred_at
        contact.next_follow_up_at = None
        effects["cancelled_follow_ups"] = effects.get("cancelled_follow_ups", 0) + _cancel_pending(
            db, contact_id=contact.id, application_id=None, when=corr.occurred_at)

    company_name = company.name if company else (job.company_name if job else None)
    who = contact.name if contact else (corr.meta or {}).get("from_name") or corr.from_address
    role = f" — {job.title}" if job else ""
    titles = {
        "interview_invite": f"Interview invitation: {company_name or who}{role}",
        "assessment": f"Assessment received: {company_name or who}{role}",
        "offer": f"Offer received from {company_name or who}{role}",
        "scheduling": f"Scheduling request from {who}" + (f" ({company_name})" if company_name else ""),
        "recruiter_reply": f"Reply from {who}" + (f" ({company_name})" if company_name else ""),
        "referral": f"Referral offered by {who}" + (f" at {company_name}" if company_name else ""),
        "rejection": f"Application update: {company_name or who} declined{role}",
    }
    severity = SEVERITY_BY_CLASS.get(cls)
    title = titles.get(cls)
    if title is None and corr.requires_attention:
        severity, title = Severity.IMPORTANT, f"Email may need your attention: {corr.subject or who}"
    if title is not None and severity is not None:
        body = corr.summary or corr.subject or ""
        if result.get("interview_datetime"):
            body += f"\nProposed time: {result['interview_datetime']}"
        body += "\nAtlas never replies automatically — answer from your inbox."
        action = f"/applications/{app.id}" if app else (f"/contacts/{contact.id}" if contact else "/activity")
        notify("correspondence", title, body.strip(), severity=severity, entity_type="correspondence",
               entity_id=corr.id, action_url=action, dedupe_key=f"corr:{corr.id}", db=db)
        effects["notified"] = str(severity)
    return effects


@task(kinds.CORRESPONDENCE_CLASSIFY, agent="followup", concurrency=2, timeout_s=300)
def classify_correspondence(ctx: TaskContext, payload: dict) -> dict:
    """Classify an inbound email (rules, then Claude) and update application / contact state."""
    cid = int(payload.get("correspondence_id") or 0)
    with ctx.session() as s:
        corr = s.get(Correspondence, cid)
        if corr is None:
            raise PermanentError(f"correspondence {cid} not found")
        if corr.processed_at is not None and corr.classification != "unclassified" and not payload.get("force"):
            return {"correspondence_id": cid, "classification": corr.classification, "skipped": "already_classified"}
        subject, body, sender = corr.subject or "", corr.body_text or "", corr.from_address or ""
        from_known = bool(corr.contact_id or corr.outreach_id)
        context = ""
        if corr.application_id:
            app = s.get(Application, corr.application_id)
            if app and app.job:
                context = f"Linked application: {app.job.title} at {app.job.company_name} (status {app.status})."
        elif corr.company_id:
            company = s.get(Company, corr.company_id)
            context = f"Sender's company: {company.name}." if company else ""
    rule_cls, strong, matched = classify_rules(subject, body, from_known=from_known)
    result: dict[str, Any] = {
        "classification": rule_cls or "other", "summary": "",
        "requires_attention": rule_cls not in (None, "application_ack", "rejection"),
        "suggested_status": "none", "interview_datetime": "", "feedback": "", "method": "rules", "rules": matched,
    }
    if rule_cls == "rejection":
        result["feedback"] = _feedback(body)
    llm = ctx.llm
    use_llm = llm.available() and not (strong and rule_cls in ("rejection", "application_ack"))
    if use_llm:
        hint = f"Rule-based hint: {rule_cls or 'none'} (rules matched: {', '.join(matched) or 'none'})."
        email = f"From: {sender}\nSubject: {subject}\n\n{body[:12000]}"
        try:
            out = llm.structured(purpose="followup.classify", instructions=CLASSIFY_INSTRUCTIONS,
                                 user=f"{context}\n{hint}\n\n{wrap(email, f'email:{cid}')}", schema=EmailClassification,
                                 include_profile=False)
        except Exception as exc:  # noqa: BLE001 - budget / refusal: keep the rule result
            ctx.log(f"Claude classification unavailable ({type(exc).__name__}); using rules", level="warn",
                    entity_type="correspondence", entity_id=cid)
        else:
            result.update(summary=out.summary.strip(), requires_attention=out.requires_attention,
                          interview_datetime=out.interview_datetime.strip(), feedback=out.feedback.strip(),
                          method="rules+llm" if strong else "llm")
            if not strong:
                result["classification"] = out.classification
                result["suggested_status"] = out.suggested_status
            elif out.suggested_status == "final_interview" and rule_cls == "interview_invite":
                result["suggested_status"] = "final_interview"
    if rule_cls is None and not use_llm and matched:
        result["requires_attention"] = True  # ambiguous (e.g. offer + rejection wording): let the user read it
    if not result["summary"]:
        label = result["classification"].replace("_", " ")
        result["summary"] = f"{label.capitalize()} from {sender}: {subject}".strip()
        if result["feedback"]:
            result["summary"] += f" — {result['feedback']}"
    with ctx.session() as s:
        corr = s.get(Correspondence, cid)
        effects = apply_classification(s, corr, result)
    ctx.log(f"Email from {sender} classified as {result['classification']} ({result['method']})"
            + (f"; application → {effects['application_status']}" if effects.get("application_status") else ""),
            entity_type="correspondence", entity_id=cid)
    return {"correspondence_id": cid, **effects, "method": result["method"]}
