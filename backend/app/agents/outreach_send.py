"""Outreach agent — sending step (``outreach.send``).

Gates enforced in code, in order: status ``approved`` → channel email (LinkedIn/other are sent manually by
the user) → contact not do-not-contact → ``to_address == contact.email`` and the contact is
``verified_email`` (inferred / unverified addresses are NEVER auto-sent: the message stays approved with
an error + HumanRequest) → daily send cap and per-company 30-day cap (DeferTask) → recipient business
hours (weekdays in the approximate time zone of ``Company.hq_country``; DeferTask until the window opens).
SMTP failures are retried (RetryableError), then the message becomes ``failed`` with a notification.

A message left in ``sending`` by a crashed attempt is never re-sent automatically (duplicate-email guard).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.automation.timeutil import (
    add_business_days,
    next_utc_midnight,
    next_window_start,
    start_of_utc_day,
    tz_for_country,
)
from app.core.activity import audit, notify
from app.core.settings_store import AutomationPrefs, get_section
from app.models import (
    Company,
    Contact,
    ContactStatus,
    Correspondence,
    CRMStage,
    HumanRequest,
    HumanRequestKind,
    HumanRequestStatus,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
    Severity,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, RetryableError
from app.orchestrator.registry import task

ACTOR = "agent:outreach"
MAX_ATTEMPTS = 3
FOLLOW_UP_BUSINESS_DAYS = 5
# Kinds that open a new conversation with a company (count toward the per-company 30-day cap).
COLD_KINDS = {OutreachKind.INITIAL.value, OutreachKind.REFERRAL_REQUEST.value, OutreachKind.APPLICATION_FOLLOW_UP.value}
# Replies within an existing conversation are not throttled by the daily cap.
CONVERSATION_KINDS = {OutreachKind.REPLY.value, OutreachKind.THANK_YOU.value}
EARLY_STAGES = {CRMStage.DISCOVERED.value, CRMStage.RESEARCHED.value, CRMStage.OUTREACH_DRAFTED.value,
                CRMStage.OUTREACH_APPROVED.value, CRMStage.FOLLOW_UP_DUE.value, CRMStage.OUTREACH_SENT.value}


def _now() -> datetime:
    return datetime.now(UTC)


def _ask_human(db: Session, msg: OutreachMessage, title: str, prompt: str, reason: str) -> None:
    key = f"outreach:{msg.id}:{reason}"
    if db.scalar(select(HumanRequest.id).where(HumanRequest.dedupe_key == key,
                                               HumanRequest.status == HumanRequestStatus.OPEN.value)):
        return
    db.add(HumanRequest(kind=HumanRequestKind.VERIFICATION.value, title=title[:300], prompt=prompt,
                        entity_type="outreach", entity_id=msg.id, answer_target=f"outreach:{msg.id}:{reason}",
                        dedupe_key=key, remember_answer=False))


def _thread_headers(db: Session, msg: OutreachMessage) -> tuple[str | None, list[str], str | None]:
    """(In-Reply-To, References, thread_key) for follow-ups / replies."""
    refs: list[str] = []
    thread_key = msg.thread_key
    if msg.parent_id:
        parent = db.get(OutreachMessage, msg.parent_id)
        if parent is not None and parent.provider_message_id:
            thread_key = thread_key or parent.thread_key or parent.provider_message_id
            if parent.thread_key and parent.thread_key != parent.provider_message_id:
                refs.append(parent.thread_key)
            refs.append(parent.provider_message_id)
    if thread_key:
        rows = db.scalars(select(Correspondence.message_id).where(Correspondence.thread_key == thread_key,
                                                                  Correspondence.message_id.is_not(None))
                          .order_by(Correspondence.occurred_at)).all()
        for mid in rows:
            if mid and mid not in refs:
                refs.append(mid)
    if thread_key and thread_key not in refs and thread_key.startswith("<"):
        refs.insert(0, thread_key)
    return (refs[-1] if refs else None), refs, thread_key


@task(kinds.OUTREACH_SEND, agent="outreach", concurrency=1, timeout_s=300, max_attempts=MAX_ATTEMPTS)
def send_outreach(ctx: TaskContext, payload: dict) -> dict[str, Any]:
    """Send one approved outreach email (all approval / verification / cap / window gates enforced here)."""
    from app.integrations import IntegrationNotConfigured
    from app.integrations.email_smtp import EmailSendError, send_email

    oid = int(payload["outreach_id"])
    now = _now()
    with ctx.session() as s:
        msg = s.get(OutreachMessage, oid)
        if msg is None:
            return {"skipped": "missing"}
        if msg.status == OutreachStatus.SENDING.value:
            msg.status = OutreachStatus.FAILED.value
            msg.error = ("A previous send attempt was interrupted; the email may or may not have gone out. Check "
                         "your Sent folder, then use Mark sent or re-approve.")
            ctx.log(f"Outreach {oid}: interrupted send needs checking", level="warn", entity_type="outreach",
                    entity_id=oid)
            return {"skipped": "interrupted"}
        if msg.status != OutreachStatus.APPROVED.value:
            ctx.log(f"Not sending outreach {oid}: status is '{msg.status}', not approved", level="warn",
                    entity_type="outreach", entity_id=oid)
            return {"skipped": msg.status}
        if msg.channel != "email":
            ctx.log(f"Outreach {oid} is a {msg.channel} message — ready for you to send manually",
                    entity_type="outreach", entity_id=oid)
            return {"skipped": "manual_channel"}
        contact = s.get(Contact, msg.contact_id) if msg.contact_id else None
        if contact is None:
            msg.error = "No contact attached — send manually"
            return {"skipped": "no_contact"}
        if contact.do_not_contact or contact.crm_stage == CRMStage.DO_NOT_CONTACT.value:
            msg.status = OutreachStatus.CANCELLED.value
            msg.error = f"{contact.name} is marked do-not-contact"
            ctx.log(f"Cancelled outreach to {contact.name}: do-not-contact", level="warn", entity_type="outreach",
                    entity_id=oid)
            return {"skipped": "do_not_contact"}
        to = (msg.to_address or "").strip().lower()
        verified = (
            bool(to)
            and to == (contact.email or "").strip().lower()
            and contact.contact_status == ContactStatus.VERIFIED_EMAIL.value
        )
        if not verified:
            msg.error = "address not verified — send manually or verify"
            _ask_human(s, msg, f"Verify the email address for {contact.name} before sending",
                       f"Atlas Apply only auto-sends to published (verified) addresses. {msg.to_address or '(no address)'} is "
                       f"labelled '{contact.contact_status}'. Send this approved message yourself, or add a verified "
                       "address to the contact and approve again.", "verify_address")
            ctx.log(f"Not sending to {contact.name}: address not verified", level="warn", entity_type="outreach",
                    entity_id=oid)
            return {"skipped": "unverified_address"}

        prefs = get_section(s, "automation", AutomationPrefs)
        if msg.kind not in CONVERSATION_KINDS:
            sent_today = s.scalar(select(func.count(OutreachMessage.id)).where(
                OutreachMessage.sent_at >= start_of_utc_day(now))) or 0
            if sent_today >= prefs.max_outreach_sends_per_day:
                raise DeferTask(next_utc_midnight(now, 15), f"daily outreach cap ({prefs.max_outreach_sends_per_day})")
        company_id = msg.company_id or contact.company_id
        company = s.get(Company, company_id) if company_id else None
        if company_id and msg.kind in COLD_KINDS:
            window_start = now - timedelta(days=30)
            recent = s.scalars(select(OutreachMessage.sent_at).where(
                OutreachMessage.company_id == company_id, OutreachMessage.status == OutreachStatus.SENT.value,
                OutreachMessage.kind.in_(COLD_KINDS), OutreachMessage.sent_at >= window_start,
            ).order_by(OutreachMessage.sent_at)).all()
            if len(recent) >= prefs.max_outreach_per_company_per_30d:
                raise DeferTask(recent[0] + timedelta(days=30, minutes=10),
                                f"per-company cap ({prefs.max_outreach_per_company_per_30d} per 30 days)")
        start_h, end_h = prefs.send_outreach_window_local
        tz = tz_for_country(company.hq_country if company else None)
        opens = next_window_start(now, tz, start_h, end_h, jitter_minutes=20)
        if opens is not None:
            raise DeferTask(opens, f"outside recipient business hours ({tz})")
        in_reply_to, references, thread_key = _thread_headers(s, msg)
        msg.status = OutreachStatus.SENDING.value
        to_address, subject, body = msg.to_address or to, msg.subject or "", msg.body or ""
        contact_name = contact.name
        company_name = company.name if company else ""

    try:
        message_id = send_email(to_address, subject, body, in_reply_to=in_reply_to, references=references or None)
    except IntegrationNotConfigured as exc:
        with ctx.session() as s:
            m = s.get(OutreachMessage, oid)
            m.status = OutreachStatus.APPROVED.value
            m.error = f"Email sending is not configured — send manually or set up SMTP ({exc})"
            notify("outreach_send_unconfigured", f"Approved email to {contact_name} not sent: SMTP not configured",
                   "Configure Settings → Integrations → SMTP, or send it manually.", severity=Severity.IMPORTANT,
                   entity_type="outreach", entity_id=oid, action_url=f"/outreach/{oid}",
                   dedupe_key="smtp_unconfigured", db=s)
        return {"skipped": "smtp_not_configured"}
    except EmailSendError as exc:
        final = exc.permanent or ctx.attempt >= MAX_ATTEMPTS
        with ctx.session() as s:
            m = s.get(OutreachMessage, oid)
            m.status = OutreachStatus.FAILED.value if final else OutreachStatus.APPROVED.value
            m.error = str(exc)[:2000]
            if final:
                notify("outreach_failed", f"Email to {contact_name} could not be sent", str(exc)[:500],
                       severity=Severity.IMPORTANT, entity_type="outreach", entity_id=oid,
                       action_url=f"/outreach/{oid}", db=s)
                audit(ACTOR, "outreach.send_failed", "outreach", oid, {"error": str(exc)[:500]}, db=s)
        if final:
            ctx.log(f"Email to {contact_name} failed: {exc}", level="error", entity_type="outreach", entity_id=oid)
            return {"status": "failed", "error": str(exc)}
        raise RetryableError(f"SMTP error, will retry: {exc}") from exc

    sent_at = _now()
    with ctx.session() as s:
        m = s.get(OutreachMessage, oid)
        m.status = OutreachStatus.SENT.value
        m.sent_at = sent_at
        m.provider_message_id = message_id
        m.thread_key = thread_key or message_id
        m.error = None
        c = s.get(Contact, m.contact_id)
        s.add(Correspondence(
            direction="outbound", channel="email", contact_id=m.contact_id, company_id=m.company_id or c.company_id,
            application_id=m.application_id, outreach_id=m.id, to_address=to_address, subject=subject,
            body_text=body, message_id=message_id, in_reply_to=in_reply_to, thread_key=m.thread_key,
            occurred_at=sent_at, classification="other", processed_at=sent_at,
        ))
        if c.crm_stage in EARLY_STAGES:
            c.crm_stage = CRMStage.OUTREACH_SENT.value
        c.last_contacted_at = sent_at
        c.next_follow_up_at = add_business_days(sent_at, FOLLOW_UP_BUSINESS_DAYS)
        audit(ACTOR, "outreach.sent", "outreach", oid,
              {"to": to_address, "subject": subject, "message_id": message_id, "kind": m.kind}, db=s)
    ctx.log(f"Sent email to {contact_name}" + (f" at {company_name}" if company_name else ""), level="success",
            entity_type="outreach", entity_id=oid)
    return {"status": "sent", "message_id": message_id}
