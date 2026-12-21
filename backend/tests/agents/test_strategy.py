"""Strategy agent: deterministic metrics, grounded recommendations, LLM path with FakeLLM."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.agents.strategy import compute_metrics, deterministic_recommendations, grounded, strategy_weekly
from app.models.tables import (
    Application,
    Contact,
    Correspondence,
    Job,
    Notification,
    OutreachMessage,
    StrategyReport,
)
from tests.conftest import FakeLLM, make_ctx

END = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _job(db, n: int, discovered: datetime, **kw) -> Job:
    job = Job(company_name=f"Co {n}", source=kw.pop("source", "greenhouse"), source_job_id=str(n),
              title="AI Engineer", discovered_at=discovered, **kw)
    db.add(job)
    db.flush()
    return job


def _seed(db, end: datetime) -> None:
    # 3 high-priority jobs discovered this week, all missing Kubernetes.
    for i in range(3):
        _job(db, i, end - timedelta(days=2), stage="high_priority", priority_score=82, match_score=75,
             category="relocation_visa", countries=["DE"],
             match_explanation={"missing_skills": ["Kubernetes", "Go"] if i else ["kubernetes"]})
    _job(db, 3, end - timedelta(days=3), stage="filtered_out", source="remoteok", priority_score=20)
    # 6 relocation applications submitted ~2 months ago with no response, 1 remote one with an interview.
    for i in range(6):
        j = _job(db, 10 + i, end - timedelta(days=70), category="relocation_visa", countries=["NL"])
        db.add(Application(job_id=j.id, status="submitted", submitted_at=end - timedelta(days=60)))
    j = _job(db, 20, end - timedelta(days=40), category="remote_pk_eligible", countries=["US"])
    app = Application(job_id=j.id, status="interview", submitted_at=end - timedelta(days=5))
    db.add(app)
    db.flush()
    db.add(Correspondence(direction="inbound", application_id=app.id, classification="interview_invite",
                          occurred_at=end - timedelta(days=1)))
    c = Contact(name="Sam", role_category="founder", last_response_at=end - timedelta(days=3))
    db.add(c)
    db.flush()
    db.add(OutreachMessage(contact_id=c.id, kind="initial", status="sent", strategy="founder", body="x",
                           sent_at=end - timedelta(days=6)))
    db.commit()


def test_compute_metrics_on_seeded_data(db):
    _seed(db, END)
    m = compute_metrics(db, END - timedelta(days=7), END)
    f = m["funnel"]
    assert (f["discovered"], f["high_priority"], f["filtered_out"], f["submitted"]) == (4, 3, 1, 1)
    assert (f["interviews"], f["responses"]) == (1, 1)
    assert m["cohort"]["submitted"] == 7 and m["cohort"]["responded"] == 1
    assert m["cohort"]["by_category"]["relocation_visa"]["submitted"] == 6
    assert m["cohort"]["by_category"]["relocation_visa"]["response_rate"] == 0
    assert m["missing_skills_high_priority"][0] == {"skill": "kubernetes", "count": 3}
    assert m["outreach"]["contacts_contacted"] == 1 and m["outreach"]["reply_rate"] == 1.0
    sq = {r["source"]: r for r in m["source_quality"]}
    assert sq["greenhouse"]["high_priority"] == 3 and sq["remoteok"]["high_priority"] == 0
    assert m["data_sufficiency"]["sufficient"] is False
    assert any("Only 7 application(s)" in n for n in m["data_sufficiency"]["notes"])

    recs = deterministic_recommendations(m)
    titles = [r["title"] for r in recs]
    assert "Address recurring skill gaps" in titles
    assert "No responses for category 'relocation_visa'" in titles
    assert grounded(recs, m) == recs  # every rule-based recommendation cites real metrics


def test_weekly_report_deterministic_with_sparse_data(db):
    out = strategy_weekly(make_ctx("strategy.weekly", "strategy"), {})  # empty DB, no Claude
    assert out["method"] == "deterministic"
    db.expire_all()
    report = db.get(StrategyReport, out["report_id"])
    assert report.method == "deterministic" and report.summary
    assert "No jobs were discovered in this period." in report.metrics["data_sufficiency"]["notes"]
    note = db.scalar(select(Notification).where(Notification.kind == "strategy_report"))
    assert note.title == "Weekly strategy report ready" and note.severity == "info"
    again = strategy_weekly(make_ctx("strategy.weekly", "strategy"), {})
    assert again == {"report_id": out["report_id"], "skipped": "recent_report_exists"}


def test_weekly_report_llm_recommendations_must_be_grounded(db):
    _seed(db, datetime.now(UTC))
    llm = FakeLLM({"strategy.weekly": {
        "summary": "One interview from seven applications; relocation applications to NL have had no response.",
        "recommendations": [
            {"title": "Revisit NL relocation applications", "detail": "6 submitted, 0 responses.",
             "action": "Lower the weight of NL", "metric_refs": ["cohort.by_category.relocation_visa.response_rate",
                                                                 "not.a.metric"]},
            {"title": "Apply to FAANG", "detail": "Big companies pay more.", "action": "Apply to FAANG",
             "metric_refs": ["made_up.metric"]},
        ]}})
    out = strategy_weekly(make_ctx("strategy.weekly", "strategy", llm=llm), {"force": True})
    assert out["method"] == "llm" and out["recommendations"] == 1
    assert "<untrusted" in llm.calls[0]["user"] or "atlas-metrics" in llm.calls[0]["user"]
    db.expire_all()
    report = db.get(StrategyReport, out["report_id"])
    assert [r["title"] for r in report.recommendations] == ["Revisit NL relocation applications"]
    assert report.recommendations[0]["metric_refs"] == ["cohort.by_category.relocation_visa.response_rate"]
    assert "insufficient" in report.summary.lower()  # sparse data caveat is always kept
