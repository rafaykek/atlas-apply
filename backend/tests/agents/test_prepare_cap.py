"""Daily preparation cap: automatic preparation is deferred once the cap is reached; queued work counts."""

from __future__ import annotations

import pytest

from app.core.settings_store import update_section
from app.models import Application, Job
from app.orchestrator import pipeline
from app.orchestrator.errors import DeferTask
from tests.conftest import make_ctx


def _job(db, n: int) -> Job:
    job = Job(source="greenhouse", source_job_id=f"acme:{n}", title="AI Engineer", company_name="Acme",
              fingerprint=f"fp-{n}", is_active=True, apply_url=f"https://boards.greenhouse.io/acme/jobs/{n}")
    db.add(job)
    db.flush()
    return job


def test_queued_preparations_count_towards_the_cap(db) -> None:
    for n in range(3):
        pipeline.request_application(_job(db, n).id, db=db)
    db.commit()
    assert pipeline.prepared_today(db) == 3
    assert pipeline.prepared_today(db, include_pending=False) == 0


def test_automatic_preparation_is_deferred_at_the_cap(db) -> None:
    from app.agents.application import prepare_application

    update_section(db, "automation", {"max_applications_prepared_per_day": 1})
    db.add(Application(job_id=_job(db, 1).id, status="needs_review"))
    target = _job(db, 2)
    db.commit()
    with pytest.raises(DeferTask) as exc:
        prepare_application(make_ctx("application.prepare", "application", {"job_id": target.id}),
                            {"job_id": target.id})
    assert "daily preparation cap" in str(exc.value.reason if hasattr(exc.value, "reason") else exc.value)


def test_auto_prepare_needs_a_good_match_not_just_priority(db) -> None:
    """Priority includes relocation/sponsor value; a poorly matched role at a sponsor is not drafted automatically."""
    from sqlalchemy import select

    from app.models import Task

    weak, strong = _job(db, 10), _job(db, 11)
    for job, match in ((weak, 66.0), (strong, 88.0)):
        job.stage, job.match_score, job.priority_score = "high_priority", match, 84.0
    db.commit()
    pipeline.on_job_scored(weak.id)
    pipeline.on_job_scored(strong.id)
    db.expire_all()
    prepared = {t.payload["job_id"] for t in db.scalars(select(Task).where(Task.kind == "application.prepare"))}
    assert prepared == {strong.id}


def test_auto_prepare_spreads_across_companies(db) -> None:
    """At most max_auto_prepare_per_company open applications per employer are drafted automatically; queued
    preparations count, and a request you make yourself is never held back."""
    from sqlalchemy import select

    from app.agents.application import prepare_application
    from app.models import Company, Task

    big = Company(name="Bigco", normalized_name="bigco")
    db.add(big)
    db.flush()
    jobs = [_job(db, 20 + n) for n in range(4)]
    for job in jobs:
        job.company_id, job.company_name = big.id, "Bigco"
        job.stage, job.match_score, job.priority_score = "high_priority", 90.0, 90.0
    db.add(Application(job_id=jobs[0].id, status="needs_review"))
    db.commit()
    for job in jobs[1:]:
        pipeline.on_job_scored(job.id)
    db.expire_all()
    queued = {t.payload["job_id"] for t in db.scalars(select(Task).where(Task.kind == "application.prepare"))}
    assert queued == {jobs[1].id}  # 1 open + 1 queued = the default limit of 2
    assert pipeline.open_applications_at(db, big.id) == 2

    # Checked again when the task runs (several jobs can be scored at once)
    db.add(Application(job_id=jobs[1].id, status="drafting"))
    db.commit()
    res = prepare_application(make_ctx("application.prepare", "application", {"job_id": jobs[2].id}),
                              {"job_id": jobs[2].id})
    assert res["status"] == "skipped" and "automatic limit 2 per company" in res["reason"]
    assert db.scalar(select(Application).where(Application.job_id == jobs[2].id)) is None


def test_high_competition_jobs_get_a_limited_share_of_the_daily_drafts(db) -> None:
    """Household-name jobs are still drafted, but only max_high_competition_per_day of them a day; jobs at
    lesser-known employers keep the rest of the daily cap."""
    from sqlalchemy import select

    from app.models import Task

    update_section(db, "automation", {"max_high_competition_per_day": 1})
    crowded = [_job(db, 40 + n) for n in range(3)]
    quiet = _job(db, 50)
    for n, job in enumerate([*crowded, quiet]):
        job.company_name = f"Co{n}"  # different employers: the per-company limit isn't what's tested here
        job.stage, job.match_score, job.priority_score = "high_priority", 90.0, 90.0
        job.competition_score = 35.0 if job in crowded else 85.0
    db.commit()
    for job in [*crowded, quiet]:
        pipeline.on_job_scored(job.id)
    db.expire_all()
    queued = {t.payload["job_id"] for t in db.scalars(select(Task).where(Task.kind == "application.prepare"))}
    assert queued == {crowded[0].id, quiet.id}
    assert pipeline.high_competition_prepared_today(db) == 1
