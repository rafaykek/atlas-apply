"""Source registry: metadata for every job source, connector lookup, enabled state and the company seed.

* ``SOURCES`` — static metadata (name, label, kind, description, default_enabled, requires, compliance_note).
* ``get_connector(name)`` — connector instance (``KeyError`` for unknown / not-implementable sources).
* ``list_sources(db=None)`` — ``SourceInfo`` list for GET /api/sources (enabled = SourcePrefs override,
  else ``default_enabled``).
* ``seed_companies(db)`` — idempotent upsert of ``app/data/companies_seed.json`` (called by bootstrap).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings_store import SourcePrefs, get_section
from app.models import Company, Setting
from app.sources.base import BaseConnector, SourceKind

log = logging.getLogger("atlas.sources.registry")

SEED_PATH = Path(__file__).resolve().parents[1] / "data" / "companies_seed.json"
_SEED_STATE_KEY = "_company_seed"

_NO_SCRAPE = (
    "{label}'s terms of service prohibit automated scraping, so Atlas Apply never crawls {label}. Subscribe to "
    "{label} job alerts with the mailbox connected under Settings → Integrations → IMAP; the 'Job alert "
    "emails' source parses those alerts (title, company, location, link) from your own inbox."
)


@dataclass(frozen=True)
class SourceSpec:
    name: str
    label: str
    kind: SourceKind
    description: str
    default_enabled: bool = True
    requires: str | None = None  # credential/integration name
    compliance_note: str | None = None
    connector: str | None = None  # "module:Class"; None = not fetched directly
    via: str | None = None  # source whose connector delivers these jobs (email platforms)
    min_interval_minutes: int = 0  # politeness floor between runs of this source
    homepage: str | None = None


_ATS_NOTE = "Public job-board API published by the vendor for embedding a company's openings."
SOURCES: dict[str, SourceSpec] = {s.name: s for s in [
    SourceSpec("greenhouse", "Greenhouse", "ats", "Company job boards hosted on Greenhouse.",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:GreenhouseConnector",
               homepage="https://www.greenhouse.com"),
    SourceSpec("lever", "Lever", "ats", "Company job boards hosted on Lever (US and EU hosts).",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:LeverConnector",
               homepage="https://www.lever.co"),
    SourceSpec("ashby", "Ashby", "ats", "Company job boards hosted on Ashby (incl. compensation).",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:AshbyConnector",
               homepage="https://www.ashbyhq.com"),
    SourceSpec("workable", "Workable", "ats", "Company job boards hosted on Workable.",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:WorkableConnector",
               homepage="https://www.workable.com"),
    SourceSpec("smartrecruiters", "SmartRecruiters", "ats", "Company job boards hosted on SmartRecruiters.",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:SmartRecruitersConnector",
               homepage="https://www.smartrecruiters.com"),
    SourceSpec("recruitee", "Recruitee", "ats", "Company job boards hosted on Recruitee (popular in NL/EU).",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:RecruiteeConnector",
               homepage="https://recruitee.com"),
    SourceSpec("personio", "Personio", "ats", "Company job feeds hosted on Personio (popular in Germany).",
               compliance_note=_ATS_NOTE, connector="app.sources.ats_boards:PersonioConnector",
               homepage="https://www.personio.com"),
    SourceSpec("workday", "Workday", "ats",
               "Workday career sites, only for companies explicitly configured with host/tenant/site; "
               "keyword searches keep request volume tiny.",
               compliance_note="Public career-site JSON used by the site's own front-end; low volume.",
               connector="app.sources.ats_boards:WorkdayConnector", homepage="https://www.workday.com"),
    SourceSpec("careers_page", "Company careers pages", "ats",
               "Careers pages of tracked companies without a supported ATS: schema.org JobPosting data and "
               "embedded ATS links. Honours robots.txt.",
               compliance_note="Crawls only pages allowed by robots.txt, capped per run.",
               connector="app.sources.careers_page:CareersPageConnector"),
    SourceSpec("remoteok", "Remote OK", "aggregator", "Remote jobs from remoteok.com's public API.",
               compliance_note="Public API; listings link back to Remote OK as its terms require.",
               connector="app.sources.aggregators:RemoteOKConnector", min_interval_minutes=60,
               homepage="https://remoteok.com"),
    SourceSpec("weworkremotely", "We Work Remotely", "feed",
               "RSS feeds for programming, back-end, full-stack and DevOps categories.",
               compliance_note="Public RSS feeds.", connector="app.sources.aggregators:WeWorkRemotelyConnector",
               min_interval_minutes=60, homepage="https://weworkremotely.com"),
    SourceSpec("himalayas", "Himalayas", "aggregator",
               "Remote jobs open to candidates in Pakistan (keyword search, keeps location restrictions).",
               compliance_note="Public API.", connector="app.sources.aggregators:HimalayasConnector",
               min_interval_minutes=60, homepage="https://himalayas.app"),
    SourceSpec("remotive", "Remotive", "aggregator", "Remote software jobs from Remotive's public API.",
               compliance_note="Public API (24h delayed); Remotive asks for at most ~4 calls per day and a link "
                               "back to each listing.",
               connector="app.sources.aggregators:RemotiveConnector", min_interval_minutes=360,
               homepage="https://remotive.com"),
    SourceSpec("arbeitnow", "Arbeitnow", "aggregator",
               "German/European jobs; prioritises postings Arbeitnow flags as offering visa sponsorship.",
               compliance_note="Free public API; listings link back to Arbeitnow.",
               connector="app.sources.aggregators:ArbeitnowConnector", min_interval_minutes=120,
               homepage="https://www.arbeitnow.com"),
    SourceSpec("jobicy", "Jobicy", "aggregator", "Remote jobs from Jobicy's public API (tag searches).",
               compliance_note="Public API; apply links go to the Jobicy listing as requested.",
               connector="app.sources.aggregators:JobicyConnector", min_interval_minutes=60,
               homepage="https://jobicy.com"),
    SourceSpec("workingnomads", "Working Nomads", "aggregator", "Remote development jobs (public feed).",
               compliance_note="Public API.", connector="app.sources.aggregators:WorkingNomadsConnector",
               min_interval_minutes=120, homepage="https://www.workingnomads.com"),
    SourceSpec("hackernews", 'Hacker News "Who is hiring?"', "feed",
               "Monthly HN hiring threads via the Algolia HN API; extracts role, location, visa and contact info.",
               compliance_note="Public Algolia HN API.", connector="app.sources.hackernews:HackerNewsConnector",
               min_interval_minutes=360, homepage="https://news.ycombinator.com"),
    SourceSpec("yc_directory", "Y Combinator companies", "directory",
               "Hiring YC companies in AI/devtools/B2B: detects their ATS and adds them as tracked companies.",
               compliance_note="Community-maintained public JSON (yc-oss.github.io); ATS probes are cached.",
               connector="app.sources.yc_directory:YCDirectoryConnector", min_interval_minutes=720,
               homepage="https://www.ycombinator.com/companies"),
    SourceSpec("email_alerts", "Job alert emails", "email",
               "Parses LinkedIn, Indeed, Wellfound, Otta/Welcome to the Jungle and Glassdoor alert emails from "
               "your own mailbox.", requires="imap",
               compliance_note="Reads only your own mailbox; no platform is scraped.",
               connector="app.sources.email_alerts:EmailAlertsConnector", min_interval_minutes=30),
    *[SourceSpec(name, label, "email", f"{label} jobs, ingested only from your {label} job-alert emails.",
                 requires="imap", compliance_note=_NO_SCRAPE.format(label=label), via="email_alerts",
                 homepage=home)
      for name, label, home in [
          ("linkedin", "LinkedIn", "https://www.linkedin.com/jobs"),
          ("indeed", "Indeed", "https://www.indeed.com"),
          ("wellfound", "Wellfound", "https://wellfound.com"),
          ("otta", "Otta / Welcome to the Jungle", "https://app.welcometothejungle.com"),
          ("glassdoor", "Glassdoor", "https://www.glassdoor.com"),
      ]],
]}


class SourceInfo(BaseModel):
    name: str
    label: str
    kind: str
    description: str
    default_enabled: bool
    enabled: bool
    requires: str | None
    compliance_note: str | None
    available: bool  # has a connector that can run in this installation right now
    status: str | None  # e.g. "requires IMAP"
    via: str | None
    homepage: str | None


@cache
def _connector_class(path: str) -> type[BaseConnector]:
    module, _, cls = path.partition(":")
    return getattr(importlib.import_module(module), cls)


def get_connector(name: str) -> Any:
    """Connector instance for a source name (raises KeyError for unknown or email-only platforms)."""
    spec = SOURCES.get(name)
    if spec is None or spec.connector is None:
        raise KeyError(f"no connector for source {name!r}")
    return _connector_class(spec.connector)()


def is_enabled(name: str, prefs: SourcePrefs) -> bool:
    spec = SOURCES.get(name)
    if spec is None:
        return False
    return bool(prefs.enabled.get(name, spec.default_enabled))


def source_options(name: str, prefs: SourcePrefs) -> dict[str, Any]:
    return dict(prefs.options.get(name) or {})


def list_sources(db: Session | None = None) -> list[SourceInfo]:
    if db is None:
        from app.db import session_scope

        with session_scope() as s:
            return list_sources(s)
    prefs = get_section(db, "sources", SourcePrefs)
    out: list[SourceInfo] = []
    for spec in SOURCES.values():
        status = None
        available = spec.connector is not None or spec.via is not None
        target = spec.connector or (SOURCES[spec.via].connector if spec.via else None)
        if target:
            try:
                ready, reason = _connector_class(target)().requirement_status()
            except Exception as exc:  # noqa: BLE001 - surfaced in the UI
                ready, reason = False, f"unavailable: {exc}"
            if not ready:
                available, status = False, reason
        out.append(SourceInfo(
            name=spec.name, label=spec.label, kind=spec.kind, description=spec.description,
            default_enabled=spec.default_enabled, enabled=is_enabled(spec.name, prefs), requires=spec.requires,
            compliance_note=spec.compliance_note, available=available, status=status, via=spec.via,
            homepage=spec.homepage,
        ))
    return out


# ---------------------------------------------------------------------------
# Company seed
# ---------------------------------------------------------------------------


def load_seed(path: Path = SEED_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("companies") if isinstance(data, dict) else data)


def seed_companies(db: Session, path: Path = SEED_PATH, *, force: bool = False) -> int:
    """Upsert the curated company registry. Returns the number of companies inserted.

    Matching: (ats_type, ats_slug) first, then normalized name. New rows get ``track_jobs=True``. Existing rows
    are only enriched (missing website/ATS/HQ, tags union); a company the user stopped tracking stays
    untracked (``ats_config.seeded`` marks rows the seed has already enabled once).

    With ENVIRONMENT=test the shipped registry (~240 companies) is not loaded implicitly (bootstrap runs for
    every test database); tests that need it pass ``force=True``."""
    from app.config import get_settings
    from app.intel.dedupe import normalize_company
    from app.sources.text import domain_of

    if not path.exists():
        return 0
    if path == SEED_PATH and not force and get_settings().environment == "test":
        return 0
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    state = db.get(Setting, _SEED_STATE_KEY)
    if state is not None and (state.value or {}).get("sha256") == digest:
        return 0
    entries = load_seed(path)
    companies = db.scalars(select(Company)).all()
    by_ats = {(c.ats_type, (c.ats_slug or "").lower()): c for c in companies if c.ats_type and c.ats_slug}
    by_name = {c.normalized_name: c for c in companies}
    added = 0
    for entry in entries:
        name = (entry.get("name") or "").strip()
        ats_type, slug = entry.get("ats_type"), entry.get("ats_slug")
        if not name or not ats_type or not slug:
            continue
        norm = normalize_company(name)
        company = by_ats.get((ats_type, slug.lower())) or by_name.get(norm)
        tags = list(dict.fromkeys(entry.get("tags") or []))
        config = {**(entry.get("ats_config") or {}), "seeded": True}
        if company is None:
            company = Company(
                name=name, normalized_name=norm, website=entry.get("website"),
                domain=domain_of(entry.get("website")), careers_url=entry.get("careers_url"),
                ats_type=ats_type, ats_slug=slug, ats_config=config, track_jobs=True,
                hq_country=entry.get("hq_country"), tags=tags, notes=entry.get("notes"),
            )
            db.add(company)
            by_name[norm] = company
            by_ats[(ats_type, slug.lower())] = company
            added += 1
            continue
        if not company.ats_type or not company.ats_slug:
            company.ats_type, company.ats_slug = ats_type, slug
        if not (company.ats_config or {}).get("seeded"):
            company.ats_config = {**(company.ats_config or {}), **config}
            company.track_jobs = True
        company.website = company.website or entry.get("website")
        company.domain = company.domain or domain_of(entry.get("website"))
        company.hq_country = company.hq_country or entry.get("hq_country")
        company.tags = list(dict.fromkeys([*(company.tags or []), *tags]))
        if not company.notes and entry.get("notes"):
            company.notes = entry["notes"]
    value = {"sha256": digest, "applied_at": datetime.now(UTC).isoformat(), "entries": len(entries)}
    if state is None:
        db.add(Setting(key=_SEED_STATE_KEY, value=value))
    else:
        state.value = value
    db.flush()
    return added
