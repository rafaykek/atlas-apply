"""Persist ``RawJob`` batches: relevance prefilter, company + job upsert, dedupe, closure detection.

Phases keep SQLite/PostgreSQL write transactions short and free of network I/O:
1. evaluate relevance/age (pure) 2. read existing rows 3. hydrate relevant postings (network, no transaction)
4. write in small committed chunks. Activity events are emitted by the caller *after* this returns.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.activity import notify
from app.core.settings_store import SearchPrefs
from app.db import session_scope
from app.intel.dedupe import (
    ATS_SOURCES,
    find_duplicate,
    job_fingerprint,
    normalize_company,
    normalize_title,
    promote_duplicates_of,
    resolve_duplicate,
)
from app.models import Application, ApplicationStatus, Company, Job, JobStage, Severity
from app.orchestrator import pipeline
from app.sources.base import RawJob, SourceError
from app.sources.text import domain_of, tidy_title

log = logging.getLogger("atlas.sources.ingest")

REASON_TITLE = "title not relevant"
REASON_AGE = "older than max_job_age_days"
PENDING_APPLICATION_STATUSES = {
    ApplicationStatus.DRAFTING.value, ApplicationStatus.NEEDS_REVIEW.value, ApplicationStatus.APPROVED.value,
    ApplicationStatus.NEEDS_HUMAN.value,
}
_CHUNK = 100

# ---------------------------------------------------------------------------
# Relevance prefilter
# ---------------------------------------------------------------------------

_FALLBACK_KEYWORDS = (
    "engineer", "developer", "programmer", "machine learning", " ml ", " ai ", "llm", "backend", "back-end",
    "back end", "full-stack", "full stack", "fullstack", "python", "platform", "software", "swe", "mlops",
    "genai", "generative", "agentic", "data scientist",
)
_FALLBACK_FAMILIES = (
    (("llm", " ai ", "genai", "generative", "agentic", "applied ai", "ai engineer"), "ai_engineer"),
    (("machine learning", " ml ", "mlops", "data scientist", "deep learning"), "ml_engineer"),
    (("full-stack", "full stack", "fullstack"), "fullstack"),
    (("backend", "back-end", "back end", "python", "api "), "backend"),
    (("platform", "infrastructure", "devops", " sre", "reliability"), "platform"),
    (("frontend", "front-end", "front end"), "frontend"),
    (("data engineer",), "data_engineer"),
)


def _fallback_relevance(title: str, search: SearchPrefs) -> tuple[bool, str | None, str]:
    padded = f" {title.lower().replace('/', ' ').replace(',', ' ').replace('(', ' ').replace(')', ' ')} "
    for kw in search.exclude_title_keywords:
        k = kw.lower()
        if (f" {k.strip()} " in padded) if k != k.strip() else (k in padded):
            return False, None, f"excluded keyword '{kw.strip()}'"
    if not any(k in padded for k in _FALLBACK_KEYWORDS):
        return False, None, "no engineering/AI keyword in title"
    family = next((fam for keys, fam in _FALLBACK_FAMILIES if any(k in padded for k in keys)), "software_engineer")
    return True, family, "keyword match (local fallback)"


def check_relevance(title: str, search: SearchPrefs) -> tuple[bool, str | None, str]:
    """``app.intel.roles.is_relevant_title`` when available, else a conservative keyword check."""
    try:
        from app.intel.roles import is_relevant_title
    except ImportError:
        return _fallback_relevance(title, search)
    try:
        return is_relevant_title(title, search)
    except Exception:  # noqa: BLE001 - a bug there must not stop discovery
        log.exception("is_relevant_title failed for %r; using fallback", title)
        return _fallback_relevance(title, search)


# ---------------------------------------------------------------------------
# Companies
# ---------------------------------------------------------------------------


def upsert_company(
    db: Session,
    name: str,
    *,
    website: str | None = None,
    domain: str | None = None,
    ats_type: str | None = None,
    ats_slug: str | None = None,
    tags: list[str] | None = None,
    track_jobs: bool = False,
    hq_country: str | None = None,
    description: str | None = None,
    size: str | None = None,
    ats_config: dict[str, Any] | None = None,
) -> tuple[Company, bool]:
    """Find a company by (ats_type, ats_slug), domain or normalized name; create it if missing.
    Returns (company, created). Existing rows are only enriched, never overwritten."""
    norm = normalize_company(name)
    domain = (domain or domain_of(website) or None)
    company = None
    if ats_type and ats_slug:
        company = db.scalar(select(Company).where(Company.ats_type == ats_type, Company.ats_slug == ats_slug).limit(1))
    if company is None and domain and not _shared_domain(domain):
        company = db.scalar(select(Company).where(Company.domain == domain).limit(1))
    if company is None and norm:
        company = db.scalar(select(Company).where(Company.normalized_name == norm).limit(1))
    created = company is None
    if company is None:
        company = Company(name=name.strip()[:300], normalized_name=norm or name.lower()[:300], track_jobs=track_jobs,
                          tags=[], ats_config={})
        db.add(company)
    if website and not company.website:
        company.website = website[:500]
    if domain and not company.domain and not _shared_domain(domain):
        company.domain = domain[:255]
    if ats_type and ats_slug and not company.ats_type:
        company.ats_type, company.ats_slug = ats_type, ats_slug
        if ats_config:
            company.ats_config = {**(company.ats_config or {}), **ats_config}
    if track_jobs and created:
        company.track_jobs = True
    if tags:
        company.tags = list(dict.fromkeys([*(company.tags or []), *tags]))
    if hq_country and not company.hq_country:
        company.hq_country = hq_country
    if description and not company.description:
        company.description = description
    if size and not company.size:
        company.size = size[:40]
    db.flush()
    return company, created


def _shared_domain(domain: str) -> bool:
    """Hosts shared by many employers (never identify a company)."""
    return any(domain.endswith(d) for d in (
        "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "recruitee.com",
        "personio.de", "personio.com", "myworkdayjobs.com", "github.com", "linkedin.com", "google.com",
        "notion.site", "ycombinator.com", "medium.com", "substack.com", "wellfound.com", "remoteok.com",
    ))


# ---------------------------------------------------------------------------
# Closure
# ---------------------------------------------------------------------------


def expire_job(db: Session, job: Job, reason: str, now: datetime | None = None) -> None:
    """Mark a posting closed; promote an active duplicate; notify if an application is in flight."""
    now = now or datetime.now(UTC)
    if not job.is_active:
        return
    job.is_active = False
    job.closed_at = now
    if job.stage != JobStage.DUPLICATE.value:
        job.stage = JobStage.EXPIRED.value
    job.stage_reason = reason[:500]
    promote_duplicates_of(db, job)
    app = db.scalar(select(Application).where(Application.job_id == job.id))
    if app is not None and app.status in PENDING_APPLICATION_STATUSES:
        notify(
            "job_closed",
            f"Job closed: {job.title} at {job.company_name}",
            f"The posting is no longer available ({reason}). Your application is '{app.status}'; "
            "review whether to discard it.",
            severity=Severity.IMPORTANT,
            entity_type="application",
            entity_id=app.id,
            action_url=f"/applications/{app.id}",
            dedupe_key=f"job_closed:{job.id}",
            db=db,
        )


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------


@dataclass
class IngestStats:
    fetched: int = 0
    new: int = 0
    updated: int = 0
    relevant: int = 0
    new_relevant: int = 0
    duplicates: int = 0
    skipped_irrelevant: int = 0
    skipped_old: int = 0
    reactivated: int = 0
    expired: int = 0
    hydrated: int = 0
    errors: list[str] = field(default_factory=list)
    queued_job_ids: list[int] = field(default_factory=list)
    new_relevant_titles: list[str] = field(default_factory=list)
    new_companies: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k != "new_relevant_titles"} | {
            "new_relevant_titles": self.new_relevant_titles[:10]}


@dataclass
class _Item:
    raw: RawJob
    relevant: bool
    family: str | None
    reason: str
    fresh: bool


def _hints(raw: RawJob) -> dict[str, Any]:
    hints = {
        "remote": raw.remote, "workplace_type": raw.workplace_type, "locations": raw.locations, "tags": raw.tags,
        "contact_emails": raw.contact_emails, "salary_text": raw.salary_text, "ats_type": raw.ats_type,
        "ats_slug": raw.ats_slug, "company_website": raw.company_website,
    }
    return {k: v for k, v in hints.items() if v not in (None, [], "")}


class Ingestor:
    """Persists one connector run. ``store_irrelevant`` is True for full ATS boards (so closures can be diffed)
    and False for aggregators (irrelevant postings are not stored at all)."""

    def __init__(
        self,
        *,
        source: str,
        search: SearchPrefs,
        store_irrelevant: bool,
        connector: Any = None,
        company_id: int | None = None,
        config: dict[str, Any] | None = None,
        now: datetime | None = None,
        enqueue_qualification: bool = True,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.source = source
        self.search = search
        self.store_irrelevant = store_irrelevant
        self.connector = connector
        self.company_id = company_id
        self.config = config or {}
        self.now = now or datetime.now(UTC)
        self.enqueue_qualification = enqueue_qualification
        self.on_progress = on_progress
        self.stats = IngestStats()
        self._company_cache: dict[str, int] = {}
        self._company_display: dict[int, str] = {}

    # -- phase 1 ------------------------------------------------------------------------
    def _evaluate(self, raws: list[RawJob]) -> list[_Item]:
        cutoff = self.now - timedelta(days=max(1, self.search.max_job_age_days))
        items: dict[tuple[str, str], _Item] = {}
        for raw in raws:
            relevant, family, reason = check_relevance(raw.title, self.search)
            fresh = raw.posted_at is None or raw.posted_at >= cutoff
            items.setdefault((raw.source, raw.source_job_id), _Item(raw, relevant, family, reason, fresh))
        self.stats.fetched = len(items)
        self.stats.relevant = sum(1 for i in items.values() if i.relevant)
        return list(items.values())

    # -- phase 2 + 3 ----------------------------------------------------------------------
    def _hydrate(self, items: list[_Item]) -> None:
        if self.connector is None or not hasattr(self.connector, "hydrate"):
            return
        wanted = [i for i in items if i.relevant and i.fresh and i.raw.detail_pending]
        if not wanted:
            return
        with session_scope() as s:
            rows = {
                (src, sid): (marker, has_desc)
                for src, sid, marker, has_desc in s.execute(
                    select(Job.source, Job.source_job_id, Job.raw["_updated_marker"].as_string(),
                           Job.description_text != "")
                    .where(Job.source == self.source,
                           Job.source_job_id.in_([i.raw.source_job_id for i in wanted]))
                ).all()
            }
        for item in wanted:
            existing = rows.get((item.raw.source, item.raw.source_job_id))
            if existing is not None and existing[1] and existing[0] == item.raw.updated_marker:
                continue  # unchanged since we last stored its description
            try:
                item.raw = self.connector.hydrate(item.raw, self.config)
                self.stats.hydrated += 1
            except SourceError as exc:
                self.stats.errors.append(f"hydrate {item.raw.source_job_id}: {exc}"[:300])

    # -- phase 4 ----------------------------------------------------------------------------
    def _company_for(self, s: Session, raw: RawJob) -> int | None:
        if self.company_id:
            return self.company_id
        key = normalize_company(raw.company_name)
        if not key or raw.company_name == "Unknown company":
            return None
        if key in self._company_cache:
            return self._company_cache[key]
        ats_type = raw.ats_type if raw.ats_type in ATS_SOURCES and raw.ats_slug else None
        company, created = upsert_company(s, raw.company_name, website=raw.company_website,
                                          domain=raw.company_domain, ats_type=ats_type,
                                          ats_slug=raw.ats_slug if ats_type else None)
        self.stats.new_companies += int(created)
        self._company_cache[key] = company.id
        self._company_display[company.id] = company.name
        return company.id

    def _display_company_name(self, raw_name: str, company_id: int | None) -> str:
        """The registry's spelling when it's the same name in another case (an aggregator's "anthropic")."""
        canonical = self._company_display.get(company_id) if company_id else None
        return canonical if canonical and canonical.lower() == (raw_name or "").lower() else raw_name

    def _apply_fields(self, job: Job, raw: RawJob, *, new: bool) -> None:
        job.title = tidy_title(raw.title) or raw.title
        job.normalized_title = normalize_title(raw.title)[:400]
        if raw.description_text or new:
            job.description_text = raw.description_text
            job.description_html = raw.description_html
        job.location_raw = raw.location_raw
        job.department = raw.department or job.department
        job.apply_url = raw.apply_url or job.apply_url
        job.source_url = raw.source_url or job.source_url
        if new or raw.posted_at and job.posted_at is None:
            job.posted_at = raw.posted_at
        if raw.salary_min or raw.salary_max:
            job.salary_min, job.salary_max = raw.salary_min, raw.salary_max
            job.salary_currency, job.salary_period = raw.salary_currency, raw.salary_period
            job.salary_source = "ats_field" if raw.source in ATS_SOURCES else "posting"
        if new:
            job.remote_type = raw.workplace_type or ("remote" if raw.remote else "unknown")
            job.employment_type = raw.employment_type or "unknown"
        raw_payload = dict(raw.raw)
        raw_payload["hints"] = _hints(raw)
        if raw.updated_marker:
            raw_payload["_updated_marker"] = raw.updated_marker
        if not raw.description_text and job.raw and job.raw.get("_updated_marker"):
            raw_payload["_updated_marker"] = job.raw["_updated_marker"]  # keep: description not refreshed
        job.raw = raw_payload
        job.last_seen_at = self.now
        job.fingerprint = job_fingerprint(job)

    def _admit(self, s: Session, job: Job, item: _Item) -> None:
        """A relevant, fresh job enters the pipeline unless it duplicates an existing listing."""
        job.stage = JobStage.DISCOVERED.value
        job.stage_reason = None
        job.role_family = item.family
        s.flush()
        dup = find_duplicate(s, job)
        if dup is not None and dup.id != job.id:
            canonical = resolve_duplicate(s, job, dup)
            if canonical.id != job.id:
                self.stats.duplicates += 1
                return
            # this listing replaced an aggregator copy as canonical; it is (re)qualified below
            if canonical.stage == JobStage.SKIPPED.value:
                return
        if self.enqueue_qualification:
            pipeline.on_job_discovered(job.id, db=s)
            self.stats.queued_job_ids.append(job.id)

    def _write_one(self, s: Session, item: _Item) -> None:
        raw = item.raw
        job = s.scalar(select(Job).where(Job.source == raw.source, Job.source_job_id == raw.source_job_id))
        admissible = item.relevant and item.fresh
        if job is not None:
            title_changed = job.title != raw.title
            self._apply_fields(job, raw, new=False)
            if title_changed:
                job.role_family = item.family or job.role_family
            self.stats.updated += 1
            if not job.is_active:
                job.is_active, job.closed_at = True, None
                self.stats.reactivated += 1
                if job.stage == JobStage.EXPIRED.value:
                    if admissible:
                        self._admit(s, job, item)
                    else:
                        job.stage = JobStage.FILTERED_OUT.value
                        job.stage_reason = REASON_TITLE if not item.relevant else REASON_AGE
            elif job.stage == JobStage.FILTERED_OUT.value and job.stage_reason in (REASON_TITLE, REASON_AGE) \
                    and admissible:
                self._admit(s, job, item)  # preferences or title changed since it was filtered
            return
        if not item.relevant and not self.store_irrelevant:
            self.stats.skipped_irrelevant += 1
            return
        if not item.fresh and not self.store_irrelevant:
            self.stats.skipped_old += 1
            return
        company_id = self._company_for(s, raw)
        job = Job(source=raw.source, source_job_id=raw.source_job_id, company_id=company_id,
                  company_name=(self.config.get("company_name")
                                or self._display_company_name(raw.company_name, company_id)),
                  discovered_at=self.now,
                  is_active=True, also_seen_on=[])
        self._apply_fields(job, raw, new=True)
        if not admissible:
            job.stage = JobStage.FILTERED_OUT.value
            job.stage_reason = REASON_TITLE if not item.relevant else REASON_AGE
            job.description_html = None  # keep filtered board rows lean
            job.description_text = (job.description_text or "")[:2000]
        with s.begin_nested():
            s.add(job)
            s.flush()
        self.stats.new += 1
        if admissible:
            self.stats.new_relevant += 1
            self.stats.new_relevant_titles.append(raw.title)
            self._admit(s, job, item)
        else:
            self.stats.skipped_irrelevant += int(not item.relevant)
            self.stats.skipped_old += int(item.relevant and not item.fresh)

    def _write(self, items: list[_Item]) -> None:
        for start in range(0, len(items), _CHUNK):
            chunk = items[start:start + _CHUNK]
            try:
                with session_scope() as s:
                    for item in chunk:
                        try:
                            with s.begin_nested():
                                self._write_one(s, item)
                        except IntegrityError as exc:  # concurrent insert of the same posting
                            self.stats.errors.append(f"{item.raw.source_job_id}: {exc.orig}"[:300])
            except Exception as exc:
                log.exception("ingest chunk failed for %s", self.source)
                self.stats.errors.append(f"chunk {start}: {exc}"[:300])
                raise

    def close_missing(self, slug: str, seen_ids: set[str], company_id: int | None) -> None:
        """Expire active postings of this board that are no longer listed."""
        prefix = f"{slug.lower()}:"
        with session_scope() as s:
            active = s.scalars(select(Job).where(Job.source == self.source, Job.is_active.is_(True),
                                                 Job.source_job_id.like(prefix + "%"))).all()
            missing = [j for j in active if j.source_job_id not in seen_ids]
            if not missing:
                return
            company = s.get(Company, company_id) if company_id else None
            if not seen_ids and len(active) >= 3 and company is not None:
                # An empty listing for a previously busy board may be an API hiccup: require it twice.
                streak = int((company.ats_config or {}).get("empty_runs", 0)) + 1
                company.ats_config = {**(company.ats_config or {}), "empty_runs": streak}
                if streak < 2:
                    return
            elif company is not None and (company.ats_config or {}).get("empty_runs"):
                company.ats_config = {k: v for k, v in (company.ats_config or {}).items() if k != "empty_runs"}
            for job in missing:
                expire_job(s, job, f"no longer listed on the {self.source} board", self.now)
                self.stats.expired += 1

    def run(self, raws: list[RawJob], *, full_listing_slug: str | None = None) -> IngestStats:
        items = self._evaluate(raws)
        self._hydrate(items)
        self._write(items)
        if full_listing_slug:
            self.close_missing(full_listing_slug, {i.raw.source_job_id for i in items}, self.company_id)
        return self.stats
