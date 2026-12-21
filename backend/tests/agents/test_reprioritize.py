"""Re-ranking after a settings change: priorities are recomputed from stored match scores, without Claude."""

from __future__ import annotations

from sqlalchemy import select

from app.agents.matching import reprioritize_jobs
from app.core.settings_store import update_section
from app.models import Company, Job, Task


def _scored(db, n: int, company: Company, match: float = 85.0) -> Job:
    job = Job(source="greenhouse", source_job_id=f"x:{n}", title="AI Engineer", company_name=company.name,
              company_id=company.id, fingerprint=f"fp-r{n}", is_active=True, category="relocation_visa",
              countries=["DE"], stage="qualified", match_score=match, priority_score=50.0,
              apply_url=f"https://boards.greenhouse.io/x/jobs/{n}")
    db.add(job)
    db.flush()
    return job


def test_reprioritize_ranks_quieter_employers_higher_and_queues_newly_eligible(db):
    famous = Company(name="OpenAI", normalized_name="openai")
    quiet = Company(name="Quietco", normalized_name="quietco", size="11-50")
    db.add_all([famous, quiet])
    db.flush()
    big, small = _scored(db, 1, famous), _scored(db, 2, quiet)
    db.commit()

    stats = reprioritize_jobs()
    db.expire_all()
    assert stats["jobs"] == 2 and stats["changed"] == 2
    big, small = db.get(Job, big.id), db.get(Job, small.id)
    assert small.priority_score > big.priority_score
    assert small.competition_score > 80 > 40 > big.competition_score
    assert big.score_breakdown["priority"]["competition_level"] == "very_high"
    assert small.stage == "high_priority" and "re-ranked" in small.stage_reason
    queued = {t.payload["job_id"] for t in db.scalars(select(Task).where(Task.kind == "application.prepare"))}
    assert small.id in queued  # crossed the auto-prepare bar: prepared automatically (best first)

    # Turning competition off in Settings re-ranks again (the settings API enqueues this task)
    update_section(db, "scoring", {"priority_weights": {"match": 0.42, "category": 0.30, "competition": 0.0,
                                                        "compensation": 0.15, "company": 0.07, "freshness": 0.06}})
    db.commit()
    reprioritize_jobs()
    db.expire_all()
    assert abs(db.get(Job, small.id).priority_score - db.get(Job, big.id).priority_score) < 3


def test_settings_change_enqueues_a_rerank(client, db):
    r = client.put("/api/settings/scoring", json={"competition_famous_companies": ["Quietco"]})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.scalar(select(Task).where(Task.kind == "jobs.reprioritize")) is not None
