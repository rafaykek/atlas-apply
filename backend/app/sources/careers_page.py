"""Generic company careers pages: schema.org ``JobPosting`` JSON-LD + embedded-ATS detection.

Used for tracked companies whose ``ats_type`` is ``careers_page`` (``ats_slug`` = careers URL). Crawling
honours robots.txt (``respect_robots=True``) and is capped (``max_pages``, default 25 job pages).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from app.core.http import HttpError, RobotsDisallowed
from app.intel.ats_detect import AtsMatch, detect_ats_details
from app.sources.base import ATSBase, BoardNotFound, RawJob, SourceError
from app.sources.text import as_float, collapse_ws, domain_of, parse_datetime

_JOB_LINK = re.compile(r"/(jobs?|careers?|positions?|openings?|vacanc(y|ies)|stellen(angebote)?|join)/[^?#]*[\w-]{4,}",
                       re.IGNORECASE)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _types(node: dict[str, Any]) -> set[str]:
    return {str(t) for t in _as_list(node.get("@type"))}


def iter_jsonld_jobpostings(html: str) -> list[dict[str, Any]]:
    """All JobPosting objects in a page's JSON-LD (handles @graph, top-level lists and ItemList wrappers)."""
    soup = BeautifulSoup(html, "lxml")
    found: list[dict[str, Any]] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(node, list):
            for n in node:
                walk(n, depth + 1)
        elif isinstance(node, dict):
            if "JobPosting" in _types(node):
                found.append(node)
                return
            for key in ("@graph", "itemListElement", "item", "mainEntity", "hasPart"):
                if key in node:
                    walk(node[key], depth + 1)

    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        payload = (script.string or script.get_text() or "").strip()
        payload = re.sub(r"^\s*<!--|-->\s*$|^\s*//\s*<!\[CDATA\[|//\s*\]\]>\s*$", "", payload)
        if not payload:
            continue
        try:
            data = json.loads(payload, strict=False)
        except ValueError:
            try:  # tolerate trailing commas
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", payload), strict=False)
            except ValueError:
                continue
        walk(data)
    return found


def _place(loc: Any) -> str | None:
    if isinstance(loc, str):
        return collapse_ws(loc) or None
    if not isinstance(loc, dict):
        return None
    addr = loc.get("address") or loc
    if isinstance(addr, str):
        return collapse_ws(addr) or None
    country = addr.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name") or country.get("identifier")
    parts = [addr.get("addressLocality"), addr.get("addressRegion"), country]
    text = ", ".join(str(p) for p in parts if p)
    return text or loc.get("name")


def jobposting_to_raw(node: dict[str, Any], page_url: str, company_hint: str | None = None) -> RawJob | None:
    title = collapse_ws(node.get("title") or node.get("name"))
    if not title:
        return None
    org = node.get("hiringOrganization")
    org_name = org.get("name") if isinstance(org, dict) else org if isinstance(org, str) else None
    org_url = org.get("sameAs") or org.get("url") if isinstance(org, dict) else None
    locations = [p for p in (_place(x) for x in _as_list(node.get("jobLocation"))) if p]
    applicant = [_place(x) or (x.get("name") if isinstance(x, dict) else None)
                 for x in _as_list(node.get("applicantLocationRequirements"))]
    applicant = [a for a in applicant if a]
    remote = "TELECOMMUTE" in str(node.get("jobLocationType", "")).upper() or None
    salary: dict[str, Any] = {}
    base = node.get("baseSalary")
    if isinstance(base, dict):
        value = base.get("value")
        if isinstance(value, dict):
            salary = {"salary_min": as_float(value.get("minValue") or value.get("value")),
                      "salary_max": as_float(value.get("maxValue") or value.get("value")),
                      "salary_period": value.get("unitText")}
        elif value is not None:
            salary = {"salary_min": as_float(value), "salary_max": as_float(value)}
        salary["salary_currency"] = base.get("currency")
    ident = node.get("identifier")
    ident = ident.get("value") if isinstance(ident, dict) else ident
    url = node.get("url") or page_url
    native = str(ident) if ident else hashlib.sha1(f"{url}|{title}".encode()).hexdigest()[:16]
    host = domain_of(page_url) or "site"
    return RawJob(
        source="careers_page",
        source_job_id=f"{host}:{native}",
        company_name=org_name or company_hint or host,
        company_website=org_url if isinstance(org_url, str) else None,
        title=title,
        description_html=node.get("description"),
        location_raw="; ".join(locations) or ("Remote" if remote else None),
        locations=locations + applicant,
        remote=remote,
        workplace_type="remote" if remote else None,
        employment_type=node.get("employmentType"),
        apply_url=urljoin(page_url, url),
        source_url=urljoin(page_url, url),
        posted_at=parse_datetime(node.get("datePosted")),
        **{k: v for k, v in salary.items() if v is not None},
        raw={k: v for k, v in node.items() if k not in ("description",)},
    )


@dataclass
class CareersPageResult:
    jobs: list[RawJob] = field(default_factory=list)
    detected_ats: AtsMatch | None = None
    pages_fetched: int = 0
    complete: bool = True


class CareersPageConnector(ATSBase):
    name = "careers_page"
    label = "Company careers pages"
    homepage = None

    def board_url(self, slug: str, config: dict[str, Any] | None = None) -> str:
        return slug

    def _get(self, url: str) -> tuple[str, str]:
        try:
            resp = self.http.get(url, respect_robots=True, retries=1)
        except RobotsDisallowed as exc:
            raise SourceError(f"robots.txt disallows {url}") from exc
        except HttpError as exc:
            if exc.status in (404, 410):
                raise BoardNotFound(str(exc)) from exc
            raise SourceError(str(exc)) from exc
        return str(resp.url), resp.text

    def inspect(self, url: str, config: dict[str, Any] | None = None) -> CareersPageResult:
        cfg = config or {}
        max_pages = int(cfg.get("max_pages", 25))
        company = cfg.get("company_name")
        final_url, html = self._get(url)
        result = CareersPageResult(pages_fetched=1)
        result.detected_ats = detect_ats_details(final_url) or detect_ats_details(html)
        seen: dict[str, RawJob] = {}
        for node in iter_jsonld_jobpostings(html):
            raw = jobposting_to_raw(node, final_url, company)
            if raw:
                seen.setdefault(raw.source_job_id, raw)
        if result.detected_ats is None:
            base_host = urlsplit(final_url).netloc
            links: list[str] = []
            for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
                href = urljoin(final_url, str(a["href"]).split("#")[0])
                if urlsplit(href).netloc == base_host and _JOB_LINK.search(urlsplit(href).path) \
                        and href.rstrip("/") != final_url.rstrip("/") and href not in links:
                    links.append(href)
            result.complete = len(links) <= max_pages
            for link in links[:max_pages]:
                try:
                    page_url, page_html = self._get(link)
                except SourceError:
                    continue
                result.pages_fetched += 1
                for node in iter_jsonld_jobpostings(page_html):
                    raw = jobposting_to_raw(node, page_url, company)
                    if raw:
                        seen.setdefault(raw.source_job_id, raw)
        result.jobs = list(seen.values())
        return result

    def fetch_board(self, slug: str, config: dict[str, Any] | None = None) -> list[RawJob]:
        return self.inspect(slug, config).jobs

    def fetch_one(self, slug: str, job_id: str, config: dict[str, Any] | None = None) -> RawJob | None:
        jobs = self.fetch_board(slug, config)
        return next((j for j in jobs if j.native_id == job_id), None)
