"""Work that waits must say so: an application stuck in "Preparing" because its task is deferred (Claude budget used
up, plan usage limit, Claude busy) or stopped, and the user's own requests made while such a task is queued.

Regression for: a draft sat in "Preparing" for ten hours with "Agents idle" and nothing on its page saying why;
Regenerate silently returned the deferred task (dropping its instructions); raising the budget changed nothing
until the next day; and calls queued behind Claude Code's concurrency limit ran after the budget was used up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.settings_store import update_section
from app.db import session_scope
from app.llm import claude_code
from app.llm.client import LLM, BudgetExceeded
from app.models import AgentEvent, LLMCall, Task, TaskStatus
from app.orchestrator import kinds, queue
from app.orchestrator.errors import DeferTask
from tests.api import factories as f

BUDGET_REASON = "daily LLM budget $10.00 reached"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite hands back naive UTC


def _spend(usd: float, agent: str = "application") -> None:
    with session_scope() as s:
        s.add(LLMCall(ts=datetime.now(UTC), agent=agent, model="claude-opus-5-5", input_tokens=0, output_tokens=0,
                      cache_read_tokens=0, cache_write_tokens=0, web_searches=0, cost_usd=usd, latency_ms=1,
                      success=True))


@pytest.fixture
def claude_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude counts as set up (budgets apply); nothing here may actually call it."""
    monkeypatch.setattr(claude_code, "find_cli", lambda: "/nonexistent/claude")
    with session_scope() as s:
        update_section(s, "budgets", {"daily_llm_usd": 10.0})


def _deferred_task(kind: str, key: str, payload: dict, *, entity_type: str, entity_id: int,
                   reason: str = BUDGET_REASON, hours: float = 10, progress: dict | None = None) -> int:
    """A task that ran, then deferred itself (as the worker does on ``DeferTask``)."""
    tid = queue.enqueue(kind, payload, agent="application", dedupe_key=key, entity_type=entity_type,
                        entity_id=entity_id, title="Preparing application")
    if progress:
        queue.save_progress(tid, progress)
    task = queue.claim("w1", {kind})
    assert task is not None and task.id == tid
    assert queue.defer(tid, "w1", 1, datetime.now(UTC) + timedelta(hours=hours), reason)
    return tid


def _drafting(db, job):  # noqa: ANN001, ANN202
    return f.application(db, job, status="drafting", prepared_at=None, questions=[], qa_status="pending",
                         qa_report={}, readiness={})


# --- queue ------------------------------------------------------------------------------------------------------------


def test_expedite_folds_a_request_into_the_queued_task(db, fresh):
    tid = _deferred_task("demo.kind", "demo:1", {"job_id": 1, "requested_by_user": True}, entity_type="job",
                         entity_id=1, progress={"cv_done": True, "form": {"fields": []}})
    # Not due yet: merge the request but keep waiting.
    assert queue.expedite("demo:1", {"regenerate": "all"}, now=False) == tid
    row = fresh(Task, tid)
    assert row.payload == {"job_id": 1, "requested_by_user": True, "regenerate": "all"}
    assert _aware(row.run_at) > datetime.now(UTC) and row.error == f"deferred: {BUDGET_REASON}"

    assert queue.expedite("demo:1", {"instructions": "shorter"}, priority=queue.USER_PRIORITY,
                          drop_progress=("cv_done", "cover_done"), title="Re-preparing application") == tid
    row = fresh(Task, tid)
    assert row.payload == {"job_id": 1, "requested_by_user": True, "regenerate": "all", "instructions": "shorter"}
    assert _aware(row.run_at) <= datetime.now(UTC) and row.error is None  # due now, no longer "waiting"
    assert row.progress == {"form": {"fields": []}}  # the CV is redone; the rest of the progress is kept
    assert row.priority == queue.USER_PRIORITY and row.title == "Re-preparing application"
    assert row.status == TaskStatus.QUEUED.value and row.attempts == 0

    assert queue.expedite("demo:missing", {"x": 1}) is None
    running = queue.claim("w2", {"demo.kind"})
    assert running is not None and running.id == tid
    assert queue.expedite("demo:1", {"regenerate": "answers"}) is None  # a running handler has its payload already
    assert fresh(Task, tid).payload["regenerate"] == "all"


def test_wake_deferred_only_wakes_tasks_waiting_for_that_reason(db, fresh):
    budget = _deferred_task("demo.kind", "demo:b", {}, entity_type="job", entity_id=1)
    plan = _deferred_task("demo.kind", "demo:p", {}, entity_type="job", entity_id=2,
                          reason="Claude plan usage limit reached; resuming after it resets")
    retry = f.task(db, dedupe_key="demo:r", error="RuntimeError: boom\nTraceback ...",
                   run_at=datetime.now(UTC) + timedelta(minutes=5))

    assert queue.wake_deferred("budget") == 1
    woken, still, backoff = fresh(Task, budget), fresh(Task, plan), fresh(Task, retry.id)
    assert _aware(woken.run_at) <= datetime.now(UTC) and woken.error is None
    assert _aware(still.run_at) > datetime.now(UTC)
    assert queue.deferral_reason(still) == "Claude plan usage limit reached; resuming after it resets"
    assert queue.deferral_reason(backoff) is None and _aware(backoff.run_at) > datetime.now(UTC)
    assert queue.wake_deferred("budget") == 0


def test_worker_puts_the_deferral_on_the_job_timeline(client, db, monkeypatch):
    from app.orchestrator.registry import TASKS, TaskSpec
    from app.orchestrator.worker import Worker

    def handler(ctx, payload):  # noqa: ANN001, ANN202
        raise DeferTask(datetime.now(UTC) + timedelta(hours=9), BUDGET_REASON)

    monkeypatch.setitem(TASKS, "demo.defer", TaskSpec("demo.defer", "application", handler, 1, 60, 3, 0, ""))
    job = f.job(db)
    app = _drafting(db, job)
    queue.enqueue("demo.defer", {}, entity_type="job", entity_id=job.id, dedupe_key=f"defer:{job.id}")
    worker = Worker(threads=1)
    try:
        task = queue.claim(worker.worker_id, {"demo.defer"})
        worker._execute(task)
    finally:
        worker.executor.shutdown(wait=False)
    db.rollback()
    event = db.scalar(select(AgentEvent).where(AgentEvent.message.like("Deferred until%")))
    assert (event.entity_type, event.entity_id) == ("job", job.id)
    timeline = client.get(f"/api/applications/{app.id}").json()["timeline"]
    assert any(i["title"].startswith("Deferred until") and BUDGET_REASON in i["title"] for i in timeline)


# --- application page -------------------------------------------------------------------------------------------------


def test_application_detail_says_why_preparation_waits(client, db):
    job = f.job(db)
    app = _drafting(db, job)
    tid = _deferred_task(kinds.APPLICATION_PREPARE, f"prepare:{job.id}", {"job_id": job.id}, entity_type="job",
                         entity_id=job.id)
    (task,) = client.get(f"/api/applications/{app.id}").json()["tasks"]
    assert task["id"] == tid and task["kind"] == kinds.APPLICATION_PREPARE and task["status"] == "queued"
    assert task["waiting_reason"] == BUDGET_REASON and "error" not in task
    resumes = _aware(datetime.fromisoformat(task["run_at"]))
    assert timedelta(hours=9) < resumes - datetime.now(UTC) <= timedelta(hours=10)

    reviewed = f.application(db, f.job(db))  # nothing running for it
    assert client.get(f"/api/applications/{reviewed.id}").json()["tasks"] == []


def test_drafting_application_whose_preparation_died_says_it_stopped(client, db):
    job = f.job(db)
    app = _drafting(db, job)
    f.task(db, kind=kinds.APPLICATION_PREPARE, status="dead", entity_type="job", entity_id=job.id, attempts=3,
           max_attempts=3, dedupe_key=f"prepare:{job.id}", finished_at=datetime.now(UTC),
           error="RuntimeError: could not read the form\nTraceback (most recent call last): ...")
    (task,) = client.get(f"/api/applications/{app.id}").json()["tasks"]
    assert task["status"] == "dead" and task["error"] == "RuntimeError: could not read the form"
    assert "run_at" not in task and "waiting_reason" not in task


# --- the user's requests ----------------------------------------------------------------------------------------------


def test_regenerate_while_waiting_for_the_budget_keeps_the_request(client, db, fresh, claude_on):
    job = f.job(db)
    app = _drafting(db, job)
    tid = _deferred_task(kinds.APPLICATION_PREPARE, f"prepare:{job.id}", {"job_id": job.id, "requested_by_user": True},
                         entity_type="job", entity_id=job.id, progress={"application_id": app.id, "cv_done": True})
    _spend(11.0)  # today's $10 is used up, and so is the application agent's own $5 cap

    r = client.post(f"/api/applications/{app.id}/regenerate",
                    json={"what": "all", "instructions": "Lead with the RAG work"}).json()
    both = f"{BUDGET_REASON}; application daily budget $5.00 reached"  # every cap in the way, not just the first
    assert r["task_id"] == tid and r["status"] == "queued" and r["waiting_reason"] == both
    row = fresh(Task, tid)
    assert row.payload == {"job_id": job.id, "requested_by_user": True, "application_id": app.id,
                           "regenerate": "all", "instructions": "Lead with the RAG work"}
    assert "cv_done" not in row.progress  # "everything" redoes the CV even though this task had built one
    assert _aware(row.run_at) > datetime.now(UTC)  # still waits: running now would only defer again
    assert _aware(datetime.fromisoformat(r["run_at"])) == _aware(row.run_at)
    assert row.priority == queue.USER_PRIORITY

    # Raising the budget wakes the work that waited for it, instead of leaving it until tomorrow.
    assert client.put("/api/settings/budgets", json={"daily_llm_usd": 20}).status_code == 200
    row = fresh(Task, tid)
    assert _aware(row.run_at) <= datetime.now(UTC) and row.error is None
    # (Only the daily budget was raised: the application cap still blocks, and the user is told so.)
    r = client.post(f"/api/applications/{app.id}/regenerate", json={"what": "all"}).json()
    assert r["waiting_reason"] == "application daily budget $5.00 reached"
    assert client.put("/api/settings/budgets", json={"per_agent_daily_usd": {"application": 15}}).status_code == 200

    # A narrower request doesn't undo the queued "everything".
    r = client.post(f"/api/applications/{app.id}/regenerate", json={"what": "answers"}).json()
    assert r["task_id"] == tid and "waiting_reason" not in r
    assert fresh(Task, tid).payload["regenerate"] == "all"


def test_regenerate_cv_when_budget_allows_runs_the_deferred_task_now(client, db, fresh, claude_on):
    job = f.job(db)
    app = f.application(db, job)
    tid = _deferred_task(kinds.CV_TAILOR, f"tailor:{app.id}", {"application_id": app.id}, entity_type="application",
                         entity_id=app.id, reason="Claude is busy", hours=1)
    r = client.post(f"/api/applications/{app.id}/regenerate", json={"what": "cv", "instructions": "one page"}).json()
    assert r == {"task_id": tid, "status": "queued", "run_at": r["run_at"]}
    row = fresh(Task, tid)
    assert row.payload == {"application_id": app.id, "instructions": "one page"}
    assert _aware(row.run_at) <= datetime.now(UTC)


def test_prepare_from_the_job_page_says_when_it_will_wait(client, db, fresh, claude_on):
    ok = client.post(f"/api/jobs/{f.job(db).id}/prepare-application").json()
    assert ok["status"] == "queued" and "waiting_reason" not in ok
    assert fresh(Task, ok["task_id"]).priority == queue.USER_PRIORITY  # ahead of background work

    _spend(10.5, agent="qualification")  # background work used the day's budget
    r = client.post(f"/api/jobs/{f.job(db).id}/prepare-application").json()
    assert r["waiting_reason"] == BUDGET_REASON
    resumes = _aware(datetime.fromisoformat(r["run_at"]))
    assert resumes > datetime.now(UTC) and (resumes.hour, resumes.minute) == (0, 5)  # the daily reset (UTC)


def test_prepare_from_the_job_page_takes_over_a_deferred_automatic_preparation(client, db, fresh, claude_on):
    """The automatic task is held back by the daily caps; once the user asks, those caps no longer apply."""
    job = f.job(db)
    tid = _deferred_task(kinds.APPLICATION_PREPARE, f"prepare:{job.id}", {"job_id": job.id}, entity_type="job",
                         entity_id=job.id, reason="Claude is busy", hours=1)
    r = client.post(f"/api/jobs/{job.id}/prepare-application").json()
    assert r["task_id"] == tid
    row = fresh(Task, tid)
    assert row.payload == {"job_id": job.id, "requested_by_user": True} and _aware(row.run_at) <= datetime.now(UTC)


def test_system_status_says_what_the_idle_worker_waits_for(client, db):
    _deferred_task("demo.kind", "demo:1", {}, entity_type="job", entity_id=1, hours=8)
    _deferred_task("demo.kind", "demo:2", {}, entity_type="job", entity_id=2, hours=2, reason="Claude is busy")
    waiting = client.get("/api/system/status").json()["waiting"]
    assert waiting["count"] == 2 and waiting["for_budget"] == 1
    soonest = datetime.fromisoformat(waiting["resumes_at"])
    assert timedelta(hours=1) < soonest - datetime.now(UTC) <= timedelta(hours=2)


# --- budget enforcement -----------------------------------------------------------------------------------------------


def test_budget_is_checked_again_once_a_claude_code_slot_is_free(db, monkeypatch, claude_on):
    """Calls queue for Claude Code's few slots, often for minutes; one that waited while others used up the budget
    must not start."""
    started: list[str] = []

    def fake_run(**kw):  # noqa: ANN003, ANN202
        _spend(10.5, agent="qualification")  # other calls finish while this one waits for a slot
        kw["before_start"]()
        started.append("claude")
        raise AssertionError("unreachable")

    monkeypatch.setattr(claude_code, "run", fake_run)
    from pydantic import BaseModel

    class Out(BaseModel):
        ok: bool

    with pytest.raises(BudgetExceeded, match=r"daily LLM budget \$10.00 reached"):
        LLM("matching").structured(purpose="match:1", instructions="x", user="y", schema=Out)
    assert started == []


def test_claude_code_run_calls_before_start_inside_the_slot(monkeypatch):
    monkeypatch.setattr(claude_code, "find_cli", lambda: "/nonexistent/claude")
    monkeypatch.setattr(claude_code, "require_subscription", lambda cli: None)
    spawned: list[object] = []
    monkeypatch.setattr(claude_code.subprocess, "run", lambda *a, **k: spawned.append(a))
    held: list[int] = []

    def check() -> None:
        held.append(claude_code._slots()._value)  # noqa: SLF001 - a slot is taken while the check runs
        raise BudgetExceeded(datetime.now(UTC), BUDGET_REASON)

    capacity = claude_code._slots()._value  # noqa: SLF001
    with pytest.raises(BudgetExceeded):
        claude_code.run(system="s", prompt="p", model="claude-opus-5-5", effort="low", before_start=check)
    assert held == [capacity - 1] and spawned == []
    assert claude_code._slots()._value == capacity  # noqa: SLF001 - released again
