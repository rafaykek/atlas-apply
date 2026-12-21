"""Periodic schedules (durable: stored in the ``schedules`` table, intervals from Settings → Schedules)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.settings_store import SchedulePrefs, get_section
from app.db import session_scope
from app.models import Schedule
from app.orchestrator.queue import enqueue

log = logging.getLogger("atlas.scheduler")


def default_schedules(p: SchedulePrefs) -> list[dict]:
    """name, task kind, interval (seconds), initial delay (seconds) — staggered so a fresh start
    doesn't fire everything at once."""
    return [
        dict(name="discovery", task_kind="discovery.run_all", interval=p.discovery_hours * 3600, delay=20,
             description="Search all enabled job sources"),
        dict(name="verify_jobs", task_kind="jobs.verify_active", interval=p.verify_hours * 3600, delay=1800,
             description="Re-check that high-priority jobs are still open"),
        dict(name="followups", task_kind="followup.check", interval=p.followup_check_hours * 3600, delay=600,
             description="Detect inactivity and prepare follow-ups"),
        dict(name="inbox_sync", task_kind="inbox.sync", interval=p.inbox_sync_minutes * 60, delay=120,
             description="Sync mailbox and classify recruiter replies"),
        dict(name="strategy", task_kind="strategy.weekly", interval=p.strategy_days * 86400, delay=3600,
             description="Weekly career strategy analysis"),
        dict(name="sponsor_registers", task_kind="intel.sponsor_registers.refresh",
             interval=p.sponsor_register_days * 86400, delay=60,
             description="Refresh UK/NL licensed visa sponsor registers"),
        dict(name="fx_rates", task_kind="intel.fx.refresh", interval=86400, delay=30,
             description="Refresh currency exchange rates (ECB)"),
        dict(name="pipeline_sweep", task_kind="pipeline.sweep", interval=p.pipeline_sweep_minutes * 60, delay=90,
             description="Advance stalled pipeline items (self-healing)"),
        dict(name="daily_digest", task_kind="notifications.digest", interval=86400, delay=6 * 3600,
             description="Daily summary notification"),
    ]


class Scheduler:
    def sync(self) -> None:
        """Create missing schedules and apply interval changes from settings."""
        with session_scope() as s:
            prefs = get_section(s, "schedules", SchedulePrefs)
            now = datetime.now(UTC)
            existing = {sch.name: sch for sch in s.scalars(select(Schedule)).all()}
            for spec in default_schedules(prefs):
                interval = int(max(60, spec["interval"]))
                sch = existing.get(spec["name"])
                if sch is None:
                    s.add(
                        Schedule(
                            name=spec["name"],
                            task_kind=spec["task_kind"],
                            interval_seconds=interval,
                            next_run_at=now + timedelta(seconds=spec["delay"]),
                            description=spec["description"],
                        )
                    )
                elif sch.interval_seconds != interval:
                    sch.interval_seconds = interval
                    if sch.last_run_at:
                        sch.next_run_at = sch.last_run_at + timedelta(seconds=interval)

    def tick(self) -> int:
        self.sync()
        fired = 0
        now = datetime.now(UTC)
        with session_scope() as s:
            due = s.scalars(
                select(Schedule).where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
            ).all()
            for sch in due:
                enqueue(
                    sch.task_kind,
                    dict(sch.payload or {}),
                    dedupe_key=f"schedule:{sch.name}",
                    title=sch.description,
                    db=s,
                )
                sch.last_run_at = now
                sch.next_run_at = now + timedelta(seconds=sch.interval_seconds)
                fired += 1
        if fired:
            log.info("scheduler fired %d schedule(s)", fired)
        return fired

    @staticmethod
    def run_now(name: str) -> bool:
        with session_scope() as s:
            sch = s.scalar(select(Schedule).where(Schedule.name == name))
            if sch is None:
                return False
            sch.next_run_at = datetime.now(UTC)
            return True
