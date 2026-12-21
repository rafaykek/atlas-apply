"""Career Strategy agent: weekly deterministic pipeline metrics + grounded recommendations.

``strategy.weekly`` {days?: int (default 7)} ⇒ ``StrategyReport``. Metrics are computed in SQL/Python
(``compute_metrics``); rule-based recommendations always exist. With Claude, the summary and recommendations
are rewritten from the metrics only — each recommendation must cite metric keys that exist (``metric_refs``),
otherwise it is discarded. Sparse data is stated explicitly.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.prompts.strategy import STRATEGY_INSTRUCTIONS
from app.core.activity import notify
from app.core.settings_store import ModelPrefs, ScoringPrefs, SearchPrefs, get_section
from app.core.untrusted import wrap
from app.models import (
    Application,
    Contact,
    Correspondence,
    Job,
    JobStage,
    OutreachMessage,
    OutreachStatus,
    Severity,
    StrategyReport,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.registry import task

COHORT_DAYS = 90
SOURCE_WINDOW_DAYS = 30
MIN_SUBMISSIONS_FOR_RATES = 10
MIN_GROUP_FOR_RATE = 5
RESPONSE_CLASSES = {"recruiter_reply", "interview_invite", "assessment", "offer", "rejection", "scheduling",
                    "referral"}
INTERVIEW_CLASSES = {"interview_invite", "assessment"}
RESPONDED_STATUSES = {"recruiter_response", "interview", "technical_assessment", "final_interview", "offer",
                      "rejected"}
INTERVIEW_STATUSES = {"interview", "technical_assessment", "final_interview", "offer"}


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def _inc(d: dict[str, int], key: Any) -> None:
    d[str(key or "unknown")] = d.get(str(key or "unknown"), 0) + 1


def compute_metrics(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """Deterministic metrics for the period [start, end) plus trailing cohorts for rates."""
    scoring = get_section(db, "scoring", ScoringPrefs)
    cohort_start = end - timedelta(days=COHORT_DAYS)
    source_start = end - timedelta(days=SOURCE_WINDOW_DAYS)

    # -- discovery (period) ----------------------------------------------------------------------------
    jobs = db.scalars(select(Job).where(Job.discovered_at >= start, Job.discovered_at < end)).all()
    disc = {"total": len(jobs), "by_category": {}, "by_source": {}, "by_country": {}, "by_role_family": {}}
    for j in jobs:
        _inc(disc["by_category"], j.category)
        _inc(disc["by_source"], j.source)
        _inc(disc["by_role_family"], j.role_family)
        for c in (j.countries or ["none"]):
            _inc(disc["by_country"], c)
    qualified = sum(1 for j in jobs if j.stage in (JobStage.QUALIFIED.value, JobStage.HIGH_PRIORITY.value))
    high = sum(1 for j in jobs if j.stage == JobStage.HIGH_PRIORITY.value)

    def _count_apps(col) -> int:  # noqa: ANN001
        return len(db.scalars(select(Application.id).where(col >= start, col < end)).all())

    corr = db.scalars(select(Correspondence).where(Correspondence.direction == "inbound",
                                                   Correspondence.occurred_at >= start,
                                                   Correspondence.occurred_at < end)).all()
    funnel = {
        "discovered": len(jobs), "qualified": qualified, "high_priority": high,
        "filtered_out": sum(1 for j in jobs if j.stage == JobStage.FILTERED_OUT.value),
        "prepared": _count_apps(Application.prepared_at), "approved": _count_apps(Application.approved_at),
        "submitted": _count_apps(Application.submitted_at),
        "responses": sum(1 for c in corr if c.classification in RESPONSE_CLASSES),
        "interviews": sum(1 for c in corr if c.classification in INTERVIEW_CLASSES),
        "offers": sum(1 for c in corr if c.classification == "offer"),
        "rejections": sum(1 for c in corr if c.classification == "rejection"),
    }

    # -- cohort: applications submitted in the trailing window -------------------------------------------
    rows = db.execute(select(Application, Job).join(Job, Job.id == Application.job_id)
                      .where(Application.submitted_at >= cohort_start, Application.submitted_at < end)).all()
    app_ids = [a.id for a, _ in rows]
    classes_by_app: dict[int, set[str]] = defaultdict(set)
    if app_ids:
        for c in db.scalars(select(Correspondence).where(Correspondence.application_id.in_(app_ids),
                                                         Correspondence.direction == "inbound")).all():
            classes_by_app[c.application_id].add(c.classification)
    groups: dict[str, dict[str, dict[str, int]]] = {k: defaultdict(lambda: {"submitted": 0, "responded": 0,
                                                                            "interviewed": 0})
                                                    for k in ("by_category", "by_country", "by_source",
                                                              "by_role_family")}
    totals = {"submitted": 0, "responded": 0, "interviewed": 0, "offered": 0, "rejected": 0}
    priorities, matches = [], []
    for app, job in rows:
        cls = classes_by_app.get(app.id, set())
        responded = app.status in RESPONDED_STATUSES or bool(cls & RESPONSE_CLASSES)
        interviewed = app.status in INTERVIEW_STATUSES or bool(cls & INTERVIEW_CLASSES)
        totals["submitted"] += 1
        totals["responded"] += responded
        totals["interviewed"] += interviewed
        totals["offered"] += app.status == "offer" or "offer" in cls
        totals["rejected"] += app.status == "rejected"
        if job.priority_score is not None:
            priorities.append(job.priority_score)
        if job.match_score is not None:
            matches.append(job.match_score)
        keys = {"by_category": [job.category], "by_source": [job.source], "by_role_family": [job.role_family],
                "by_country": job.countries or ["none"]}
        for gname, values in keys.items():
            for v in values:
                g = groups[gname][str(v or "unknown")]
                g["submitted"] += 1
                g["responded"] += responded
                g["interviewed"] += interviewed
    cohort: dict[str, Any] = {
        "window_days": COHORT_DAYS, **totals,
        "response_rate": _rate(totals["responded"], totals["submitted"]),
        "interview_rate": _rate(totals["interviewed"], totals["submitted"]),
        "avg_priority_applied": round(sum(priorities) / len(priorities), 1) if priorities else None,
        "avg_match_applied": round(sum(matches) / len(matches), 1) if matches else None,
    }
    for gname, g in groups.items():
        cohort[gname] = {k: {**v, "response_rate": _rate(v["responded"], v["submitted"]),
                             "interview_rate": _rate(v["interviewed"], v["submitted"])} for k, v in g.items()}

    # -- missing skills in high-priority jobs + source quality (trailing 30 days) ---------------------------
    recent = db.scalars(select(Job).where(Job.discovered_at >= source_start, Job.discovered_at < end)).all()
    missing: Counter[str] = Counter()
    hp_jobs = [j for j in recent if j.stage == JobStage.HIGH_PRIORITY.value
               or (j.priority_score or 0) >= scoring.high_priority_min]
    for j in hp_jobs:
        for s in (j.match_explanation or {}).get("missing_skills") or []:
            if isinstance(s, str) and s.strip():
                missing[s.strip().lower()] += 1
    by_source: dict[str, list[Job]] = defaultdict(list)
    for j in recent:
        by_source[j.source].append(j)
    applied_job_ids = set(db.scalars(select(Application.job_id).where(Application.submitted_at.is_not(None))).all())
    source_quality = []
    for src, js in by_source.items():
        pr = [j.priority_score for j in js if j.priority_score is not None]
        ms = [j.match_score for j in js if j.match_score is not None]
        source_quality.append({
            "source": src, "jobs": len(js), "high_priority": sum(1 for j in js if j in hp_jobs),
            "avg_priority": round(sum(pr) / len(pr), 1) if pr else None,
            "avg_match": round(sum(ms) / len(ms), 1) if ms else None,
            "applied": sum(1 for j in js if j.id in applied_job_ids),
        })
    source_quality.sort(key=lambda r: (r["high_priority"], r["avg_priority"] or 0), reverse=True)

    # -- outreach ---------------------------------------------------------------------------------------------
    sent = db.scalars(select(OutreachMessage).where(OutreachMessage.sent_at >= cohort_start,
                                                    OutreachMessage.sent_at < end)).all()
    first_sent: dict[int, datetime] = {}
    strategy_of: dict[int, str] = {}
    for m in sent:
        if m.contact_id and (m.contact_id not in first_sent or m.sent_at < first_sent[m.contact_id]):
            first_sent[m.contact_id] = m.sent_at
            strategy_of[m.contact_id] = m.strategy or "unknown"
    replied: set[int] = set()
    for cid, ts in first_sent.items():
        contact = db.get(Contact, cid)
        inbound = db.scalar(select(Correspondence.id).where(Correspondence.contact_id == cid,
                                                            Correspondence.direction == "inbound",
                                                            Correspondence.occurred_at >= ts).limit(1))
        if inbound is not None or (contact and contact.last_response_at and contact.last_response_at >= ts):
            replied.add(cid)
    by_strategy: dict[str, dict[str, Any]] = defaultdict(lambda: {"contacted": 0, "replied": 0})
    for cid, strat in strategy_of.items():
        by_strategy[strat]["contacted"] += 1
        by_strategy[strat]["replied"] += cid in replied
    outreach = {
        "window_days": COHORT_DAYS, "messages_sent": len(sent), "contacts_contacted": len(first_sent),
        "contacts_replied": len(replied), "reply_rate": _rate(len(replied), len(first_sent)),
        "by_strategy": {k: {**v, "reply_rate": _rate(v["replied"], v["contacted"])} for k, v in by_strategy.items()},
        "drafted_in_period": len(db.scalars(select(OutreachMessage.id).where(
            OutreachMessage.created_at >= start, OutreachMessage.created_at < end)).all()),
        "sent_in_period": sum(1 for m in sent if m.sent_at >= start),
        "awaiting_review": len(db.scalars(select(OutreachMessage.id).where(
            OutreachMessage.status == OutreachStatus.NEEDS_REVIEW.value)).all()),
    }

    # -- user feedback -------------------------------------------------------------------------------------------
    rated = db.scalars(select(Job).where(Job.user_rating.is_not(None), Job.updated_at >= cohort_start)).all()
    fb: dict[str, Any] = {"window_days": COHORT_DAYS, "liked": sum(1 for j in rated if j.user_rating > 0),
                          "disliked": sum(1 for j in rated if j.user_rating < 0)}
    for gname, attr in (("by_category", "category"), ("by_source", "source"), ("by_role_family", "role_family")):
        g: dict[str, dict[str, int]] = defaultdict(lambda: {"liked": 0, "disliked": 0})
        for j in rated:
            key = str(getattr(j, attr) or "unknown")
            g[key]["liked" if j.user_rating > 0 else "disliked"] += 1 if j.user_rating else 0
        fb[gname] = dict(g)

    notes = []
    if not jobs:
        notes.append("No jobs were discovered in this period.")
    if totals["submitted"] < MIN_SUBMISSIONS_FOR_RATES:
        notes.append(f"Only {totals['submitted']} application(s) submitted in the last {COHORT_DAYS} days — response "
                     f"and interview rates are not yet meaningful (need at least {MIN_SUBMISSIONS_FOR_RATES}).")
    if not first_sent:
        notes.append("No outreach has been sent yet, so there is no reply-rate signal.")
    if not rated:
        notes.append("No job ratings (thumbs up/down) yet — rating jobs helps calibrate scoring.")
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": round((end - start).days)},
        "discovery": disc, "funnel": funnel, "cohort": cohort,
        "missing_skills_high_priority": [{"skill": k, "count": v} for k, v in missing.most_common(10)],
        "high_priority_jobs_30d": len(hp_jobs),
        "source_quality": source_quality, "outreach": outreach, "feedback": fb,
        "data_sufficiency": {"sufficient": totals["submitted"] >= MIN_SUBMISSIONS_FOR_RATES and bool(jobs),
                             "notes": notes},
    }


def flatten_keys(value: Any, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            keys.add(key)
            keys |= flatten_keys(v, key)
    return keys


def deterministic_recommendations(m: dict[str, Any]) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    f, cohort = m["funnel"], m["cohort"]
    if m["high_priority_jobs_30d"] and f["submitted"] == 0:
        recs.append({"title": "Act on high-priority jobs",
                     "detail": f"{m['high_priority_jobs_30d']} high-priority job(s) in the last 30 days but no "
                               "application was submitted this period.",
                     "action": "Review and approve prepared applications in the Approval Center",
                     "metric_refs": ["high_priority_jobs_30d", "funnel.submitted"]})
    for row in m["source_quality"]:
        if row["jobs"] >= 20 and row["high_priority"] == 0:
            recs.append({"title": f"Reconsider source '{row['source']}'",
                         "detail": f"{row['jobs']} jobs in 30 days, none high priority "
                                   f"(average priority {row['avg_priority']}).",
                         "action": f"Disable or narrow '{row['source']}' in Settings → Sources",
                         "metric_refs": ["source_quality"]})
    top = [s for s in m["missing_skills_high_priority"] if s["count"] >= 3][:3]
    if top:
        names = ", ".join(f"{s['skill']} ({s['count']})" for s in top)
        recs.append({"title": "Address recurring skill gaps",
                     "detail": f"Most frequent missing skills in high-priority jobs: {names}. If you have real "
                               "experience with any of them, add it to your knowledge base; otherwise emphasise "
                               "related verified experience or learn it.",
                     "action": "Update the knowledge base only with real experience; consider a learning plan",
                     "metric_refs": ["missing_skills_high_priority"]})
    for gname, label in (("by_category", "category"), ("by_country", "country")):
        for key, g in (cohort.get(gname) or {}).items():
            if g["submitted"] >= MIN_GROUP_FOR_RATE and g["responded"] == 0:
                recs.append({"title": f"No responses for {label} '{key}'",
                             "detail": f"{g['submitted']} applications in the last {COHORT_DAYS} days with no "
                                       "response.",
                             "action": f"Lower the weight of {label} '{key}' or change the approach there",
                             "metric_refs": [f"cohort.{gname}.{key}.response_rate"]})
    o = m["outreach"]
    if o["contacts_contacted"] >= 5 and (o["reply_rate"] or 0) < 0.1:
        recs.append({"title": "Outreach gets few replies",
                     "detail": f"{o['contacts_replied']} of {o['contacts_contacted']} contacted people replied.",
                     "action": "Prefer engineers/managers with strong evidence; tighten first lines",
                     "metric_refs": ["outreach.reply_rate", "outreach.by_strategy"]})
    if o["awaiting_review"] >= 5:
        recs.append({"title": "Outreach drafts are waiting",
                     "detail": f"{o['awaiting_review']} outreach drafts await your review.",
                     "action": "Review drafts in the Approval Center", "metric_refs": ["outreach.awaiting_review"]})
    for key, g in (m["feedback"].get("by_source") or {}).items():
        if g["disliked"] >= 5 and g["disliked"] > 2 * g["liked"]:
            recs.append({"title": f"You often dislike jobs from '{key}'",
                         "detail": f"{g['disliked']} thumbs-down vs {g['liked']} thumbs-up.",
                         "action": f"Down-rank or disable '{key}'", "metric_refs": [f"feedback.by_source.{key}"]})
    return recs


def deterministic_summary(m: dict[str, Any]) -> str:
    f, c, o = m["funnel"], m["cohort"], m["outreach"]
    days = m["period"]["days"]
    parts = [
        f"Last {days} days: {f['discovered']} jobs discovered ({f['qualified']} qualified, {f['high_priority']} high "
        f"priority), {f['prepared']} applications prepared, {f['approved']} approved, {f['submitted']} submitted; "
        f"{f['responses']} responses, {f['interviews']} interview/assessment invitations, {f['offers']} offers, "
        f"{f['rejections']} rejections.",
        f"Outreach: {o['drafted_in_period']} drafted, {o['sent_in_period']} sent.",
    ]
    if c["response_rate"] is not None:
        parts.append(f"Last {COHORT_DAYS} days: {c['submitted']} submitted, response rate {c['response_rate']:.0%}, "
                     f"interview rate {c['interview_rate']:.0%}.")
    if not m["data_sufficiency"]["sufficient"]:
        parts.append("Data is insufficient for firm conclusions: " + " ".join(m["data_sufficiency"]["notes"]))
    return " ".join(parts)


class StrategyRecommendation(BaseModel):
    title: str
    detail: str
    action: str
    metric_refs: list[str]


class StrategyAdvice(BaseModel):
    summary: str
    recommendations: list[StrategyRecommendation]


def grounded(recs: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep only recommendations whose metric_refs exist in the metrics (refs are pruned to valid ones)."""
    keys = flatten_keys(metrics)
    out = []
    for r in recs:
        refs = [ref for ref in r.get("metric_refs") or [] if ref in keys]
        if refs:
            out.append({**r, "metric_refs": refs})
    return out


@task(kinds.STRATEGY_WEEKLY, agent="strategy", concurrency=1, timeout_s=900)
def strategy_weekly(ctx: TaskContext, payload: dict) -> dict:
    """Weekly career strategy analysis (deterministic metrics + grounded recommendations)."""
    end = datetime.now(UTC)
    days = int(payload.get("days") or 7)
    start = end - timedelta(days=days)
    with ctx.session() as s:
        recent = s.scalar(select(StrategyReport).where(StrategyReport.created_at >= end - timedelta(minutes=10))
                          .order_by(StrategyReport.created_at.desc()).limit(1))
        if recent is not None and not payload.get("force"):
            return {"report_id": recent.id, "skipped": "recent_report_exists"}
        metrics = compute_metrics(s, start, end)
        search = get_section(s, "search", SearchPrefs)
        scoring = get_section(s, "scoring", ScoringPrefs)
        model_name = get_section(s, "models", ModelPrefs).for_agent("strategy").model
    recs = deterministic_recommendations(metrics)
    summary = deterministic_summary(metrics)
    method, model = "deterministic", None
    llm = ctx.llm
    if llm.available():
        settings_ctx = {"target_titles": search.target_titles, "priority_countries": search.priority_countries,
                        "priority_weights": scoring.priority_weights, "category_values": scoring.category_values,
                        "high_priority_min": scoring.high_priority_min}
        user = ("METRICS (JSON)\n" + wrap(json.dumps(metrics, ensure_ascii=False, default=str), "atlas-metrics")
                + "\n\nCURRENT SETTINGS\n" + json.dumps(settings_ctx, ensure_ascii=False)
                + "\n\nRULE-BASED OBSERVATIONS\n" + json.dumps(recs, ensure_ascii=False))
        try:
            advice = llm.structured(purpose="strategy.weekly", instructions=STRATEGY_INSTRUCTIONS, user=user,
                                    schema=StrategyAdvice)
        except Exception as exc:  # noqa: BLE001 - budget/refusal: keep the deterministic report
            ctx.log(f"Claude strategy analysis unavailable ({type(exc).__name__}); deterministic report only",
                    level="warn")
        else:
            llm_recs = grounded([r.model_dump() for r in advice.recommendations], metrics)
            dropped = len(advice.recommendations) - len(llm_recs)
            if dropped:
                ctx.log(f"Discarded {dropped} recommendation(s) not grounded in the metrics", level="warn")
            if llm_recs and advice.summary.strip():
                recs, method, model = llm_recs, "llm", model_name
                summary = advice.summary.strip()
                if not metrics["data_sufficiency"]["sufficient"] and "insufficient" not in summary.lower():
                    summary += " (Data is still insufficient for firm conclusions.)"
    with ctx.session() as s:
        report = StrategyReport(period_start=start, period_end=end, metrics=metrics, summary=summary,
                                recommendations=recs, method=method, model=model)
        s.add(report)
        s.flush()
        notify("strategy_report", "Weekly strategy report ready", summary[:500], severity=Severity.INFO,
               entity_type="strategy_report", entity_id=report.id, action_url=f"/?strategy_report={report.id}",
               dedupe_key=f"strategy:{report.id}", db=s)
        report_id = report.id
    ctx.log(f"Strategy report ready ({method}, {len(recs)} recommendation(s))", level="success",
            entity_type="strategy_report", entity_id=report_id)
    return {"report_id": report_id, "method": method, "recommendations": len(recs)}
