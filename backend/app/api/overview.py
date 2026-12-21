"""Overview dashboard: KPIs, funnel, 30-day series, top opportunities, follow-ups, agents, costs, setup."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.activity import agents_status
from app.api.deps import DB, CurrentUser
from app.api.misc import day_start, last_days, spend_since
from app.api.settings import integration_configured
from app.core.settings_store import BudgetPrefs, ScoringPrefs, get_section
from app.models import (
    ACTIVE_APPLICATION_STATUSES,
    CATEGORY_RANK,
    AgentEvent,
    Application,
    ApplicationStatus,
    Contact,
    Correspondence,
    CorrespondenceClass,
    CRMStage,
    HumanRequest,
    HumanRequestStatus,
    Job,
    JobCategory,
    JobStage,
    OutreachMessage,
    OutreachStatus,
)
from app.schemas.builders import HIDDEN_STAGES, job_summaries
from app.schemas.ops import AgentEventOut, OverviewOut

router = APIRouter(prefix="/api", tags=["overview"])

S = ApplicationStatus
C = CorrespondenceClass
RESPONDED_STATUSES = {S.RECRUITER_RESPONSE, S.INTERVIEW, S.TECHNICAL_ASSESSMENT, S.FINAL_INTERVIEW, S.OFFER, S.REJECTED}
INTERVIEW_STATUSES = {S.INTERVIEW, S.TECHNICAL_ASSESSMENT, S.FINAL_INTERVIEW, S.OFFER}
RESPONSE_CLASSES = (C.INTERVIEW_INVITE.value, C.ASSESSMENT.value, C.OFFER.value, C.REJECTION.value,
                    C.RECRUITER_REPLY.value, C.REFERRAL.value, C.SCHEDULING.value)
INTERVIEW_CLASSES = {C.INTERVIEW_INVITE.value, C.ASSESSMENT.value, C.SCHEDULING.value, C.OFFER.value}
RELEVANT_STAGES = (JobStage.QUALIFIED.value, JobStage.HIGH_PRIORITY.value)
NOT_OPPORTUNITY = (*HIDDEN_STAGES, JobStage.SKIPPED.value, JobStage.EXPIRED.value)
FUNNEL_LABELS = {
    "discovered": "Discovered", "qualified": "Qualified", "high_priority": "High priority", "prepared": "Prepared",
    "approved": "Approved", "submitted": "Submitted", "responded": "Responded", "interview": "Interview",
    "offer": "Offer",
}


def _count(db: DB, *conds) -> int:  # noqa: ANN002
    return int(db.scalar(select(func.count()).where(*conds)) or 0)


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


@router.get("/overview", response_model=OverviewOut)
def overview(db: DB, user: CurrentUser) -> OverviewOut:
    now = datetime.now(UTC)
    scoring = get_section(db, "scoring", ScoringPrefs)
    budgets = get_section(db, "budgets", BudgetPrefs)
    window_days = last_days(30, now)
    window_start = day_start(now) - timedelta(days=29)
    not_dup = Job.stage != JobStage.DUPLICATE.value
    visible = (Job.is_active.is_(True), Job.stage.notin_(HIDDEN_STAGES))

    # --- jobs -------------------------------------------------------------------------------------------------
    categories = dict(db.execute(select(Job.category, func.count(Job.id)).where(*visible).group_by(Job.category)).all())
    stage_counts = dict(db.execute(select(Job.stage, func.count(Job.id)).group_by(Job.stage)).all())
    jobs_total = int(db.scalar(select(func.count(Job.id)).where(not_dup)) or 0)
    jobs_new_7d = int(db.scalar(select(func.count(Job.id)).where(not_dup, Job.discovered_at >= now - timedelta(days=7)))
                      or 0)
    high_quality = int(db.scalar(select(func.count(Job.id)).where(*visible, Job.priority_score >= scoring.high_priority_min))
                       or 0)

    # --- applications & responses --------------------------------------------------------------------------------
    app_status = dict(db.execute(select(Application.status, func.count(Application.id)).group_by(Application.status)).all())
    submitted_apps = dict(db.execute(select(Application.id, Application.status)
                                     .where(Application.submitted_at.is_not(None))).all())
    reply_classes: dict[int, set[str]] = {}
    for app_id, cls in db.execute(
            select(Correspondence.application_id, Correspondence.classification).where(
                Correspondence.direction == "inbound", Correspondence.application_id.is_not(None),
                Correspondence.classification.in_(RESPONSE_CLASSES)).distinct()):
        reply_classes.setdefault(app_id, set()).add(cls)
    responded = sum(1 for a, s in submitted_apps.items() if s in RESPONDED_STATUSES or a in reply_classes)
    reached_interview = sum(1 for a, s in submitted_apps.items()
                            if s in INTERVIEW_STATUSES or reply_classes.get(a, set()) & INTERVIEW_CLASSES)
    offers = sum(1 for a, s in submitted_apps.items() if s == S.OFFER or C.OFFER.value in reply_classes.get(a, set()))
    submitted = len(submitted_apps)
    prepared_total = _count(db, Application.prepared_at.is_not(None))
    approved_total = _count(db, Application.approved_at.is_not(None))

    # --- 30-day series (bucketed in Python: portable across SQLite / PostgreSQL) ---------------------------------------
    discovered_by_day: Counter = Counter()
    relevant_by_day: Counter = Counter()
    for ts, stage in db.execute(select(Job.discovered_at, Job.stage).where(not_dup, Job.discovered_at >= window_start)):
        day = ts.astimezone(UTC).date()
        discovered_by_day[day] += 1
        if stage in RELEVANT_STAGES:
            relevant_by_day[day] += 1
    prepared_by_day = Counter(ts.astimezone(UTC).date() for ts in db.scalars(
        select(Application.prepared_at).where(Application.prepared_at >= window_start)))
    submitted_by_day = Counter(ts.astimezone(UTC).date() for ts in db.scalars(
        select(Application.submitted_at).where(Application.submitted_at >= window_start)))
    responses_by_day = Counter(ts.astimezone(UTC).date() for ts in db.scalars(
        select(Correspondence.occurred_at).where(Correspondence.direction == "inbound",
                                                 Correspondence.classification.in_(RESPONSE_CLASSES),
                                                 Correspondence.occurred_at >= window_start)))

    # --- lists -------------------------------------------------------------------------------------------------------------
    top_jobs = db.scalars(
        select(Job).outerjoin(Application, Application.job_id == Job.id)
        .where(Application.id.is_(None), Job.is_active.is_(True), Job.stage.notin_(NOT_OPPORTUNITY),
               Job.priority_score.is_not(None), Job.duplicate_of_id.is_(None))
        .order_by(Job.priority_score.desc(), Job.id.desc()).limit(8)
    ).all()
    followups = [
        {"type": "application", "id": aid, "title": f"{title} — {company}", "due_at": due}
        for aid, title, company, due in db.execute(
            select(Application.id, Job.title, Job.company_name, Application.next_follow_up_at)
            .join(Job, Job.id == Application.job_id)
            .where(Application.next_follow_up_at.is_not(None),
                   Application.status.in_([s.value for s in ACTIVE_APPLICATION_STATUSES]))
            .order_by(Application.next_follow_up_at).limit(10))
    ] + [
        {"type": "contact", "id": cid, "title": name, "due_at": due}
        for cid, name, due in db.execute(
            select(Contact.id, Contact.name, Contact.next_follow_up_at)
            .where(Contact.next_follow_up_at.is_not(None), Contact.do_not_contact.is_(False),
                   Contact.crm_stage.notin_((CRMStage.CLOSED.value, CRMStage.DO_NOT_CONTACT.value)))
            .order_by(Contact.next_follow_up_at).limit(10))
    ]
    followups = sorted(followups, key=lambda f: f["due_at"])[:10]
    recent = db.scalars(select(AgentEvent).order_by(AgentEvent.id.desc()).limit(15)).all()

    return OverviewOut.model_validate({
        "kpis": {
            "jobs_total": jobs_total,
            "jobs_new_7d": jobs_new_7d,
            "high_quality": high_quality,
            "relocation": sum(categories.get(c.value, 0) for c in (JobCategory.RELOCATION_VISA,
                                                                    JobCategory.REMOTE_TO_RELOCATION)),
            "international_remote": sum(categories.get(c.value, 0) for c in (JobCategory.REMOTE_PK_ELIGIBLE,
                                                                              JobCategory.CONTRACTOR)),
            "awaiting_approval": int(app_status.get(S.NEEDS_REVIEW.value, 0)),
            "submitted": submitted,
            "recruiters": _count(db, Contact.id.is_not(None)),
            "outreach_awaiting_approval": _count(db, OutreachMessage.status == OutreachStatus.NEEDS_REVIEW.value),
            "interviews": reached_interview,
            "offers": offers,
            "response_rate": _ratio(responded, submitted),
            "conversion_rate": _ratio(reached_interview, submitted),
        },
        "categories": [{"category": c, "count": n} for c, n in
                       sorted(categories.items(), key=lambda kv: (CATEGORY_RANK.get(kv[0], 99), kv[0]))],
        "funnel": [{"stage": k, "label": FUNNEL_LABELS[k], "count": v} for k, v in {
            "discovered": jobs_total,
            "qualified": int(stage_counts.get(JobStage.QUALIFIED.value, 0) + stage_counts.get(JobStage.HIGH_PRIORITY.value, 0)),
            "high_priority": int(stage_counts.get(JobStage.HIGH_PRIORITY.value, 0)),
            "prepared": prepared_total,
            "approved": approved_total,
            "submitted": submitted,
            "responded": responded,
            "interview": reached_interview,
            "offer": offers,
        }.items()],
        "discovery_timeseries": [{"date": d.isoformat(), "discovered": discovered_by_day[d], "relevant": relevant_by_day[d]}
                                 for d in window_days],
        "applications_timeseries": [{"date": d.isoformat(), "prepared": prepared_by_day[d],
                                     "submitted": submitted_by_day[d], "responses": responses_by_day[d]}
                                    for d in window_days],
        "top_opportunities": job_summaries(db, top_jobs, refs={}),
        "upcoming_followups": followups,
        "recent_activity": [AgentEventOut.model_validate(e) for e in recent],
        "agents": agents_status(db),
        "costs": {
            "today_usd": spend_since(db, day_start(now)),
            "month_usd": spend_since(db, day_start(now).replace(day=1)),
            "daily_budget_usd": budgets.daily_llm_usd,
            "monthly_budget_usd": budgets.monthly_llm_usd,
        },
        "setup": {
            "llm_configured": integration_configured("anthropic"),
            "email_configured": integration_configured("smtp"),
            "inbox_configured": integration_configured("imap"),
            "telegram_configured": integration_configured("telegram"),
            "open_confirmations": _count(db, HumanRequest.status == HumanRequestStatus.OPEN.value,
                                         HumanRequest.answer_target.like("profile.confirmation:%")),
        },
    })
