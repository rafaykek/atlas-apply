"""Normalised job model (``RawJob``) and the connector contracts every source implements.

A connector turns one external source (an ATS board, an aggregator API, an RSS feed, a mailbox) into
``RawJob`` objects. Connectors never touch the database: persistence, relevance filtering and dedupe
happen in ``app.sources.ingest`` (driven by ``app.agents.discovery``).

All HTTP goes through ``app.core.http.get_http()`` (per-host rate limits, retries, robots.txt).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.http import HttpError, PoliteHttp, get_http
from app.sources.text import (
    collapse_ws,
    ensure_utc,
    html_to_text,
    normalize_employment_type,
    normalize_salary_period,
    normalize_workplace,
    sanitize_html,
    strip_tracking,
    trim_raw,
    truncate,
)

log = logging.getLogger("atlas.sources")

SourceKind = Literal["ats", "aggregator", "feed", "email", "directory"]
WorkplaceType = Literal["remote", "hybrid", "onsite"]
SalaryPeriod = Literal["year", "month", "week", "day", "hour"]

ATS_TYPES = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "personio", "workday")


class SourceError(Exception):
    """A connector could not complete (network/parse failure). Usually transient -> retry."""


class BoardNotFound(SourceError):
    """The ATS board / company identifier does not exist (HTTP 404 or empty-for-unknown APIs)."""


class SourceUnavailable(SourceError):
    """The connector cannot run in this installation (e.g. requires IMAP credentials)."""


class RawJob(BaseModel):
    """A job posting as delivered by a source, normalised but not yet interpreted.

    Location/remote/salary fields are *hints* copied from structured source data; the intel modules
    (geo, visa, salary, seniority) turn them into the authoritative Job columns during qualification.
    """

    model_config = ConfigDict(extra="forbid")

    source: str
    source_job_id: str
    company_name: str
    company_website: str | None = None
    company_domain: str | None = None
    title: str
    description_html: str | None = None
    description_text: str = ""
    location_raw: str | None = None
    locations: list[str] = Field(default_factory=list)  # location hints, most specific first
    remote: bool | None = None
    workplace_type: WorkplaceType | None = None
    employment_type: str | None = None  # app.models.EmploymentType value
    department: str | None = None
    apply_url: str | None = None
    source_url: str | None = None
    posted_at: datetime | None = None  # aware UTC
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: SalaryPeriod | None = None
    salary_text: str | None = None  # unstructured pay text from the source ("$85k - $155k"), for intel.salary
    tags: list[str] = Field(default_factory=list)
    contact_emails: list[str] = Field(default_factory=list)
    # ATS the posting lives on, when an aggregator/HN/email item links to one (company board discovery)
    ats_type: str | None = None
    ats_slug: str | None = None
    # List endpoints without descriptions set this; ingest calls connector.hydrate() for relevant jobs only.
    detail_pending: bool = False
    updated_marker: str | None = None  # source "updated_at": re-hydrate when it changes
    raw: dict[str, Any] = Field(default_factory=dict)

    # -- validation / normalisation ---------------------------------------------------
    @field_validator("source", "source_job_id", mode="before")
    @classmethod
    def _required_str(cls, v: Any) -> str:
        value = collapse_ws(str(v) if v is not None else "")
        if not value:
            raise ValueError("must not be empty")
        return value[:300]

    @field_validator("company_name", "title", mode="before")
    @classmethod
    def _clean_name(cls, v: Any) -> str:
        value = collapse_ws(str(v) if v is not None else "")
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("posted_at", mode="after")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return ensure_utc(v)

    @field_validator("workplace_type", mode="before")
    @classmethod
    def _workplace(cls, v: Any) -> str | None:
        return normalize_workplace(v) if v is not None else None

    @field_validator("employment_type", mode="before")
    @classmethod
    def _employment(cls, v: Any) -> str | None:
        return normalize_employment_type(v) if v is not None else None

    @field_validator("salary_period", mode="before")
    @classmethod
    def _period(cls, v: Any) -> str | None:
        return normalize_salary_period(v) if v is not None else None

    @field_validator("salary_currency", mode="before")
    @classmethod
    def _currency(cls, v: Any) -> str | None:
        if v is None:
            return None
        value = str(v).strip().upper()
        return value[:8] if value else None

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            v = [t for t in v.split(",")]
        out: list[str] = []
        seen: set[str] = set()
        for t in v:
            tag = collapse_ws(str(t))[:60]
            if tag and tag.lower() not in seen:
                seen.add(tag.lower())
                out.append(tag)
        return out[:40]

    @field_validator("locations", mode="before")
    @classmethod
    def _locations(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            v = [v]
        out: list[str] = []
        for loc in v:
            text = collapse_ws(str(loc))[:200]
            if text and text not in out:
                out.append(text)
        return out[:30]

    @field_validator("contact_emails", mode="before")
    @classmethod
    def _emails(cls, v: Any) -> list[str]:
        if not v:
            return []
        out: list[str] = []
        for e in v:
            e = str(e).strip().lower()
            if "@" in e and e not in out:
                out.append(e)
        return out[:10]

    @field_validator("raw", mode="before")
    @classmethod
    def _raw(cls, v: Any) -> dict[str, Any]:
        return trim_raw(v if isinstance(v, dict) else {})

    @model_validator(mode="after")
    def _derive(self) -> RawJob:
        if self.description_html:
            cleaned = sanitize_html(self.description_html)
            object.__setattr__(self, "description_html", cleaned)
            if not self.description_text:
                object.__setattr__(self, "description_text", html_to_text(cleaned))
        elif self.description_text:
            object.__setattr__(self, "description_text", html_to_text(self.description_text))
        for name in ("apply_url", "source_url", "company_website"):
            value = getattr(self, name)
            if value is not None:
                cleaned_url = strip_tracking(value) if name == "apply_url" else value.strip()
                object.__setattr__(self, name, truncate(cleaned_url, 1000) or None)
        if self.company_domain:
            object.__setattr__(self, "company_domain", self.company_domain.lower().removeprefix("www.")[:255])
        if self.salary_min is not None and self.salary_min <= 0:
            object.__setattr__(self, "salary_min", None)
        if self.salary_max is not None and self.salary_max <= 0:
            object.__setattr__(self, "salary_max", None)
        if self.salary_min and self.salary_max and self.salary_min > self.salary_max:
            lo, hi = self.salary_max, self.salary_min
            object.__setattr__(self, "salary_min", lo)
            object.__setattr__(self, "salary_max", hi)
        if self.workplace_type == "remote" and self.remote is None:
            object.__setattr__(self, "remote", True)
        object.__setattr__(self, "title", truncate(self.title, 400) or self.title)
        object.__setattr__(self, "company_name", truncate(self.company_name, 300) or self.company_name)
        object.__setattr__(self, "location_raw", truncate(collapse_ws(self.location_raw) or None, 500))
        object.__setattr__(self, "department", truncate(collapse_ws(self.department) or None, 200))
        return self

    # -- convenience ----------------------------------------------------------------------
    @property
    def native_id(self) -> str:
        """The source's own id (``source_job_id`` minus the ``<slug>:`` prefix used for ATS boards)."""
        return self.source_job_id.split(":", 1)[1] if ":" in self.source_job_id else self.source_job_id

    def merged(self, **changes: Any) -> RawJob:
        """Return a re-validated copy with ``changes`` applied (used by ``hydrate``)."""
        data = self.model_dump()
        data.update(changes)
        return RawJob.model_validate(data)


# ---------------------------------------------------------------------------
# Connector contracts
# ---------------------------------------------------------------------------


@runtime_checkable
class SourceConnector(Protocol):
    name: str
    label: str
    kind: SourceKind

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        """Yield postings. ``options`` merges registry defaults, SourcePrefs.options[name] and the task payload.
        Common keys: ``keywords`` (SearchPrefs.search_keywords), ``max_age_days``, ``limit``."""
        ...


@runtime_checkable
class ATSConnector(SourceConnector, Protocol):
    complete_listing: bool  # fetch_board returns every open posting (=> closures can be diffed)

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]: ...

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        """Current posting, ``None`` if it no longer exists; raises SourceError when undeterminable."""
        ...

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob: ...

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str: ...


class BoardMeta(BaseModel):
    """What a board probe learns: whether it exists, the employer name it reports (if any), size."""

    ats_type: str
    slug: str
    exists: bool
    name: str | None = None
    job_count: int = 0
    sample_titles: list[str] = Field(default_factory=list)
    sample_text: str = ""  # a little description text, used to verify the board belongs to the company
    config: dict[str, Any] = Field(default_factory=dict)


class BaseConnector:
    """Shared plumbing for connectors (HTTP access, option handling)."""

    name: ClassVar[str] = ""
    label: ClassVar[str] = ""
    kind: ClassVar[SourceKind] = "aggregator"
    homepage: ClassVar[str | None] = None

    @property
    def http(self) -> PoliteHttp:
        return get_http()

    def get_json(self, url: str, **kwargs: Any) -> Any:
        try:
            return self.http.get_json(url, **kwargs)
        except HttpError as exc:
            if exc.status == 404:
                raise BoardNotFound(str(exc)) from exc
            raise SourceError(str(exc)) from exc
        except ValueError as exc:  # invalid JSON
            raise SourceError(f"{url}: invalid JSON ({exc})") from exc

    def get_text(self, url: str, **kwargs: Any) -> str:
        try:
            return self.http.get(url, **kwargs).text
        except HttpError as exc:
            if exc.status == 404:
                raise BoardNotFound(str(exc)) from exc
            raise SourceError(str(exc)) from exc

    def get_bytes(self, url: str, **kwargs: Any) -> bytes:
        try:
            return self.http.get(url, **kwargs).content
        except HttpError as exc:
            if exc.status == 404:
                raise BoardNotFound(str(exc)) from exc
            raise SourceError(str(exc)) from exc

    def requirement_status(self) -> tuple[bool, str | None]:
        """(ready, reason). Connectors with credentials/integrations override this."""
        return True, None

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:  # pragma: no cover - abstract
        raise NotImplementedError


class ATSBase(BaseConnector):
    """Base for per-company ATS connectors. ``fetch({"slug": ..., "config": {...}})`` == ``fetch_board``."""

    kind: ClassVar[SourceKind] = "ats"
    complete_listing: bool = True

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        slug = options.get("slug")
        if not slug:
            raise SourceError(f"{self.name}: options.slug is required")
        yield from self.fetch_board(str(slug), options.get("config") or {})

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:  # pragma: no cover
        raise NotImplementedError

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob:
        return raw

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        """Default: list the board and look for the posting (for ATSs without a single-job endpoint)."""
        try:
            jobs = self.fetch_board(slug, config)
        except BoardNotFound:
            return None
        key = f"{slug.lower()}:{job_id}"
        for job in jobs:
            if job.source_job_id == key or job.native_id == job_id:
                return job
        return None

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:  # pragma: no cover
        raise NotImplementedError

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        """Probe a board. Default implementation lists it; connectors with a cheaper call override."""
        try:
            jobs = self.fetch_board(slug, config)
        except BoardNotFound:
            return BoardMeta(ats_type=self.name, slug=slug, exists=False)
        names = [j.company_name for j in jobs if j.company_name and j.company_name.lower() != slug.lower()]
        return BoardMeta(
            ats_type=self.name,
            slug=slug,
            exists=True,
            name=names[0] if names else None,
            job_count=len(jobs),
            sample_titles=[j.title for j in jobs[:8]],
            sample_text=" ".join(j.description_text[:600] for j in jobs[:6]),
            config=dict(config or {}),
        )

    @staticmethod
    def make_id(slug: str, native_id: Any) -> str:
        return f"{slug.lower()}:{native_id}"
