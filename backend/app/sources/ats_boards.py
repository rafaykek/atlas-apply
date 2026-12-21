"""Per-company ATS board connectors: Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee,
Personio and Workday. All use the vendors' public, unauthenticated job-board endpoints.

``source_job_id`` for every ATS posting is ``"<slug lowercased>:<native id>"``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, ClassVar

from lxml import etree

from app.core.http import HttpError
from app.sources.base import ATSBase, BoardMeta, BoardNotFound, RawJob, SourceError
from app.sources.text import (
    as_float,
    collapse_ws,
    html_to_text,
    parse_datetime,
    parse_relative_posted,
    unescape_html,
)


def _remote_from_text(*values: str | None) -> bool | None:
    text = " ".join(v for v in values if v).lower()
    if re.search(r"\b(remote|anywhere|work from home|distributed)\b", text):
        return True
    return None


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------


class GreenhouseConnector(ATSBase):
    name = "greenhouse"
    label = "Greenhouse"
    homepage = "https://www.greenhouse.com"
    API = "https://boards-api.greenhouse.io/v1/boards"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return f"https://job-boards.greenhouse.io/{slug}"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        data = self.get_json(f"{self.API}/{slug}/jobs")
        return [self.parse_job(slug, item) for item in data.get("jobs") or []]

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob:
        slug = raw.source_job_id.split(":", 1)[0]
        full = self.fetch_one(slug, raw.native_id, config)
        return full if full is not None else raw

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        try:
            item = self.get_json(f"{self.API}/{slug}/jobs/{job_id}?pay_transparency=true")
        except BoardNotFound:
            return None
        return self.parse_job(slug, item)

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        try:
            meta = self.get_json(f"{self.API}/{slug}")
            jobs = self.get_json(f"{self.API}/{slug}/jobs").get("jobs") or []
        except BoardNotFound:
            return BoardMeta(ats_type=self.name, slug=slug, exists=False)
        return BoardMeta(ats_type=self.name, slug=slug, exists=True, name=meta.get("name"), job_count=len(jobs),
                         sample_titles=[j.get("title", "") for j in jobs[:8]])

    @classmethod
    def parse_job(cls, slug: str, item: dict[str, Any]) -> RawJob:
        content = item.get("content")
        description_html = unescape_html(content) if content else None
        location = (item.get("location") or {}).get("name")
        offices = [o.get("name") for o in item.get("offices") or [] if o.get("name")]
        workplace = None
        for meta in item.get("metadata") or []:
            if str(meta.get("name", "")).lower() in ("location type", "workplace type", "remote", "work type"):
                value = meta.get("value")
                workplace = value[0] if isinstance(value, list) and value else value
        salary: dict[str, Any] = {}
        ranges = item.get("pay_input_ranges") or []
        if ranges:
            r = ranges[0]
            title = str(r.get("title") or "").lower()
            salary = {
                "salary_min": (r.get("min_cents") or 0) / 100 or None,
                "salary_max": (r.get("max_cents") or 0) / 100 or None,
                "salary_currency": r.get("currency_type"),
                "salary_period": "hour" if "hour" in title else "month" if "month" in title else "year",
            }
        departments = [d.get("name") for d in item.get("departments") or [] if d.get("name")]
        url = item.get("absolute_url")
        return RawJob(
            source="greenhouse",
            source_job_id=cls.make_id(slug, item["id"]),
            company_name=item.get("company_name") or slug,
            title=item.get("title") or "",
            description_html=description_html,
            location_raw=location,
            locations=[x for x in [location, *offices] if x],
            remote=_remote_from_text(location, workplace),
            workplace_type=workplace,
            department=departments[0] if departments else None,
            apply_url=url,
            source_url=url,
            posted_at=parse_datetime(item.get("first_published") or item.get("updated_at")),
            ats_type="greenhouse",
            ats_slug=slug,
            detail_pending=content is None,
            updated_marker=item.get("updated_at"),
            raw={**item, "pay_ranges": ranges},
            **salary,
        )


# ---------------------------------------------------------------------------
# Lever
# ---------------------------------------------------------------------------

_LEVER_INTERVALS = {"per-year-salary": "year", "per-month-salary": "month", "per-week-salary": "week",
                    "per-day-wage": "day", "per-hour-wage": "hour"}


class LeverConnector(ATSBase):
    name = "lever"
    label = "Lever"
    homepage = "https://www.lever.co"

    @staticmethod
    def _api(config: dict[str, Any] | None) -> str:
        eu = (config or {}).get("region") == "eu"
        return "https://api.eu.lever.co/v0/postings" if eu else "https://api.lever.co/v0/postings"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        eu = (config or {}).get("region") == "eu"
        return f"https://jobs.{'eu.' if eu else ''}lever.co/{slug}"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        config = dict(config or {})
        try:
            data = self.get_json(f"{self._api(config)}/{slug}?mode=json")
        except BoardNotFound:
            if config.get("region"):
                raise
            config["region"] = "eu"  # EU-hosted accounts live on api.eu.lever.co
            data = self.get_json(f"{self._api(config)}/{slug}?mode=json")
        return [self.parse_job(slug, item, config) for item in data or []]

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        try:
            item = self.get_json(f"{self._api(config)}/{slug}/{job_id}?mode=json")
        except BoardNotFound:
            return None
        return self.parse_job(slug, item, config)

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        cfg = dict(config or {})
        try:
            jobs = self.fetch_board(slug, cfg)
        except BoardNotFound:
            return BoardMeta(ats_type=self.name, slug=slug, exists=False)
        region = "eu" if jobs and "eu.lever.co" in (jobs[0].source_url or "") else cfg.get("region")
        return BoardMeta(ats_type=self.name, slug=slug, exists=True, job_count=len(jobs),
                         sample_titles=[j.title for j in jobs[:8]],
                         sample_text=" ".join(j.description_text[:600] for j in jobs[:6]),
                         config={"region": region} if region else {})

    @classmethod
    def parse_job(cls, slug: str, item: dict[str, Any], config: dict[str, Any] | None = None) -> RawJob:
        cats = item.get("categories") or {}
        parts = [item.get("description") or ""]
        for lst in item.get("lists") or []:
            parts.append(f"<h3>{lst.get('text', '')}</h3><ul>{lst.get('content', '')}</ul>")
        parts.append(item.get("additional") or "")
        salary = item.get("salaryRange") or {}
        locations = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        return RawJob(
            source="lever",
            source_job_id=cls.make_id(slug, item["id"]),
            company_name=(config or {}).get("company_name") or slug,
            title=item.get("text") or "",
            description_html="".join(parts) or None,
            location_raw=cats.get("location") or ", ".join(locations) or None,
            locations=locations,
            remote=True if item.get("workplaceType") == "remote" else _remote_from_text(cats.get("location")),
            workplace_type=item.get("workplaceType") if item.get("workplaceType") != "unspecified" else None,
            employment_type=cats.get("commitment"),
            department=cats.get("team") or cats.get("department"),
            apply_url=item.get("applyUrl") or item.get("hostedUrl"),
            source_url=item.get("hostedUrl"),
            posted_at=parse_datetime(item.get("createdAt")),
            salary_min=as_float(salary.get("min")),
            salary_max=as_float(salary.get("max")),
            salary_currency=salary.get("currency"),
            salary_period=_LEVER_INTERVALS.get(str(salary.get("interval"))),
            salary_text=collapse_ws(item.get("salaryDescriptionPlain")) or None,
            ats_type="lever",
            ats_slug=slug,
            raw={**item, "country": item.get("country")},
        )


# ---------------------------------------------------------------------------
# Ashby
# ---------------------------------------------------------------------------

_ASHBY_INTERVALS = {"1 YEAR": "year", "1 MONTH": "month", "1 WEEK": "week", "1 DAY": "day", "1 HOUR": "hour"}


class AshbyConnector(ATSBase):
    name = "ashby"
    label = "Ashby"
    homepage = "https://www.ashbyhq.com"
    API = "https://api.ashbyhq.com/posting-api/job-board"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return f"https://jobs.ashbyhq.com/{slug}"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        data = self.get_json(f"{self.API}/{slug}?includeCompensation=true")
        return [self.parse_job(slug, j, config) for j in data.get("jobs") or [] if j.get("isListed", True)]

    @classmethod
    def parse_job(cls, slug: str, item: dict[str, Any], config: dict[str, Any] | None = None) -> RawJob:
        addr = ((item.get("address") or {}).get("postalAddress") or {})
        locations = [item.get("location")] + [s.get("location") for s in item.get("secondaryLocations") or []]
        locations = [loc for loc in locations if loc]
        salary: dict[str, Any] = {}
        comp = item.get("compensation") or {}
        for c in comp.get("summaryComponents") or []:
            if c.get("compensationType") == "Salary" and (c.get("minValue") or c.get("maxValue")):
                salary = {"salary_min": as_float(c.get("minValue")), "salary_max": as_float(c.get("maxValue")),
                          "salary_currency": c.get("currencyCode"),
                          "salary_period": _ASHBY_INTERVALS.get(str(c.get("interval")).upper())}
                break
        workplace = item.get("workplaceType")
        return RawJob(
            source="ashby",
            source_job_id=cls.make_id(slug, item["id"]),
            company_name=(config or {}).get("company_name") or slug,
            title=item.get("title") or "",
            description_html=item.get("descriptionHtml"),
            description_text=item.get("descriptionPlain") or "",
            location_raw=", ".join(locations) or None,
            locations=locations + [x for x in [addr.get("addressCountry")] if x],
            remote=True if (item.get("isRemote") and workplace in (None, "Remote")) else None,
            workplace_type=workplace,
            employment_type=item.get("employmentType"),
            department=item.get("department") or item.get("team"),
            apply_url=item.get("applyUrl") or item.get("jobUrl"),
            source_url=item.get("jobUrl"),
            posted_at=parse_datetime(item.get("publishedAt")),
            salary_text=comp.get("compensationTierSummary"),
            ats_type="ashby",
            ats_slug=slug,
            raw=item,
            **salary,
        )


# ---------------------------------------------------------------------------
# Workable
# ---------------------------------------------------------------------------


class WorkableConnector(ATSBase):
    name = "workable"
    label = "Workable"
    homepage = "https://www.workable.com"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return f"https://apply.workable.com/{slug}/"

    def _widget(self, slug: str) -> dict[str, Any]:
        return self.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        data = self._widget(slug)
        return [self.parse_widget_job(slug, j, data.get("name")) for j in data.get("jobs") or []]

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob:
        slug = raw.source_job_id.split(":", 1)[0]
        full = self.fetch_one(slug, raw.native_id, config)
        if full is None:
            return raw
        return raw.merged(description_html=full.description_html, description_text="", detail_pending=False,
                          workplace_type=full.workplace_type or raw.workplace_type)

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        try:
            item = self.get_json(f"https://apply.workable.com/api/v2/accounts/{slug}/jobs/{job_id}")
        except BoardNotFound:
            return None
        if item.get("state") not in (None, "published"):
            return None
        return self.parse_detail(slug, item, (config or {}).get("company_name"))

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        try:
            data = self._widget(slug)
        except BoardNotFound:
            return BoardMeta(ats_type=self.name, slug=slug, exists=False)
        jobs = data.get("jobs") or []
        return BoardMeta(ats_type=self.name, slug=slug, exists=True, name=data.get("name"), job_count=len(jobs),
                         sample_titles=[j.get("title", "") for j in jobs[:8]])

    @classmethod
    def parse_widget_job(cls, slug: str, item: dict[str, Any], company: str | None) -> RawJob:
        locs = [", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
                for loc in item.get("locations") or [] if not loc.get("hidden")]
        primary = ", ".join(x for x in [item.get("city"), item.get("state"), item.get("country")] if x)
        return RawJob(
            source="workable",
            source_job_id=cls.make_id(slug, item["shortcode"]),
            company_name=company or slug,
            title=item.get("title") or "",
            description_html=item.get("description"),
            location_raw=primary or (locs[0] if locs else None),
            locations=[x for x in [primary, *locs] if x],
            remote=True if item.get("telecommuting") else None,
            workplace_type="remote" if item.get("telecommuting") else None,
            employment_type=item.get("employment_type"),
            department=item.get("department"),
            apply_url=item.get("application_url") or item.get("url"),
            source_url=item.get("url") or item.get("shortlink"),
            posted_at=parse_datetime(item.get("published_on") or item.get("created_at")),
            ats_type="workable",
            ats_slug=slug,
            detail_pending=not item.get("description"),
            raw=item,
        )

    @classmethod
    def parse_detail(cls, slug: str, item: dict[str, Any], company: str | None) -> RawJob:
        loc = item.get("location") or {}
        primary = ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
        body = "".join(
            f"<h3>{title}</h3>{item.get(key)}" if title else str(item.get(key))
            for key, title in (("description", None), ("requirements", "Requirements"), ("benefits", "Benefits"))
            if item.get(key)
        )
        shortcode = item.get("shortcode")
        return RawJob(
            source="workable",
            source_job_id=cls.make_id(slug, shortcode),
            company_name=company or slug,
            title=item.get("title") or "",
            description_html=body or None,
            location_raw=primary or None,
            locations=[primary] if primary else [],
            remote=True if item.get("remote") else None,
            workplace_type=item.get("workplace"),
            employment_type=item.get("type"),
            department=(item.get("department") or [None])[0] if isinstance(item.get("department"), list)
            else item.get("department"),
            apply_url=f"https://apply.workable.com/{slug}/j/{shortcode}/apply/",
            source_url=f"https://apply.workable.com/{slug}/j/{shortcode}/",
            posted_at=parse_datetime(item.get("published")),
            ats_type="workable",
            ats_slug=slug,
            raw=item,
        )


# ---------------------------------------------------------------------------
# SmartRecruiters
# ---------------------------------------------------------------------------


class SmartRecruitersConnector(ATSBase):
    name = "smartrecruiters"
    label = "SmartRecruiters"
    homepage = "https://www.smartrecruiters.com"
    API = "https://api.smartrecruiters.com/v1/companies"
    PAGE = 100
    MAX_PAGES = 20

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return f"https://jobs.smartrecruiters.com/{slug}"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        out: list[RawJob] = []
        offset = 0
        for _ in range(self.MAX_PAGES):
            data = self.get_json(f"{self.API}/{slug}/postings?limit={self.PAGE}&offset={offset}")
            content = data.get("content") or []
            out.extend(self.parse_posting(slug, item) for item in content)
            offset += len(content)
            if not content or offset >= int(data.get("totalFound") or 0):
                break
        return out

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob:
        slug = raw.source_job_id.split(":", 1)[0]
        full = self.fetch_one(slug, raw.native_id, config)
        return full if full is not None else raw

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        try:
            item = self.get_json(f"{self.API}/{slug}/postings/{job_id}")
        except BoardNotFound:
            return None
        if item.get("active") is False:
            return None
        return self.parse_posting(slug, item)

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        data = self.get_json(f"{self.API}/{slug}/postings?limit=10&offset=0")
        content = data.get("content") or []
        total = int(data.get("totalFound") or 0)
        # The API answers 200/empty for identifiers that don't exist, so an empty board == unknown.
        name = (content[0].get("company") or {}).get("name") if content else None
        return BoardMeta(ats_type=self.name, slug=slug, exists=total > 0, name=name, job_count=total,
                         sample_titles=[c.get("name", "") for c in content[:8]])

    @classmethod
    def parse_posting(cls, slug: str, item: dict[str, Any]) -> RawJob:
        loc = item.get("location") or {}
        full_loc = loc.get("fullLocation") or ", ".join(
            x for x in [loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()] if x)
        sections = ((item.get("jobAd") or {}).get("sections") or {})
        body = "".join(
            f"<h3>{sec.get('title') or ''}</h3>{sec.get('text') or ''}"
            for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
            if (sec := sections.get(key)) and sec.get("text")
        )
        identifier = (item.get("company") or {}).get("identifier") or slug
        posting_url = item.get("postingUrl") or f"https://jobs.smartrecruiters.com/{identifier}/{item['id']}"
        workplace = "remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else None
        return RawJob(
            source="smartrecruiters",
            source_job_id=cls.make_id(slug, item["id"]),
            company_name=(item.get("company") or {}).get("name") or slug,
            title=item.get("name") or "",
            description_html=body or None,
            location_raw=re.sub(r"(,\s*)+", ", ", full_loc).strip(", ") or None,
            locations=[x for x in [loc.get("city"), (loc.get("country") or "").upper()] if x],
            remote=True if loc.get("remote") else None,
            workplace_type=workplace,
            employment_type=(item.get("typeOfEmployment") or {}).get("label"),
            department=(item.get("department") or {}).get("label") or (item.get("function") or {}).get("label"),
            apply_url=item.get("applyUrl") or posting_url,
            source_url=posting_url,
            posted_at=parse_datetime(item.get("releasedDate")),
            ats_type="smartrecruiters",
            ats_slug=slug,
            detail_pending=not body,
            raw=item,
        )


# ---------------------------------------------------------------------------
# Recruitee
# ---------------------------------------------------------------------------


class RecruiteeConnector(ATSBase):
    name = "recruitee"
    label = "Recruitee"
    homepage = "https://recruitee.com"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return f"https://{slug}.recruitee.com/"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        data = self.get_json(f"https://{slug}.recruitee.com/api/offers/")
        return [self.parse_offer(slug, o) for o in data.get("offers") or [] if o.get("status", "published") ==
                "published"]

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        try:
            data = self.get_json(f"https://{slug}.recruitee.com/api/offers/{job_id}")
        except BoardNotFound:
            return None
        offer = data.get("offer") or {}
        if not offer or offer.get("status") not in (None, "published"):
            return None
        return self.parse_offer(slug, offer)

    @classmethod
    def parse_offer(cls, slug: str, item: dict[str, Any]) -> RawJob:
        salary = item.get("salary") or {}
        body = (item.get("description") or "") + (item.get("requirements") or "")
        locs = [loc.get("name") or ", ".join(x for x in [loc.get("city"), loc.get("country")] if x)
                for loc in item.get("locations") or []]
        workplace = "remote" if item.get("remote") else "hybrid" if item.get("hybrid") else (
            "onsite" if item.get("on_site") else None)
        return RawJob(
            source="recruitee",
            source_job_id=cls.make_id(slug, item["id"]),
            company_name=item.get("company_name") or slug,
            title=item.get("title") or "",
            description_html=body or None,
            location_raw=item.get("location") or None,
            locations=[x for x in [item.get("location"), *locs, item.get("country")] if x],
            remote=True if item.get("remote") else None,
            workplace_type=workplace,
            employment_type=item.get("employment_type_code"),
            department=item.get("department"),
            apply_url=item.get("careers_apply_url") or item.get("careers_url"),
            source_url=item.get("careers_url"),
            posted_at=parse_datetime(item.get("published_at") or item.get("created_at")),
            salary_min=as_float(salary.get("min")),
            salary_max=as_float(salary.get("max")),
            salary_currency=salary.get("currency"),
            salary_period=salary.get("period"),
            ats_type="recruitee",
            ats_slug=slug,
            updated_marker=item.get("updated_at"),
            raw=item,
        )


# ---------------------------------------------------------------------------
# Personio (XML feed)
# ---------------------------------------------------------------------------

_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)


class PersonioConnector(ATSBase):
    name = "personio"
    label = "Personio"
    homepage = "https://www.personio.com"

    @staticmethod
    def _host(slug: str, config: dict[str, Any] | None) -> str:
        tld = (config or {}).get("tld") or "de"
        return f"https://{slug}.jobs.personio.{tld}"

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return self._host(slug, config) + "/"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        body = self.get_bytes(f"{self._host(slug, config)}/xml?language=en")
        return self.parse_feed(slug, body, config)

    @classmethod
    def parse_feed(cls, slug: str, body: bytes, config: dict[str, Any] | None = None) -> list[RawJob]:
        try:
            root = etree.fromstring(body, parser=_XML_PARSER)
        except etree.XMLSyntaxError as exc:
            raise SourceError(f"personio {slug}: invalid XML ({exc})") from exc
        if root is None or root.tag != "workzag-jobs":
            raise BoardNotFound(f"personio {slug}: not a Personio job feed")
        host = cls._host(slug, config)
        out: list[RawJob] = []
        for pos in root.findall("position"):
            def txt(tag: str, node: Any = pos) -> str:
                el = node.find(tag)
                return (el.text or "").strip() if el is not None and el.text else ""

            sections, values = [], []
            for jd in pos.findall("jobDescriptions/jobDescription"):
                sections.append(f"<h3>{txt('name', jd)}</h3>{txt('value', jd)}")
                values.append(txt("value", jd))
            body_html = "".join(sections)
            title = txt("name")
            if re.search(r"\btest\b", title, re.I) and len(html_to_text("".join(values))) < 120:
                continue  # Personio accounts often contain unpublished test postings
            offices = [txt("office")] + [(o.text or "").strip() for o in pos.findall("additionalOffices/office")]
            offices = [o for o in offices if o]
            job_id = txt("id")
            url = txt("applyUrl") or f"{host}/job/{job_id}"
            schedule = txt("schedule")
            out.append(RawJob(
                source="personio",
                source_job_id=cls.make_id(slug, job_id),
                company_name=txt("subcompany") or (config or {}).get("company_name") or slug,
                title=title,
                description_html=body_html or None,
                location_raw=", ".join(offices) or None,
                locations=offices,
                remote=_remote_from_text(*offices),
                employment_type="part_time" if "part" in schedule else txt("employmentType") or schedule,
                department=txt("department") or None,
                apply_url=url,
                source_url=url,
                posted_at=parse_datetime(txt("createdAt")),
                ats_type="personio",
                ats_slug=slug,
                raw={"id": job_id, "seniority": txt("seniority"), "schedule": schedule,
                     "yearsOfExperience": txt("yearsOfExperience"), "occupation": txt("occupation"),
                     "recruitingCategory": txt("recruitingCategory"), "keywords": txt("keywords")},
            ))
        return out


# ---------------------------------------------------------------------------
# Workday (public career-site JSON). Only for companies configured with host/tenant/site.
# ---------------------------------------------------------------------------


class WorkdayConnector(ATSBase):
    name = "workday"
    label = "Workday"
    homepage = "https://www.workday.com"
    complete_listing = False  # searches by keyword: closures are found by jobs.verify_active instead
    DEFAULT_TERMS: ClassVar[list[str]] = ["AI engineer", "machine learning", "software engineer", "python"]
    PAGE = 20

    @staticmethod
    def _cfg(slug: str, config: dict[str, Any] | None) -> tuple[str, str, str]:
        cfg = config or {}
        host, site = cfg.get("host"), cfg.get("site")
        if not host or not site:
            raise SourceError(f"workday {slug}: ats_config needs host and site")
        tenant = cfg.get("tenant") or host.split(".")[0]
        return host, tenant, site

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        host, _, site = self._cfg(slug, config)
        return f"https://{host}/{site}"

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        host, tenant, site = self._cfg(slug, config)
        cfg = config or {}
        terms = cfg.get("search_terms") or self.DEFAULT_TERMS
        max_pages = int(cfg.get("max_pages", 1))
        seen: dict[str, RawJob] = {}
        for term in terms:
            for page in range(max_pages):
                try:
                    data = self.http.post_json(
                        f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                        {"appliedFacets": {}, "limit": self.PAGE, "offset": page * self.PAGE, "searchText": term},
                        headers={"Accept": "application/json"},
                    )
                except HttpError as exc:
                    if exc.status in (404, 422):
                        raise BoardNotFound(str(exc)) from exc
                    raise SourceError(str(exc)) from exc
                postings = data.get("jobPostings") or []
                for p in postings:
                    raw = self.parse_listing(slug, p, host, site, cfg.get("company_name"))
                    seen.setdefault(raw.source_job_id, raw)
                if len(postings) < self.PAGE:
                    break
        return list(seen.values())

    def hydrate(self, raw: RawJob, config: dict[str, Any] | None = None) -> RawJob:
        full = self.fetch_one(raw.source_job_id.split(":", 1)[0], raw.native_id, config)
        return full if full is not None else raw

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        host, tenant, site = self._cfg(slug, config)
        try:
            data = self.http.get_json(f"https://{host}/wday/cxs/{tenant}/{site}/job/{job_id}",
                                      headers={"Accept": "application/json"})
        except HttpError as exc:
            if exc.status in (404, 410):
                return None
            raise SourceError(str(exc)) from exc
        info = data.get("jobPostingInfo") or {}
        if not info or info.get("posted") is False:
            return None
        return self.parse_detail(slug, data, host, site, (config or {}).get("company_name"))

    def board_meta(self, slug: str, config: dict[str, Any] | None = None) -> BoardMeta:
        host, tenant, site = self._cfg(slug, config)
        try:
            data = self.http.post_json(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                                       {"appliedFacets": {}, "limit": 5, "offset": 0, "searchText": ""},
                                       headers={"Accept": "application/json"})
        except HttpError:
            return BoardMeta(ats_type=self.name, slug=slug, exists=False, config=dict(config or {}))
        postings = data.get("jobPostings") or []
        return BoardMeta(ats_type=self.name, slug=slug, exists=True, job_count=int(data.get("total") or 0),
                         sample_titles=[p.get("title", "") for p in postings], config=dict(config or {}))

    @classmethod
    def parse_listing(cls, slug: str, p: dict[str, Any], host: str, site: str, company: str | None) -> RawJob:
        path = p.get("externalPath") or ""
        job_id = path.rstrip("/").rsplit("/", 1)[-1]
        url = f"https://{host}/{site}{path}"
        posted = parse_relative_posted(p.get("postedOn"), datetime.now(UTC))
        return RawJob(
            source="workday",
            source_job_id=cls.make_id(slug, job_id),
            company_name=company or slug,
            title=p.get("title") or "",
            location_raw=p.get("locationsText"),
            locations=[p["locationsText"]] if p.get("locationsText") else [],
            remote=_remote_from_text(p.get("locationsText"), p.get("remoteType")),
            workplace_type=p.get("remoteType"),
            apply_url=url,
            source_url=url,
            posted_at=posted,
            ats_type="workday",
            ats_slug=slug,
            detail_pending=True,
            raw={**p, "posted_at_approx": True},
        )

    @classmethod
    def parse_detail(cls, slug: str, data: dict[str, Any], host: str, site: str, company: str | None) -> RawJob:
        info = data.get("jobPostingInfo") or {}
        job_id = info.get("jobPostingId") or info.get("id")
        url = info.get("externalUrl") or f"https://{host}/{site}/job/{job_id}"
        locs = [info.get("location")] + list(info.get("additionalLocations") or [])
        country = ((info.get("jobRequisitionLocation") or {}).get("country") or {})
        org = (data.get("hiringOrganization") or {}).get("name")
        return RawJob(
            source="workday",
            source_job_id=cls.make_id(slug, job_id),
            company_name=company or org or slug,
            title=info.get("title") or "",
            description_html=info.get("jobDescription"),
            location_raw=info.get("location"),
            locations=[x for x in [*locs, country.get("descriptor")] if x],
            remote=_remote_from_text(info.get("location"), info.get("remoteType")),
            workplace_type=info.get("remoteType"),
            employment_type=info.get("timeType"),
            apply_url=url,
            source_url=url,
            posted_at=parse_datetime(info.get("startDate")) or parse_relative_posted(info.get("postedOn")),
            ats_type="workday",
            ats_slug=slug,
            raw={k: v for k, v in info.items() if k != "jobDescription"} | {"country_code": country.get("alpha2Code")},
        )


ATS_CONNECTORS: dict[str, type[ATSBase]] = {
    "greenhouse": GreenhouseConnector,
    "lever": LeverConnector,
    "ashby": AshbyConnector,
    "workable": WorkableConnector,
    "smartrecruiters": SmartRecruitersConnector,
    "recruitee": RecruiteeConnector,
    "personio": PersonioConnector,
    "workday": WorkdayConnector,
}
