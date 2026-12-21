"""Background worker: claims tasks from the durable queue and runs them in a thread pool.

Run with ``python -m app.worker`` (see Makefile / docker-compose). Responsibilities:
* scheduler ticks (periodic jobs), lease recovery, per-kind concurrency limits,
* heartbeats for running tasks, cooperative timeouts, graceful shutdown (SIGINT/SIGTERM),
* a liveness record in ``settings['_worker']`` shown on the dashboard.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime

from app.config import get_settings
from app.core.activity import emit, notify
from app.db import session_scope
from app.models import Setting, Severity, Task
from app.orchestrator import queue
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, PermanentError, TaskCancelled
from app.orchestrator.registry import IMPORT_ERRORS, TASKS, load_handlers
from app.orchestrator.scheduler import Scheduler

log = logging.getLogger("atlas.worker")

# Task kinds whose permanent failure deserves a user-facing notification.
NOTIFY_ON_DEAD_PREFIXES = ("application.", "outreach.send", "inbox.", "discovery.run_all", "profile.")


class Worker:
    def __init__(self, threads: int | None = None, poll_seconds: float | None = None):
        settings = get_settings()
        self.threads = threads or settings.worker_threads
        self.poll_seconds = poll_seconds or settings.worker_poll_seconds
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self.executor = ThreadPoolExecutor(max_workers=self.threads, thread_name_prefix="atlas-task")
        self.running: dict[int, tuple[Task, Future, float]] = {}
        self.stop_event = threading.Event()
        self.scheduler = Scheduler()
        self._last_recover = 0.0
        self._last_heartbeat = 0.0
        self._last_tick = 0.0

    # -- lifecycle -------------------------------------------------------------------
    def install_signal_handlers(self) -> None:
        def _stop(signum, _frame):  # noqa: ANN001
            log.info("signal %s received, shutting down gracefully", signum)
            self.stop_event.set()

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

    def run_forever(self) -> None:
        load_handlers()
        log.info("worker %s started with %d threads; %d task kinds registered", self.worker_id, self.threads, len(TASKS))
        if IMPORT_ERRORS:
            log.warning("handler modules unavailable: %s", IMPORT_ERRORS)
        emit("orchestrator", f"Worker started ({len(TASKS)} task types, {self.threads} threads)")
        queue.recover_expired()
        while not self.stop_event.is_set():
            try:
                self.loop_once()
            except Exception:  # pragma: no cover - keep the worker alive
                log.exception("worker loop error")
                time.sleep(5)
        self.shutdown()

    def shutdown(self, grace_seconds: float = 30) -> None:
        log.info("waiting up to %ss for %d running task(s)", grace_seconds, len(self.running))
        deadline = time.monotonic() + grace_seconds
        while self.running and time.monotonic() < deadline:
            self._reap()
            time.sleep(0.5)
        self.executor.shutdown(wait=False, cancel_futures=True)
        self._write_liveness(stopping=True)
        emit("orchestrator", "Worker stopped")

    # -- main loop ---------------------------------------------------------------------
    def loop_once(self) -> None:
        now = time.monotonic()
        self._reap()
        # Heartbeat before recovering expired leases: after the Mac wakes from sleep every lease looks expired,
        # and this worker's own still-running tasks must be renewed, not re-queued with their results discarded.
        if now - self._last_heartbeat > 20:
            self._heartbeat_running()
            self._write_liveness()
            self._last_heartbeat = now
        if now - self._last_recover > 30:
            queue.recover_expired(skip_ids=set(self._alive_ids()))
            self._last_recover = now
        if now - self._last_tick > 15:
            self.scheduler.tick()
            self._last_tick = now
        claimed_any = self._fill_capacity()
        if not claimed_any:
            self.stop_event.wait(self.poll_seconds)

    def _fill_capacity(self) -> bool:
        claimed_any = False
        while len(self.running) < self.threads and not self.stop_event.is_set():
            by_kind = Counter(t.kind for t, _, _ in self.running.values())
            kinds = {k for k, spec in TASKS.items() if by_kind[k] < spec.concurrency}
            task = queue.claim(self.worker_id, kinds)
            if task is None:
                break
            claimed_any = True
            fut = self.executor.submit(self._execute, task)
            self.running[task.id] = (task, fut, time.monotonic())
        return claimed_any

    def _reap(self) -> None:
        for task_id in [tid for tid, (_, fut, _) in self.running.items() if fut.done()]:
            self.running.pop(task_id, None)
        # Cooperative timeout: stop heart-beating overdue tasks so their lease expires and the
        # fencing token prevents a late result from overwriting a retry.
        for task_id, (task, _fut, started) in list(self.running.items()):
            if time.monotonic() - started > task.timeout_s + 120:
                log.error("task %s (%s) exceeded timeout %ss", task_id, task.kind, task.timeout_s)

    def _alive_ids(self) -> list[int]:
        """Running tasks still within their timeout (overdue ones are left to expire and be retried)."""
        return [tid for tid, (task, _fut, started) in self.running.items()
                if time.monotonic() - started <= task.timeout_s]

    def _heartbeat_running(self) -> None:
        queue.heartbeat(self._alive_ids(), self.worker_id)

    def _write_liveness(self, stopping: bool = False) -> None:
        data = {
            "worker_id": self.worker_id,
            "ts": datetime.now(UTC).isoformat(),
            "stopping": stopping,
            "threads": self.threads,
            "running": [{"id": t.id, "kind": t.kind, "title": t.title} for t, _, _ in self.running.values()],
            "registered_kinds": sorted(TASKS),
            "import_errors": IMPORT_ERRORS,
        }
        try:
            with session_scope() as s:
                row = s.get(Setting, "_worker")
                if row is None:
                    s.add(Setting(key="_worker", value=data))
                else:
                    row.value = data
        except Exception:  # pragma: no cover
            log.exception("could not write worker liveness")

    # -- execution ------------------------------------------------------------------------
    def _execute(self, task: Task) -> None:
        spec = TASKS.get(task.kind)
        attempt = task.attempts
        if spec is None:
            queue.fail(task.id, self.worker_id, attempt, f"no handler registered for {task.kind}", retryable=False)
            return
        ctx = TaskContext(
            task_id=task.id,
            kind=task.kind,
            agent=spec.agent,
            payload=dict(task.payload or {}),
            attempt=attempt,
            worker_id=self.worker_id,
            progress=dict(task.progress or {}),
        )
        started = time.monotonic()
        # Outcome messages name the task's job / application, so they show on its timeline (not only in Activity).
        entity = {"entity_type": task.entity_type, "entity_id": task.entity_id}
        try:
            result = spec.handler(ctx, ctx.payload) or {}
        except DeferTask as exc:
            queue.defer(task.id, self.worker_id, attempt, exc.run_at, exc.reason)
            ctx.log(f"Deferred until {exc.run_at:%Y-%m-%d %H:%M} UTC: {exc.reason}", level="warn", **entity)
        except TaskCancelled:
            queue.fail(task.id, self.worker_id, attempt, "cancelled", retryable=False, cost_usd=ctx.cost_usd)
            ctx.log("Task cancelled", level="warn", **entity)
        except PermanentError as exc:
            self._on_failure(task, ctx, attempt, exc, retryable=False)
        except Exception as exc:  # noqa: BLE001 - unknown errors are retried
            self._on_failure(task, ctx, attempt, exc, retryable=True)
        else:
            if not queue.complete(task.id, self.worker_id, attempt, result, cost_usd=ctx.cost_usd):
                log.warning("task %s finished but lost its lease (result discarded)", task.id)
            else:
                log.info("task %s %s ok in %.1fs", task.id, task.kind, time.monotonic() - started)

    def _on_failure(self, task: Task, ctx: TaskContext, attempt: int, exc: Exception, retryable: bool) -> None:
        detail = f"{type(exc).__name__}: {exc}"
        tb = traceback.format_exc(limit=8)
        status = queue.fail(task.id, self.worker_id, attempt, f"{detail}\n{tb}", retryable=retryable, cost_usd=ctx.cost_usd)
        entity = {"entity_type": task.entity_type, "entity_id": task.entity_id}
        if status == "queued":
            ctx.log(f"Attempt {attempt} failed, will retry: {detail}", level="warn", **entity)
        elif status == "dead":
            ctx.log(f"Failed permanently: {detail}", level="error", **entity)
            if task.kind.startswith(NOTIFY_ON_DEAD_PREFIXES):
                notify(
                    "agent_failure",
                    f"{ctx.agent.replace('_', ' ').title()} agent could not complete: {task.title or task.kind}",
                    detail[:1000],
                    severity=Severity.IMPORTANT,
                    entity_type="task",
                    entity_id=task.id,
                    action_url=f"/activity?task={task.id}",
                    dedupe_key=f"dead:{task.kind}:{task.entity_id or task.id}",
                )


def run_worker() -> None:
    from app.core.logging import configure_logging
    from app.db import init_db

    configure_logging("worker")
    init_db()
    from app.bootstrap import bootstrap

    bootstrap()
    worker = Worker()
    worker.install_signal_handlers()
    worker.run_forever()


class EmbeddedWorker(threading.Thread):
    """Single-process mode: run the worker loop inside the API process (EMBEDDED_WORKER=true)."""

    def __init__(self) -> None:
        super().__init__(daemon=True, name="atlas-embedded-worker")
        self.worker = Worker()

    def run(self) -> None:  # pragma: no cover - exercised manually
        self.worker.run_forever()

    def stop(self) -> None:
        self.worker.stop_event.set()
