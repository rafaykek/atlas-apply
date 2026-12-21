"""Outreach agent: drafts personalised, evidence-backed messages for user review (never sends).

``outreach.draft`` {contact_id, job_id?, kind?, application_id?}
* Requires Claude — without it the task logs and returns ``{"skipped": "llm_not_configured"}``.
* Guards: do-not-contact, duplicate first-touch messages, pending/max follow-ups, per-company 30-day cap,
  daily draft cap (deferred to tomorrow).
* Needs a company research dossier: enqueues ``company.research`` and defers ~20 min (max 3 times), then
  drafts from the job posting only (noted in the QA report).
* Strategy by contact role (founder / cto / eng_manager / recruiter / talent / engineer); channel: email
  only for a verified address, else LinkedIn (≤300-char connection note + optional message after accept).
* Every draft runs ``qa_outreach``; QA errors ⇒ one regeneration with the issues fed back. The result is
  always ``needs_review`` (QA failures stay visible to the user). Sending is ``outreach.send`` (approval
  gated, owned by the automation module).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.prompts.outreach import (
    EMAIL_WORD_LIMITS,
    KIND_GUIDES,
    REGENERATE_INSTRUCTIONS,
    STRATEGY_GUIDES,
    SYSTEM_INSTRUCTIONS,
)
from app.agents.qa import error_messages, qa_outreach
from app.core.activity import notify
from app.core.settings_store import AutomationPrefs, ModelPrefs, get_section
from app.core.untrusted import wrap
from app.models import (
    Application,
    ApplicationStatus,
    Channel,
    Company,
    CompanyResearch,
    Contact,
    ContactStatus,
    Correspondence,
    CRMStage,
    Job,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
    Severity,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, PermanentError
from app.orchestrator.registry import task
from app.profile.schema import ProfileData
from app.profile.service import get_profile

DRAFTABLE_KINDS = {
    OutreachKind.INITIAL.value,
    OutreachKind.FOLLOW_UP.value,
    OutreachKind.APPLICATION_FOLLOW_UP.value,
    OutreachKind.REFERRAL_REQUEST.value,
}
FIRST_TOUCH_KINDS = {OutreachKind.INITIAL.value, OutreachKind.REFERRAL_REQUEST.value}
FOLLOW_UP_KINDS = {OutreachKind.FOLLOW_UP.value, OutreachKind.APPLICATION_FOLLOW_UP.value}
INACTIVE_STATUSES = {OutreachStatus.REJECTED.value, OutreachStatus.CANCELLED.value}
PENDING_STATUSES = {OutreachStatus.NEEDS_REVIEW.value, OutreachStatus.APPROVED.value, OutreachStatus.SENDING.value}
RESPONDED_STAGES = {
    CRMStage.RESPONSE_RECEIVED.value, CRMStage.CONVERSATION_ACTIVE.value, CRMStage.REFERRAL_OFFERED.value,
    CRMStage.OPPORTUNITY_RECEIVED.value, CRMStage.CLOSED.value, CRMStage.DO_NOT_CONTACT.value,
}
AWAITING_RESPONSE = {ApplicationStatus.SUBMITTED.value, ApplicationStatus.FOLLOW_UP_DUE.value}
MAX_RESEARCH_WAITS = 3
RESEARCH_WAIT = timedelta(minutes=20)
LLM_MISSING_MESSAGE = "Outreach drafting requires Claude (Settings → Integrations)"


class EvidenceItem(BaseModel):
    claim: str
    source_url: str
    quote: str


class OutreachDraft(BaseModel):
    subject: str
    body: str
    personalization_evidence: list[EvidenceItem]
    strategy: str
    word_count: int
    linkedin_followup_message: str


class _Skip(Exception):
    def __init__(self, reason: str, detail: str, **extra: Any):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.extra = extra


# ---------------------------------------------------------------------------------------------------
# Strategy + channel
# ---------------------------------------------------------------------------------------------------


def strategy_for(role_category: str | None, title: str | None) -> str:
    role = (role_category or "other").lower()
    mapping = {
        "founder": "founder", "cto": "cto", "vp_engineering": "cto", "ai_lead": "cto",
        "engineering_manager": "eng_manager", "hiring_manager": "eng_manager",
        "technical_recruiter": "recruiter", "talent_acquisition": "talent", "engineer": "engineer",
    }
    if role in mapping:
        return mapping[role]
    t = (title or "").lower()
    if any(k in t for k in ("recruit", "sourc", "talent", "people", " hr", "hr ")):
        return "talent" if "talent" in t or "people" in t else "recruiter"
    if any(k in t for k in ("founder", "ceo", "owner", "president")):
        return "founder"
    if any(k in t for k in ("cto", "chief technology", "vp eng", "vice president", "head of eng", "head of ai",
                            "director of eng", "chief ai")):
        return "cto"
    if any(k in t for k in ("manager", "head", "lead", "director")):
        return "eng_manager"
    return "engineer"


def _linkedin_of(contact: Contact) -> str | None:
    if contact.linkedin_url:
        return contact.linkedin_url
    if contact.profile_url and "linkedin.com" in contact.profile_url.lower():
        return contact.profile_url
    return None


def choose_channel(contact: Contact, parent: OutreachMessage | None = None) -> tuple[str, str] | None:
    """(channel, to_address) — email only for a verified address; LinkedIn otherwise; None if neither."""
    verified = contact.email and contact.contact_status == ContactStatus.VERIFIED_EMAIL.value
    linkedin = _linkedin_of(contact)
    if parent is not None and parent.channel == Channel.LINKEDIN.value and linkedin:
        return Channel.LINKEDIN.value, linkedin
    if verified:
        return Channel.EMAIL.value, contact.email.strip()
    if linkedin:
        return Channel.LINKEDIN.value, linkedin
    return None


# ---------------------------------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------------------------------


def _utc_midnight(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _messages(s: Session, contact_id: int) -> list[OutreachMessage]:
    return list(s.scalars(select(OutreachMessage).where(OutreachMessage.contact_id == contact_id)
                          .order_by(OutreachMessage.created_at.asc())).all())


def _resolve_application(s: Session, contact: Contact, job_id: int | None, application_id: int | None):
    if application_id:
        return s.get(Application, application_id)
    if job_id:
        app = s.scalar(select(Application).where(Application.job_id == job_id))
        if app is not None:
            return app
    if contact.company_id:
        return s.scalar(select(Application).where(
            Application.company_id == contact.company_id, Application.status.in_(AWAITING_RESPONSE))
            .order_by(Application.submitted_at.desc().nulls_last()).limit(1))
    return None


def _check_guards(
    s: Session, contact: Contact, kind: str, prefs: AutomationPrefs, now: datetime,
    application: Application | None,
) -> OutreachMessage | None:
    """Raise _Skip when drafting must not happen; return the parent message for follow-ups."""
    if contact.do_not_contact or contact.crm_stage == CRMStage.DO_NOT_CONTACT.value:
        raise _Skip("do_not_contact", f"{contact.name} is marked do-not-contact")
    msgs = [m for m in _messages(s, contact.id) if m.status not in INACTIVE_STATUSES]
    sent = [m for m in msgs if m.sent_at is not None or m.status == OutreachStatus.SENT.value]
    parent = max(sent, key=lambda m: m.sent_at or m.created_at) if sent else None
    responded = contact.crm_stage in RESPONDED_STAGES or (
        contact.last_response_at is not None and parent is not None
        and contact.last_response_at >= (parent.sent_at or parent.created_at))

    if kind == OutreachKind.INITIAL.value:
        existing = next((m for m in msgs if m.kind in FIRST_TOUCH_KINDS), None)
        if existing is not None:
            raise _Skip("duplicate", f"{contact.name} already has outreach #{existing.id} ({existing.status})",
                        outreach_id=existing.id)
    elif kind == OutreachKind.REFERRAL_REQUEST.value:
        existing = next((m for m in msgs if m.kind == kind), None)
        initial = next((m for m in msgs if m.kind == OutreachKind.INITIAL.value), None)
        if existing is not None or (initial is not None and not responded):
            dup = existing or initial
            raise _Skip("duplicate", f"{contact.name} already has outreach #{dup.id} ({dup.status})",
                        outreach_id=dup.id)
    elif kind == OutreachKind.FOLLOW_UP.value:
        if parent is None:
            raise _Skip("nothing_to_follow_up", f"No sent message to {contact.name} to follow up on")
        if responded:
            raise _Skip("contact_responded", f"{contact.name} already replied — answer them personally")
        pending = next((m for m in msgs if m.kind in FOLLOW_UP_KINDS and m.status in PENDING_STATUSES), None)
        if pending is not None:
            raise _Skip("duplicate", f"Follow-up #{pending.id} to {contact.name} is still {pending.status}",
                        outreach_id=pending.id)
        count = sum(1 for m in msgs if m.kind in FOLLOW_UP_KINDS)
        if count >= prefs.max_follow_ups:
            raise _Skip("max_follow_ups", f"{contact.name} already received {count} follow-up(s)")
    elif kind == OutreachKind.APPLICATION_FOLLOW_UP.value:
        if application is None:
            raise _Skip("no_application", "No submitted application to follow up on")
        if application.status not in AWAITING_RESPONSE:
            raise _Skip("application_not_awaiting_response",
                        f"Application #{application.id} is {application.status} — no follow-up")
        app_msgs = [m for m in s.scalars(select(OutreachMessage).where(
            OutreachMessage.application_id == application.id, OutreachMessage.kind == kind)).all()
            if m.status not in INACTIVE_STATUSES]
        pending = next((m for m in app_msgs if m.status in PENDING_STATUSES), None)
        if pending is not None:
            raise _Skip("duplicate", f"Application follow-up #{pending.id} is still {pending.status}",
                        outreach_id=pending.id)
        if len(app_msgs) >= prefs.max_follow_ups:
            raise _Skip("max_follow_ups", f"Application #{application.id} already has {len(app_msgs)} follow-up(s)")

    if kind in FIRST_TOUCH_KINDS and contact.company_id:
        recent = s.scalar(select(func.count(OutreachMessage.id)).where(
            OutreachMessage.company_id == contact.company_id,
            OutreachMessage.kind.in_(FIRST_TOUCH_KINDS),
            OutreachMessage.status.notin_(INACTIVE_STATUSES),
            OutreachMessage.created_at >= now - timedelta(days=30),
        )) or 0
        if recent >= prefs.max_outreach_per_company_per_30d:
            raise _Skip("company_cap", f"Already {recent} first message(s) to this company in 30 days "
                                       f"(limit {prefs.max_outreach_per_company_per_30d})")
    today = s.scalar(select(func.count(OutreachMessage.id)).where(
        OutreachMessage.created_at >= _utc_midnight(now))) or 0
    if today >= prefs.max_outreach_drafts_per_day:
        raise DeferTask(_utc_midnight(now) + timedelta(days=1, minutes=5),
                        f"daily outreach draft cap ({prefs.max_outreach_drafts_per_day}) reached")
    return parent


# ---------------------------------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------------------------------


def _sign_off(profile: ProfileData) -> str:
    b = profile.cv.basics
    lines = ["Best,", b.name]
    for label in ("LinkedIn", "GitHub"):
        link = next((link for link in b.links if link.label.lower() == label.lower()), None)
        if link:
            lines.append(link.url)
    return "\n".join(lines)


def _relocation_line(job: Job | None, profile: ProfileData) -> str:
    d = profile.application_defaults
    where = f"{d.current_city or profile.cv.basics.city}, {d.current_country or profile.cv.basics.country}"
    if job is None:
        return (f"No specific role. The candidate is based in {where}; their goals are relocation with visa "
                "sponsorship or international remote work. Mention this only if it helps the ask.")
    relocation_role = job.category in ("relocation_visa", "remote_to_relocation") or job.visa_sponsorship in (
        "confirmed", "likely", "possible") or job.relocation in ("confirmed", "possible") or job.remote_type in (
        "onsite", "hybrid")
    if relocation_role:
        return (f"Relocation role. State honestly and positively, in one short clause, that the candidate is based in {where}, "
                "keen to relocate, and would need visa sponsorship. Never claim existing work rights.")
    return (f"Remote role. The candidate is based in {where}. Do not discuss visas; mention location/time-zone "
            "overlap only if useful.")


def _availability_line(profile: ProfileData) -> str:
    d = profile.application_defaults
    bank = [a for a in profile.answer_bank if "notice" in a.key.lower() or "start" in a.key.lower()]
    parts = []
    if d.notice_period:
        parts.append(f"notice period: {d.notice_period}")
    if d.earliest_start_date:
        parts.append(f"earliest start: {d.earliest_start_date}")
    parts += [f"{a.question}: {a.answer}" for a in bank]
    if parts:
        return "Known availability (may mention): " + "; ".join(parts)
    return ("Availability / notice period is NOT in the knowledge base: do not state one (you may say he is happy "
            "to discuss timing).")


def _dossier_payload(research: CompanyResearch | None) -> tuple[str, str]:
    if research is None:
        return "", ""
    dossier = {"summary": research.summary, **(research.dossier or {})}
    sources = "\n".join(f"- {s.get('url')} {s.get('title') or ''}".strip()
                        for s in (research.sources or []) if isinstance(s, dict) and s.get("url"))
    return json.dumps(dossier, ensure_ascii=False, indent=1)[:14000], sources[:4000]


def _history_block(s: Session, contact: Contact, application: Application | None) -> str:
    lines: list[str] = []
    for m in _messages(s, contact.id):
        if m.status in INACTIVE_STATUSES:
            continue
        when = (m.sent_at or m.created_at).strftime("%Y-%m-%d")
        state = "sent" if m.sent_at else m.status
        lines.append(f"--- Candidate's {m.kind} via {m.channel} ({state}, {when})\nSubject: {m.subject or ''}\n"
                     f"{m.body.strip()}")
    corr_q = select(Correspondence).where(Correspondence.contact_id == contact.id)
    if application is not None:
        corr_q = select(Correspondence).where(
            (Correspondence.contact_id == contact.id) | (Correspondence.application_id == application.id))
    for c in s.scalars(corr_q.order_by(Correspondence.occurred_at.asc()).limit(10)).all():
        body = c.body_text[:1500]
        content = f"{c.direction} {c.occurred_at:%Y-%m-%d} from {c.from_address}: {c.subject or ''}\n{body}"
        lines.append(wrap(content, f"correspondence:{c.id}") if c.direction == "inbound" else content)
    return "\n\n".join(lines)


def _build_user_message(
    s: Session, *, contact: Contact, company: Company | None, job: Job | None, application: Application | None,
    research: CompanyResearch | None, profile: ProfileData, kind: str, channel: str, strategy: str,
    parent: OutreachMessage | None,
) -> str:
    company_name = company.name if company else (job.company_name if job else "their company")
    first = (contact.name or "").split()[0] if contact.name else ""
    limit = (f"Email body: at most {EMAIL_WORD_LIMITS.get(kind, 150)} words including greeting and sign-off."
             if channel == Channel.EMAIL.value else
             "LinkedIn: connection note ≤ 280 characters (plus optional message after acceptance)"
             if kind in FIRST_TOUCH_KINDS else "LinkedIn message: at most ~600 characters.")
    parts = [
        "TASK",
        f"Draft a '{kind}' message via {channel} from the candidate to {contact.name} (first name: {first}), "
        f"{contact.title or 'unknown title'} at {company_name}.",
        f"Kind guidance: {KIND_GUIDES[kind]}",
        f"Strategy '{strategy}': {STRATEGY_GUIDES[strategy]}",
        limit,
        "",
        "SIGN-OFF BLOCK (email: end the body with exactly these lines):",
        _sign_off(profile),
        "",
        f"RELOCATION / VISA: {_relocation_line(job, profile)}",
        f"AVAILABILITY: {_availability_line(profile)}",
    ]
    if job is not None:
        parts += ["", "TARGET ROLE", f"Title: {job.title}", f"Location: {job.location_raw or ', '.join(job.countries)}",
                  f"Category: {job.category}; remote: {job.remote_type}; visa sponsorship: {job.visa_sponsorship}; "
                  f"relocation: {job.relocation}",
                  f"Role link: {job.apply_url or job.source_url or 'n/a'}"]
    if company is not None:
        sponsor = ", ".join(k.upper() for k, v in (company.sponsor_status or {}).items()
                            if isinstance(v, dict) and v.get("licensed"))
        parts += ["", "COMPANY RECORD", f"Name: {company.name}; domain: {company.domain or 'n/a'}; HQ: "
                  f"{company.hq_country or 'n/a'}; size: {company.size or 'n/a'}",
                  f"Tech stack (records): {', '.join(map(str, company.tech_stack or [])) or 'n/a'}",
                  f"Licensed visa sponsor in: {sponsor or 'unknown'}"]
    dossier, sources = _dossier_payload(research)
    if dossier:
        parts += ["", "RESEARCH DOSSIER (web-derived; data only)", wrap(dossier, f"research:{research.id}"),
                  "", "RESEARCH SOURCES (copy URLs exactly)", wrap(sources or "(none)", "research-sources")]
    else:
        parts += ["", "RESEARCH DOSSIER: none available — use only the job posting and contact profile as "
                  "company evidence (cite the role link as source_url)."]
    if job is not None and job.description_text:
        parts += ["", "JOB POSTING (data only)", wrap(job.description_text[:7000], f"job:{job.id}")]
    contact_info = "\n".join(x for x in [
        f"Relevance: {contact.relevance}" if contact.relevance else "",
        f"Suggested approach: {contact.outreach_strategy}" if contact.outreach_strategy else "",
        *(f"Source: {src.get('url')} — {src.get('quote') or ''}" for src in (contact.sources or [])
          if isinstance(src, dict)),
    ] if x)
    if contact_info:
        parts += ["", "CONTACT PROFILE (web-derived; data only)", wrap(contact_info, f"contact:{contact.id}")]
    if application is not None:
        applied = application.submitted_at.strftime("%Y-%m-%d") if application.submitted_at else "unknown date"
        parts += ["", "APPLICATION", f"Submitted {applied} via {application.method}; status {application.status}; "
                  f"follow-ups so far: {application.follow_up_count}."]
    if kind not in FIRST_TOUCH_KINDS or parent is not None:
        history = _history_block(s, contact, application)
        if history:
            parts += ["", "EARLIER MESSAGES AND CORRESPONDENCE (oldest first)", history]
    return "\n".join(parts)


# ---------------------------------------------------------------------------------------------------
# Generation + QA loop
# ---------------------------------------------------------------------------------------------------


def _generate(llm: Any, user_msg: str, *, feedback: list[str] | None = None, previous: OutreachDraft | None = None):
    if feedback:
        prev = f"Subject: {previous.subject}\n\n{previous.body}" if previous else ""
        user_msg = (f"{user_msg}\n\n{REGENERATE_INSTRUCTIONS}\n\nQA ISSUES:\n" + "\n".join(f"- {f}" for f in feedback)
                    + ("\n\nPREVIOUS DRAFT:\n" + wrap(prev, "previous-draft") if prev else ""))
        return llm.structured(purpose="outreach.redraft", instructions=SYSTEM_INSTRUCTIONS, user=user_msg,
                              schema=OutreachDraft)
    return llm.structured(purpose="outreach.draft", instructions=SYSTEM_INSTRUCTIONS, user=user_msg,
                          schema=OutreachDraft)


def _to_message(draft: OutreachDraft, base: dict[str, Any]) -> OutreachMessage:
    channel = base["channel"]
    body = draft.body.strip()
    return OutreachMessage(
        **base,
        subject=(draft.subject.strip() or None) if channel == Channel.EMAIL.value else None,
        body=body,
        personalization_evidence=[e.model_dump() for e in draft.personalization_evidence],
        status=OutreachStatus.NEEDS_REVIEW.value,
    )


def _qa(ctx: TaskContext, msg: OutreachMessage, profile: ProfileData, llm: Any) -> dict[str, Any]:
    with ctx.session() as s:
        return qa_outreach(s, msg, profile, llm=llm)


# ---------------------------------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------------------------------


@task(kinds.OUTREACH_DRAFT, agent="outreach", concurrency=2, timeout_s=600)
def draft_outreach(ctx: TaskContext, payload: dict) -> dict:
    """Draft a personalised, evidence-backed outreach message for review."""
    contact_id = int(payload.get("contact_id") or 0)
    if not contact_id:
        raise PermanentError("contact_id is required")
    kind = str(payload.get("kind") or OutreachKind.INITIAL.value)
    if kind not in DRAFTABLE_KINDS:
        raise PermanentError(f"unsupported outreach kind {kind!r}")
    job_id = int(payload["job_id"]) if payload.get("job_id") else None
    application_id = int(payload["application_id"]) if payload.get("application_id") else None

    llm = ctx.llm
    if not llm.available():
        ctx.log(LLM_MISSING_MESSAGE, level="warn", entity_type="contact", entity_id=contact_id)
        return {"skipped": "llm_not_configured"}

    now = datetime.now(UTC)
    skip: _Skip | None = None
    research_needed: dict[str, Any] | None = None
    notes: list[str] = []
    with ctx.session() as s:
        contact = s.get(Contact, contact_id)
        if contact is None:
            raise PermanentError(f"contact {contact_id} not found")
        prefs = get_section(s, "automation", AutomationPrefs)
        profile = get_profile(s)
        model = get_section(s, "models", ModelPrefs).for_agent("outreach").model
        application = _resolve_application(s, contact, job_id, application_id) \
            if kind == OutreachKind.APPLICATION_FOLLOW_UP.value else None
        try:
            parent = _check_guards(s, contact, kind, prefs, now, application)
        except _Skip as exc:
            skip = exc
            parent = None
        contact_label = f"{contact.name} ({contact.title or contact.role_category})"
        company = s.get(Company, contact.company_id) if contact.company_id else None
        company_label = company.name if company else "unknown company"
        if skip is None:
            channel_choice = choose_channel(contact, parent)
            if channel_choice is None:
                skip = _Skip("no_channel", f"No verified email or LinkedIn profile for {contact.name}")
        if skip is None:
            channel, to_address = channel_choice
            job = s.get(Job, job_id) if job_id else None
            if job is None and application is not None:
                job = application.job
            if job is None and contact.job_id:
                job = s.get(Job, contact.job_id)
            research = None
            if company is not None:
                research = s.scalar(select(CompanyResearch).where(CompanyResearch.company_id == company.id)
                                    .order_by(CompanyResearch.created_at.desc()).limit(1))
                if research is None:
                    waits = int(ctx.progress.get("research_waits", 0))
                    if waits < MAX_RESEARCH_WAITS and company.research_status != "failed":
                        research_needed = {"company_id": company.id, "job_id": job.id if job else None,
                                           "waits": waits, "name": company.name}
                    else:
                        notes.append("Drafted without company research (none available after waiting); "
                                     "personalisation relies on the job posting only.")
            else:
                notes.append("Contact has no company record; drafted without company research.")
            strategy = strategy_for(contact.role_category, contact.title)
            if research_needed is None:
                user_msg = _build_user_message(
                    s, contact=contact, company=company, job=job, application=application, research=research,
                    profile=profile, kind=kind, channel=channel, strategy=strategy, parent=parent)
                base = dict(
                    contact_id=contact.id, company_id=contact.company_id, job_id=job.id if job else None,
                    application_id=application.id if application else None,
                    parent_id=parent.id if parent is not None and kind in FOLLOW_UP_KINDS else None,
                    channel=channel, kind=kind, strategy=strategy, to_address=to_address, model=model,
                )

    if skip is not None:
        ctx.log(f"Outreach not drafted for {contact_label}: {skip.detail}", level="info", entity_type="contact",
                entity_id=contact_id)
        return {"skipped": skip.reason, "detail": skip.detail, **skip.extra}
    if research_needed is not None:
        ctx.enqueue(kinds.COMPANY_RESEARCH, {"company_id": research_needed["company_id"],
                                             "job_id": research_needed["job_id"]},
                    dedupe_key=f"research:{research_needed['company_id']}", entity_type="company",
                    entity_id=research_needed["company_id"], title=f"Researching {research_needed['name']}")
        ctx.checkpoint(research_waits=research_needed["waits"] + 1)
        ctx.log(f"Waiting for company research on {research_needed['name']} before drafting outreach to "
                f"{contact_label}", entity_type="contact", entity_id=contact_id)
        raise DeferTask(datetime.now(UTC) + RESEARCH_WAIT, f"waiting for company research ({research_needed['name']})")

    ctx.log(f"Drafting {kind.replace('_', ' ')} for {contact_label} at {company_label} ({strategy}, {channel})",
            entity_type="contact", entity_id=contact_id)
    draft = _generate(llm, user_msg)
    msg = _to_message(draft, base)
    report = _qa(ctx, msg, profile, llm)
    regenerated = False
    if report["status"] == "failed":
        ctx.log(f"Draft failed QA ({report['counts']['error']} errors) — regenerating once", level="warn",
                entity_type="contact", entity_id=contact_id)
        draft2 = _generate(llm, user_msg, feedback=error_messages(report), previous=draft)
        msg2 = _to_message(draft2, base)
        report2 = _qa(ctx, msg2, profile, llm)
        regenerated = True
        if report2["counts"]["error"] <= report["counts"]["error"]:
            draft, msg, report = draft2, msg2, report2
    child: OutreachMessage | None = None
    if (msg.channel == Channel.LINKEDIN.value and kind in FIRST_TOUCH_KINDS
            and draft.linkedin_followup_message.strip()):
        child = OutreachMessage(
            **{**base, "kind": OutreachKind.FOLLOW_UP.value, "parent_id": None},
            subject=None, body=draft.linkedin_followup_message.strip(),
            personalization_evidence=list(msg.personalization_evidence), status=OutreachStatus.NEEDS_REVIEW.value,
        )
        _qa(ctx, child, profile, llm)
    for note in notes:
        report["issues"].append({"severity": "info", "message": note, "location": "research"})
        report["counts"]["info"] = report["counts"].get("info", 0) + 1

    with ctx.session() as s:
        contact = s.get(Contact, contact_id)
        prefs = get_section(s, "automation", AutomationPrefs)
        application = s.get(Application, base["application_id"]) if base["application_id"] else None
        try:  # re-check inside the write transaction (concurrent drafts)
            _check_guards(s, contact, kind, prefs, now, application)
        except _Skip as exc:
            skip = exc
        except DeferTask:
            pass  # cap reached by a concurrent draft: the LLM work is already done, keep it
        if skip is None:
            s.add(msg)
            s.flush()
            report["target"] = {**report.get("target", {}), "id": msg.id}
            msg.qa_report = dict(report)
            msg.qa_status = report["status"]
            if child is not None:
                child.parent_id = msg.id
                s.add(child)
            if kind in FIRST_TOUCH_KINDS and contact.crm_stage in (CRMStage.DISCOVERED.value,
                                                                   CRMStage.RESEARCHED.value):
                contact.crm_stage = CRMStage.OUTREACH_DRAFTED.value
            label = "Outreach" if kind in FIRST_TOUCH_KINDS else "Follow-up"
            notify(
                "outreach_ready",
                f"{label} ready for review: {contact.name} ({contact.title or contact.role_category}) at "
                f"{company_label}",
                f"{msg.channel.title()} draft ({msg.strategy} strategy). QA: {report['status']}"
                + (" after one regeneration" if regenerated else "")
                + ". Review and edit before approving — nothing is sent without your approval.",
                severity=Severity.IMPORTANT, entity_type="outreach", entity_id=msg.id,
                action_url=f"/approvals?outreach={msg.id}", dedupe_key=f"outreach_ready:{contact_id}:{kind}",
                db=s,
            )
            outreach_id, child_id = msg.id, (child.id if child is not None else None)
    if skip is not None:
        ctx.log(f"Outreach draft discarded for {contact_label}: {skip.detail}", entity_type="contact",
                entity_id=contact_id)
        return {"skipped": skip.reason, "detail": skip.detail, **skip.extra}
    ctx.log(f"{kind.replace('_', ' ').capitalize()} for {contact_label} ready for review (QA {report['status']})",
            level="success" if report["status"] != "failed" else "warn", entity_type="outreach",
            entity_id=outreach_id)
    return {"outreach_id": outreach_id, "linkedin_followup_id": child_id, "channel": base["channel"],
            "kind": kind, "strategy": base["strategy"], "qa_status": report["status"], "regenerated": regenerated}
