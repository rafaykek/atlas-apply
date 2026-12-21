"""Agent 1 — Job Discovery (+ liveness verification tasks run under the qualification agent).

Tasks
* ``discovery.run_all``        fan out one ``discovery.source`` per enabled non-ATS source and one
                               ``discovery.company_board`` per tracked company, staggered per host.
* ``discovery.source``         {source, options?, force?}
* ``discovery.company_board``  {company_id, force?}
* ``jobs.verify_active``       re-check open status of high-priority jobs / jobs with pending applications
* ``jobs.verify_one``          {job_id}

The runners (``run_source``, ``run_company_board``, ``verify_job``) are plain functions so the CLI and other
agents can call them synchronously.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select

from app.core.settings_store import SchedulePrefs, SearchPrefs, SourcePrefs, get_section
from app.db import session_scope
from app.models import Application, Company, Job, JobStage, SourceRun
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import PermanentError
from app.orchestrator.queue import enqueue
from app.orchestrator.registry import task
from app.sources.base import BoardNotFound, SourceError, SourceUnavailable
from app.sources.ingest import PENDING_APPLICATION_STATUSES, Ingestor, expire_job, upsert_company
from app.sources.liveness import LivenessChecker
from app.sources.registry import SOURCES, get_connector, is_enabled, source_options

log = logging.getLogger("atlas.agents.discovery")

Logger = Callable[..., None]
BOARD_REFRESH_MIN = timedelta(minutes=45)  # skip a board fetched successfully this recently (unless forced)
STAGGER_SECONDS = {"greenhouse": 2, "lever": 2, "ashby": 3, "workable": 4, "smartrecruiters": 6, "recruitee": 3,
                   "personio": 3, "workday": 30, "careers_page": 20}


def _plog(message: str, level: str = "info", **_: Any) -> None:
    log.log(logging.WARNING if level in ("warn", "error") else logging.INFO, message)


def _source_label(name: str) -> str:
    spec = SOURCES.get(name)
    return spec.label if spec else name


def _start_run(source: str, target: str | None, task_id: int | None) -> int:
    with session_scope() as s:
        run = SourceRun(source=source, target=(target or "")[:300] or None, status="running", task_id=task_id)
        s.add(run)
        s.flush()
        return run.id


def _finish_run(run_id: int, status: str, stats: dict[str, Any] | None = None, errors: list[str] | None = None) -> None:
    stats = stats or {}
    with session_scope() as s:
        run = s.get(SourceRun, run_id)
        if run is None:
            return
        run.status = status
        run.finished_at = datetime.now(UTC)
        run.fetched = int(stats.get("fetched", 0))
        run.new = int(stats.get("new", 0))
        run.updated = int(stats.get("updated", 0))
        run.relevant = int(stats.get("relevant", 0))
        run.errors = [str(e)[:500] for e in (errors or [])][:50]


def _recent_ok_run(source: str, target: str | None, within: timedelta) -> bool:
    if within.total_seconds() <= 0:
        return False
    with session_scope() as s:
        q = select(SourceRun.id).where(SourceRun.source == source, SourceRun.status == "ok",
                                       SourceRun.started_at >= datetime.now(UTC) - within)
        if target is not None:
            q = q.where(SourceRun.target == target)
        return s.scalar(q.limit(1)) is not None


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------


def run_source(
    name: str,
    options: dict[str, Any] | None = None,
    *,
    task_id: int | None = None,
    logger: Logger = _plog,
    force: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fetch one non-ATS source and ingest its postings (or companies, for directories)."""
    spec = SOURCES.get(name)
    if spec is None or spec.connector is None:
        raise PermanentError(f"unknown or non-fetchable source {name!r}")
    if spec.kind == "ats":
        raise PermanentError(f"{name} is a per-company ATS; use discovery.company_board")
    with session_scope() as s:
        prefs = get_section(s, "sources", SourcePrefs)
        search = get_section(s, "search", SearchPrefs)
    if not force and not is_enabled(name, prefs):
        return {"skipped": "disabled"}
    if not force and _recent_ok_run(name, None, timedelta(minutes=spec.min_interval_minutes)):
        return {"skipped": f"ran less than {spec.min_interval_minutes} min ago"}
    connector = get_connector(name)
    ready, reason = connector.requirement_status()
    run_id = _start_run(name, None, task_id)
    if not ready:
        _finish_run(run_id, "skipped", errors=[reason or "requirements not met"])
        logger(f"{spec.label}: skipped — {reason}", "warn")
        return {"skipped": reason}
    opts = {"keywords": search.search_keywords, "max_age_days": search.max_job_age_days,
            **source_options(name, prefs), **(options or {})}
    if spec.kind == "directory":
        return _run_directory(connector, opts, run_id, logger)
    if spec.kind == "email":
        opts["platforms"] = [p for p in ("linkedin", "indeed", "wellfound", "otta", "glassdoor")
                             if is_enabled(p, prefs)]
    logger(f"Searching {spec.label} for engineering and AI roles")
    try:
        raws = []
        for raw in connector.fetch(opts):
            raws.append(raw)
            if limit and len(raws) >= limit:
                break
    except SourceUnavailable as exc:
        _finish_run(run_id, "skipped", errors=[str(exc)])
        return {"skipped": str(exc)}
    except SourceError as exc:
        _finish_run(run_id, "error", errors=[str(exc)])
        logger(f"{spec.label}: fetch failed ({exc})", "error")
        raise
    ingestor = Ingestor(source=name, search=search, store_irrelevant=False, connector=connector)
    stats = ingestor.run(raws).as_dict()
    _finish_run(run_id, "partial" if stats["errors"] else "ok", stats, stats["errors"])
    if stats["new_relevant"]:
        logger(f"Found {stats['new_relevant']} new relevant roles on {spec.label} "
               f"({stats['fetched']} scanned, {stats['duplicates']} already known from other sources)", "success")
    else:
        logger(f"{spec.label}: no new relevant roles ({stats['fetched']} scanned)")
    return {"source": name, "run_id": run_id, **stats}


def _run_directory(connector: Any, opts: dict[str, Any], run_id: int, logger: Logger) -> dict[str, Any]:
    from app.intel.ats_detect import probe_ats_details
    from app.intel.dedupe import normalize_company
    from app.sources.text import domain_of

    max_new, max_probes = int(opts.get("max_new", 60)), int(opts.get("max_probes", 40))
    logger(f"Scanning {connector.label} for hiring companies in AI, devtools and B2B")
    try:
        candidates = connector.candidates(opts)
    except SourceError as exc:
        _finish_run(run_id, "error", errors=[str(exc)])
        raise
    with session_scope() as s:
        names = set(s.scalars(select(Company.normalized_name)).all())
        domains = set(s.scalars(select(Company.domain).where(Company.domain.is_not(None))).all())
    added: list[int] = []
    probes = 0
    errors: list[str] = []
    for cand in candidates:
        if len(added) >= max_new or probes >= max_probes:
            break
        norm, dom = normalize_company(cand.name), domain_of(cand.website)
        if norm in names or (dom and dom in domains):
            continue
        probes += 1
        try:
            with session_scope() as s:
                match = probe_ats_details(cand.name, cand.website, db=s,
                                          providers=("ashby", "greenhouse", "lever", "workable"))
        except Exception as exc:  # noqa: BLE001 - one company must not stop the scan
            errors.append(f"{cand.name}: {exc}"[:300])
            continue
        if match is None:
            continue
        with session_scope() as s:
            company, created = upsert_company(
                s, cand.name, website=cand.website, ats_type=match.ats_type, ats_slug=match.slug,
                ats_config=match.config, tags=cand.tags, track_jobs=True, hq_country=cand.hq_country,
                description=cand.description, size=cand.size)
            if created:
                added.append(company.id)
        names.add(norm)
        if dom:
            domains.add(dom)
    for i, cid in enumerate(added):
        enqueue(kinds.DISCOVERY_COMPANY_BOARD, {"company_id": cid}, dedupe_key=f"discovery:board:{cid}",
                entity_type="company", entity_id=cid, run_at=datetime.now(UTC) + timedelta(seconds=5 + 3 * i))
    stats = {"fetched": len(candidates), "new": len(added), "relevant": probes, "updated": 0}
    _finish_run(run_id, "partial" if errors else "ok", stats, errors)
    logger(f"Added {len(added)} YC companies with public job boards ({probes} probed)",
           "success" if added else "info")
    return {"source": connector.name, "run_id": run_id, "companies_added": len(added), "probed": probes, **stats}


def run_company_board(
    company_id: int,
    *,
    task_id: int | None = None,
    logger: Logger = _plog,
    force: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fetch a tracked company's ATS board, ingest it and expire postings that disappeared."""
    with session_scope() as s:
        company = s.get(Company, company_id)
        if company is None:
            raise PermanentError(f"company {company_id} not found")
        prefs = get_section(s, "sources", SourcePrefs)
        search = get_section(s, "search", SearchPrefs)
        name, ats, slug = company.name, company.ats_type, company.ats_slug
        config = {**(company.ats_config or {}), "company_name": company.name}
        if ats == "careers_page" or (not ats and company.careers_url):
            ats, slug = "careers_page", slug or company.careers_url
    if not ats or not slug or ats not in SOURCES or SOURCES[ats].kind != "ats":
        raise PermanentError(f"{name}: no supported ATS configured")
    if not force and not is_enabled(ats, prefs):
        return {"skipped": f"{ats} disabled"}
    target = f"{slug}"[:300]
    if not force and _recent_ok_run(ats, target, BOARD_REFRESH_MIN):
        return {"skipped": "fetched recently"}
    connector = get_connector(ats)
    label = _source_label(ats)
    run_id = _start_run(ats, target, task_id)
    logger(f"Searching {label} board of {name}", entity_type="company", entity_id=company_id)
    complete = getattr(connector, "complete_listing", True)
    try:
        if ats == "careers_page":
            result = connector.inspect(slug, config)
            if result.detected_ats is not None and result.detected_ats.ats_type in SOURCES:
                det = result.detected_ats
                with session_scope() as s:
                    c = s.get(Company, company_id)
                    c.ats_type, c.ats_slug = det.ats_type, det.slug
                    c.ats_config = {**(c.ats_config or {}), **det.config}
                    c.careers_url = c.careers_url or slug
                _finish_run(run_id, "ok", {"fetched": 0})
                logger(f"{name} uses {_source_label(det.ats_type)} — switching to its board", entity_type="company",
                       entity_id=company_id)
                return run_company_board(company_id, task_id=task_id, logger=logger, force=True, limit=limit)
            raws, complete = result.jobs, result.complete
        else:
            raws = connector.fetch_board(slug, config)
    except BoardNotFound as exc:
        _finish_run(run_id, "error", errors=[f"board not found: {exc}"])
        with session_scope() as s:
            c = s.get(Company, company_id)
            misses = int((c.ats_config or {}).get("not_found", 0)) + 1
            c.ats_config = {**(c.ats_config or {}), "not_found": misses}
            if misses >= 2:
                c.track_jobs = False
        logger(f"{label} board '{slug}' of {name} was not found"
               + (" — stopped tracking it" if misses >= 2 else ""), "warn", entity_type="company",
               entity_id=company_id)
        return {"error": "board_not_found", "run_id": run_id}
    except SourceError as exc:
        _finish_run(run_id, "error", errors=[str(exc)])
        raise
    if limit:
        raws, complete = raws[:limit], False
    ingestor = Ingestor(source=ats, search=search, store_irrelevant=True, connector=connector,
                        company_id=company_id, config=config)
    stats = ingestor.run(raws, full_listing_slug=slug if complete else None).as_dict()
    with session_scope() as s:
        c = s.get(Company, company_id)
        if c is not None and (c.ats_config or {}).get("not_found"):
            c.ats_config = {k: v for k, v in c.ats_config.items() if k != "not_found"}
    _finish_run(run_id, "partial" if stats["errors"] else "ok", stats, stats["errors"])
    if stats["new_relevant"]:
        logger(f"Found {stats['new_relevant']} new relevant role{'s' if stats['new_relevant'] != 1 else ''} at {name}",
               "success", entity_type="company", entity_id=company_id, titles=stats["new_relevant_titles"])
    if stats["expired"]:
        logger(f"{stats['expired']} posting(s) at {name} closed since the last check", entity_type="company",
               entity_id=company_id)
    return {"company_id": company_id, "source": ats, "run_id": run_id, **stats}


# ---------------------------------------------------------------------------
# Task handlers
# ---------------------------------------------------------------------------


def _ctx_logger(ctx: TaskContext) -> Logger:
    def _log(message: str, level: str = "info", **kw: Any) -> None:
        ctx.log(message, level, **kw)

    return _log


@task(kinds.DISCOVERY_RUN_ALL, agent="discovery", concurrency=1, timeout_s=300, max_attempts=2)
def discovery_run_all(ctx: TaskContext, payload: dict) -> dict:
    """Fan out discovery over enabled sources and tracked company boards (staggered)."""
    now = datetime.now(UTC)
    queued_sources: list[str] = []
    boards = 0
    with ctx.session() as s:
        prefs = get_section(s, "sources", SourcePrefs)
        for i, spec in enumerate(sorted((sp for sp in SOURCES.values() if sp.kind != "ats" and sp.connector),
                                        key=lambda sp: sp.name)):
            if not is_enabled(spec.name, prefs):
                continue
            ready, _ = get_connector(spec.name).requirement_status()
            if not ready:
                continue
            enqueue(kinds.DISCOVERY_SOURCE, {"source": spec.name}, dedupe_key=f"discovery:source:{spec.name}",
                    title=f"Searching {spec.label}", run_at=now + timedelta(seconds=5 + 15 * i), db=s)
            queued_sources.append(spec.name)
        companies = s.scalars(select(Company).where(Company.track_jobs.is_(True), or_(
            Company.ats_type.is_not(None), Company.careers_url.is_not(None))).order_by(Company.id)).all()
        offsets: dict[str, float] = {}
        for c in companies:
            ats = c.ats_type or "careers_page"
            if ats not in SOURCES or SOURCES[ats].kind != "ats" or not is_enabled(ats, prefs):
                continue
            if ats != "careers_page" and not c.ats_slug:
                continue
            offsets[ats] = offsets.get(ats, 0.0) + STAGGER_SECONDS.get(ats, 3)
            enqueue(kinds.DISCOVERY_COMPANY_BOARD, {"company_id": c.id}, dedupe_key=f"discovery:board:{c.id}",
                    entity_type="company", entity_id=c.id, title=f"Checking {c.name} jobs",
                    run_at=now + timedelta(seconds=offsets[ats]), db=s)
            boards += 1
    ctx.log(f"Started job discovery: {len(queued_sources)} sources and {boards} company boards")
    return {"sources": queued_sources, "company_boards": boards}


@task(kinds.DISCOVERY_SOURCE, agent="discovery", concurrency=3, timeout_s=1800, max_attempts=3)
def discovery_source(ctx: TaskContext, payload: dict) -> dict:
    """Search one job source (aggregator / feed / email alerts / directory)."""
    name = payload.get("source")
    if not name:
        raise PermanentError("payload.source is required")
    return run_source(name, payload.get("options"), task_id=ctx.task_id, logger=_ctx_logger(ctx),
                      force=bool(payload.get("force")))


@task(kinds.DISCOVERY_COMPANY_BOARD, agent="discovery", concurrency=4, timeout_s=900, max_attempts=3)
def discovery_company_board(ctx: TaskContext, payload: dict) -> dict:
    """Fetch one tracked company's job board."""
    company_id = payload.get("company_id")
    if not company_id:
        raise PermanentError("payload.company_id is required")
    return run_company_board(int(company_id), task_id=ctx.task_id, logger=_ctx_logger(ctx),
                             force=bool(payload.get("force")))


# ---------------------------------------------------------------------------
# Liveness
# ---------------------------------------------------------------------------


def verify_job(job_id: int, checker: LivenessChecker | None = None) -> dict[str, Any]:
    """Re-check one posting now. Marks it expired (and notifies) when gone. Safe to call from other agents."""
    checker = checker or LivenessChecker()
    with session_scope() as s:
        job = s.get(Job, job_id)
        if job is None:
            raise PermanentError(f"job {job_id} not found")
        if not job.is_active:
            return {"job_id": job_id, "status": "closed", "reason": job.stage_reason or "already inactive"}
        _ = job.company  # load relationship before leaving the session
        s.expunge(job)
    result = checker.check(job)
    with session_scope() as s:
        row = s.get(Job, job_id)
        if row is None:
            return {"job_id": job_id, "status": result.status, "reason": result.reason}
        now = datetime.now(UTC)
        if result.status == "closed":
            expire_job(s, row, result.reason, now)
            row.last_verified_at = now
        elif result.status == "open":
            row.last_verified_at = now
            row.last_seen_at = now
    return {"job_id": job_id, "status": result.status, "reason": result.reason}


@task(kinds.JOBS_VERIFY_ONE, agent="qualification", concurrency=3, timeout_s=180, max_attempts=2)
def jobs_verify_one(ctx: TaskContext, payload: dict) -> dict:
    """Check whether one job posting is still open."""
    job_id = payload.get("job_id")
    if not job_id:
        raise PermanentError("payload.job_id is required")
    result = verify_job(int(job_id))
    level = "warn" if result["status"] == "closed" else "info"
    ctx.log(f"Job #{job_id} is {result['status']}: {result['reason']}", level, entity_type="job", entity_id=int(job_id))
    return result


@task(kinds.JOBS_VERIFY_ACTIVE, agent="qualification", concurrency=1, timeout_s=1800, max_attempts=2)
def jobs_verify_active(ctx: TaskContext, payload: dict) -> dict:
    """Re-check that high-priority jobs and jobs with pending applications are still open."""
    with ctx.session() as s:
        hours = get_section(s, "schedules", SchedulePrefs).verify_hours
        fresh_before = datetime.now(UTC) - timedelta(hours=max(1.0, hours / 2))
        pending = select(Application.job_id).where(Application.status.in_(PENDING_APPLICATION_STATUSES))
        q = select(Job.id).where(
            Job.is_active.is_(True),
            or_(Job.stage == JobStage.HIGH_PRIORITY.value, Job.id.in_(pending)),
        )
        if not payload.get("force"):
            q = q.where(or_(Job.last_verified_at.is_(None), Job.last_verified_at < fresh_before))
        ids = s.scalars(q.order_by(Job.priority_score.desc().nulls_last()).limit(int(payload.get("limit", 200)))).all()
    checker = LivenessChecker()
    counts = {"open": 0, "closed": 0, "unknown": 0}
    closed_titles: list[str] = []
    for job_id in ids:
        ctx.check_cancelled()
        try:
            result = verify_job(job_id, checker)
        except PermanentError:
            continue
        counts[result["status"]] += 1
        if result["status"] == "closed":
            with ctx.session() as s:
                j = s.get(Job, job_id)
                closed_titles.append(f"{j.title} at {j.company_name}" if j else f"#{job_id}")
    if closed_titles:
        ctx.log(f"{len(closed_titles)} tracked job(s) have closed: " + "; ".join(closed_titles[:5]), "warn")
    ctx.log(f"Verified {len(ids)} priority jobs: {counts['open']} open, {counts['closed']} closed, "
            f"{counts['unknown']} could not be checked")
    return {"checked": len(ids), **counts}
