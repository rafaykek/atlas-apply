"""End-to-end discovery: source runs, company boards, closure detection and liveness (HTTP mocked with respx)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.agents.discovery import (
    discovery_company_board,
    discovery_run_all,
    discovery_source,
    jobs_verify_one,
    run_company_board,
)
from app.models import Application, ApplicationStatus, Company, Job, JobStage, Notification, SourceRun, Task
from app.orchestrator import kinds
from tests.conftest import make_ctx

GH = "https://boards-api.greenhouse.io/v1/boards"


@pytest.fixture(autouse=True)
def _fast_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import http

    monkeypatch.setattr(http.PoliteHttp, "_throttle", lambda self, host: None)
    monkeypatch.setattr(http.PoliteHttp, "_sleep_backoff", staticmethod(lambda attempt, retry_after=None: None))
    monkeypatch.setattr(http, "_http", None)


def _remoteok_payload() -> list[dict]:
    now = datetime.now(UTC).isoformat()
    base = {"date": now, "location": "Worldwide", "description": "<p>Python, LLMs, RAG pipelines.</p>"}
    return [
        {"legal": "API terms"},
        {**base, "id": "1001", "slug": "ai-1001", "company": "Nimbus Labs", "position": "Senior AI Engineer"},
        {**base, "id": "1002", "slug": "be-1002", "company": "Orbital", "position": "Backend Engineer (Python)"},
        {**base, "id": "1003", "slug": "ae-1003", "company": "Orbital", "position": "Account Executive"},
    ]


def _gh_job(job_id: int, title: str) -> dict:
    return {"id": job_id, "title": title, "company_name": "Acme AI", "location": {"name": "Remote"},
            "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{job_id}",
            "updated_at": datetime.now(UTC).isoformat(), "content": "&lt;p&gt;Build LLM agents.&lt;/p&gt;"}


def _qualify_tasks(db) -> list[Task]:
    return db.scalars(select(Task).where(Task.kind == kinds.QUALIFY_JOB)).all()


@respx.mock
def test_discovery_source_end_to_end_and_idempotent(db):
    route = respx.get("https://remoteok.com/api").mock(return_value=httpx.Response(200, json=_remoteok_payload()))
    payload = {"source": "remoteok"}
    result = discovery_source(make_ctx(kinds.DISCOVERY_SOURCE, "discovery", payload), payload)
    assert result["fetched"] == 3 and result["new_relevant"] == 2
    jobs = db.scalars(select(Job).where(Job.source == "remoteok")).all()
    assert {j.title for j in jobs} == {"Senior AI Engineer", "Backend Engineer (Python)"}  # irrelevant not stored
    assert all(j.stage == JobStage.DISCOVERED.value and j.is_active and j.company_id for j in jobs)
    run = db.scalar(select(SourceRun).where(SourceRun.source == "remoteok"))
    assert run.status == "ok" and run.fetched == 3 and run.finished_at is not None
    assert sorted(t.entity_id for t in _qualify_tasks(db)) == sorted(j.id for j in jobs)

    # a scheduled re-run within the source's min interval is skipped without any HTTP
    again = discovery_source(make_ctx(kinds.DISCOVERY_SOURCE, "discovery", payload), payload)
    assert "skipped" in again and route.call_count == 1
    # a forced re-run sees the same postings: nothing new, nothing queued twice
    forced = {"source": "remoteok", "force": True}
    rerun = discovery_source(make_ctx(kinds.DISCOVERY_SOURCE, "discovery", forced), forced)
    assert rerun["new_relevant"] == 0 and rerun["fetched"] == 3
    db.expire_all()
    assert db.scalar(select(func.count(Job.id)).where(Job.source == "remoteok")) == 2
    assert len(_qualify_tasks(db)) == 2
    assert db.scalar(select(func.count(SourceRun.id)).where(SourceRun.source == "remoteok")) == 2


@respx.mock
def test_company_board_closure_notifies_pending_application(db):
    company = Company(name="Acme AI", normalized_name="acme ai", ats_type="greenhouse", ats_slug="acme",
                      track_jobs=True)
    db.add(company)
    db.commit()
    listing = respx.get(f"{GH}/acme/jobs").mock(return_value=httpx.Response(
        200, json={"jobs": [_gh_job(1, "AI Engineer"), _gh_job(2, "ML Engineer"), _gh_job(3, "Office Manager")]}))
    respx.get(url__regex=rf"{re.escape(GH)}/acme/jobs/(\d+)\?pay_transparency=true").mock(
        side_effect=lambda request: httpx.Response(200, json=_gh_job(int(request.url.path.rsplit("/", 1)[1]), {
            "1": "AI Engineer", "2": "ML Engineer", "3": "Office Manager"}[request.url.path.rsplit("/", 1)[1]])))
    payload = {"company_id": company.id}
    first = discovery_company_board(make_ctx(kinds.DISCOVERY_COMPANY_BOARD, "discovery", payload), payload)
    assert first["fetched"] == 3 and first["new_relevant"] == 2
    jobs = {j.source_job_id: j for j in db.scalars(select(Job).where(Job.company_id == company.id))}
    assert set(jobs) == {"acme:1", "acme:2", "acme:3"}  # ATS boards keep irrelevant roles (for closure tracking)
    assert jobs["acme:3"].stage != JobStage.DISCOVERED.value
    assert "Build LLM agents" in (jobs["acme:1"].description_text or "")
    assert len(_qualify_tasks(db)) == 2
    assert run_company_board(company.id)["skipped"] == "fetched recently"

    db.add(Application(job_id=jobs["acme:1"].id, company_id=company.id, status=ApplicationStatus.NEEDS_REVIEW.value))
    db.commit()
    listing.mock(return_value=httpx.Response(200, json={"jobs": [_gh_job(2, "ML Engineer"),
                                                                 _gh_job(3, "Office Manager")]}))
    second = run_company_board(company.id, force=True)
    assert second["expired"] == 1 and second["new_relevant"] == 0
    db.expire_all()
    closed = db.get(Job, jobs["acme:1"].id)
    assert not closed.is_active and closed.stage == JobStage.EXPIRED.value and closed.closed_at
    note = db.scalar(select(Notification).where(Notification.kind == "job_closed"))
    assert note is not None and note.entity_type == "application"
    assert len(_qualify_tasks(db)) == 2

    # an empty listing from a busy board is treated as a hiccup once, then trusted
    listing.mock(return_value=httpx.Response(200, json={"jobs": []}))
    db.add_all([Job(source="greenhouse", source_job_id=f"acme:{i}", company_id=company.id, company_name="Acme AI",
                    title=f"Engineer {i}", stage=JobStage.DISCOVERED.value) for i in (7, 8)])
    db.commit()
    assert run_company_board(company.id, force=True)["expired"] == 0
    assert run_company_board(company.id, force=True)["expired"] == 4


@respx.mock
def test_board_not_found_stops_tracking_after_two_misses(db):
    company = Company(name="Gone Co", normalized_name="gone co", ats_type="lever", ats_slug="goneco", track_jobs=True)
    db.add(company)
    db.commit()
    respx.get(url__regex=r"https://api(\.eu)?\.lever\.co/v0/postings/goneco.*").mock(
        return_value=httpx.Response(404, json={"ok": False}))
    assert run_company_board(company.id, force=True)["error"] == "board_not_found"
    db.refresh(company)
    assert company.track_jobs and company.ats_config["not_found"] == 1
    run_company_board(company.id, force=True)
    db.refresh(company)
    assert company.track_jobs is False


def test_run_all_fans_out_once(db):
    db.add(Company(name="Acme AI", normalized_name="acme ai", ats_type="greenhouse", ats_slug="acme", track_jobs=True))
    db.add(Company(name="Untracked", normalized_name="untracked", ats_type="lever", ats_slug="untracked",
                   track_jobs=False))
    db.commit()
    result = discovery_run_all(make_ctx(kinds.DISCOVERY_RUN_ALL, "discovery"), {})
    assert "remoteok" in result["sources"] and "hackernews" in result["sources"]
    assert "email_alerts" not in result["sources"]  # IMAP not configured in tests
    tracked = db.scalar(select(func.count(Company.id)).where(Company.track_jobs.is_(True),
                                                             Company.ats_type.is_not(None)))
    assert result["company_boards"] == tracked
    count = db.scalar(select(func.count(Task.id)).where(Task.kind.in_(
        [kinds.DISCOVERY_SOURCE, kinds.DISCOVERY_COMPANY_BOARD])))
    discovery_run_all(make_ctx(kinds.DISCOVERY_RUN_ALL, "discovery"), {})
    assert db.scalar(select(func.count(Task.id)).where(Task.kind.in_(
        [kinds.DISCOVERY_SOURCE, kinds.DISCOVERY_COMPANY_BOARD]))) == count  # dedupe keys: no double scheduling
    untracked = db.scalar(select(Company.id).where(Company.ats_slug == "untracked"))
    assert db.scalar(select(func.count(Task.id)).where(Task.entity_type == "company",
                                                       Task.entity_id == untracked)) == 0


@respx.mock
def test_verify_one_marks_closed_posting(db):
    company = Company(name="Acme AI", normalized_name="acme ai", ats_type="greenhouse", ats_slug="acme")
    db.add(company)
    db.flush()
    open_job = Job(source="greenhouse", source_job_id="acme:1", company_id=company.id, company_name="Acme AI",
                   title="AI Engineer", stage=JobStage.DISCOVERED.value)
    gone_job = Job(source="greenhouse", source_job_id="acme:2", company_id=company.id, company_name="Acme AI",
                   title="ML Engineer", stage=JobStage.DISCOVERED.value)
    db.add_all([open_job, gone_job])
    db.commit()
    respx.get(f"{GH}/acme/jobs/1?pay_transparency=true").mock(return_value=httpx.Response(200,
                                                                                          json=_gh_job(1, "AI Engineer")))
    respx.get(f"{GH}/acme/jobs/2?pay_transparency=true").mock(return_value=httpx.Response(404))
    for job, expected in ((open_job, "open"), (gone_job, "closed")):
        payload = {"job_id": job.id}
        assert jobs_verify_one(make_ctx(kinds.JOBS_VERIFY_ONE, "qualification", payload), payload)["status"] == expected
    db.expire_all()
    assert db.get(Job, open_job.id).is_active and db.get(Job, open_job.id).last_verified_at
    assert not db.get(Job, gone_job.id).is_active and db.get(Job, gone_job.id).stage == JobStage.EXPIRED.value
