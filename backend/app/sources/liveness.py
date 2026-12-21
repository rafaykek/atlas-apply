"""Is a stored job posting still open?

ATS postings are checked through the vendor API (``fetch_one``; boards without a single-posting endpoint are
listed once per run and cached). Everything else gets a polite HTTP check of the listing/apply URL:
404/410, a redirect to a board's error/landing page, or "no longer available" wording means closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from app.core.http import HttpError, RobotsDisallowed, get_http
from app.intel.ats_detect import parse_ats_job_url
from app.intel.dedupe import ATS_SOURCES
from app.models import Job
from app.sources.base import BoardNotFound, RawJob, SourceError

Status = Literal["open", "closed", "unknown"]

CLOSED_MARKERS = re.compile(
    r"(no longer (available|accepting applications|open|active|posted)|this (job|position|role|posting|vacancy) "
    r"(has been|is|was) (closed|filled|removed|expired)|job (has )?expired|position (has been )?filled|"
    r"posting (has )?(closed|expired)|applications? (are|is) (now )?closed|job not found|job is closed|"
    r"vacancy (is )?closed|stellenanzeige ist nicht mehr|nicht mehr verf[üu]gbar|offre n'est plus disponible|"
    r"the page you are looking for (does not|doesn't) exist)",
    re.IGNORECASE,
)


@dataclass
class Liveness:
    status: Status
    reason: str
    raw: RawJob | None = None


class LivenessChecker:
    """Reusable within one verification run (caches board listings for list-only ATSs)."""

    LIST_ONLY = {"ashby", "personio"}

    def __init__(self) -> None:
        self._boards: dict[tuple[str, str], dict[str, RawJob] | None] = {}

    def _ats_check(self, ats: str, slug: str, native_id: str, config: dict[str, Any]) -> Liveness:
        from app.sources.registry import get_connector

        connector = get_connector(ats)
        try:
            if ats in self.LIST_ONLY:
                key = (ats, slug.lower())
                if key not in self._boards:
                    try:
                        self._boards[key] = {j.native_id: j for j in connector.fetch_board(slug, config)}
                    except BoardNotFound:
                        self._boards[key] = None
                board = self._boards[key]
                found = board.get(native_id) if board is not None else None
            else:
                found = connector.fetch_one(slug, native_id, config)
        except SourceError as exc:
            return Liveness("unknown", f"{ats} check failed: {exc}"[:300])
        if found is None:
            return Liveness("closed", f"no longer listed on {connector.label}")
        return Liveness("open", f"listed on {connector.label}", found)

    def _http_check(self, url: str) -> Liveness:
        http = get_http()
        try:
            resp = http.get(url, respect_robots=True, retries=1, expected=(200, 404, 410))
        except RobotsDisallowed:
            return Liveness("unknown", "robots.txt disallows checking this page")
        except HttpError as exc:
            if exc.status in (401, 403, 429):
                return Liveness("unknown", f"page not checkable (HTTP {exc.status})")
            return Liveness("unknown", f"check failed: {exc}"[:300])
        if resp.status_code in (404, 410):
            return Liveness("closed", f"listing returns HTTP {resp.status_code}")
        final = str(resp.url)
        if "error=true" in final:
            return Liveness("closed", "redirected to the board's error page")
        req_path, final_path = urlsplit(url).path.rstrip("/"), urlsplit(final).path.rstrip("/")
        if req_path.count("/") >= 2 and final_path.count("/") < req_path.count("/") - 1 and \
                urlsplit(url).netloc == urlsplit(final).netloc:
            return Liveness("closed", "listing redirects to a generic page")
        m = CLOSED_MARKERS.search(resp.text[:300000])
        if m:
            return Liveness("closed", f"page says '{m.group(0)}'")
        return Liveness("open", "listing page is reachable")

    def check(self, job: Job) -> Liveness:
        config = dict(job.company.ats_config or {}) if job.company is not None and \
            job.company.ats_type == job.source else {}
        if job.company is not None:
            config.setdefault("company_name", job.company.name)
        if job.source in ATS_SOURCES and ":" in job.source_job_id:
            slug, native = job.source_job_id.split(":", 1)
            return self._ats_check(job.source, slug, native, config)
        for url in (job.apply_url, job.source_url):
            ref = parse_ats_job_url(url)
            if ref is not None and ref.slug and ref.ats_type != "workday":
                return self._ats_check(ref.ats_type, ref.slug, ref.job_id, {})
        url = job.source_url or job.apply_url
        if not url or not url.startswith("http") or "news.ycombinator.com" in url:
            target = job.apply_url if job.apply_url and "news.ycombinator.com" not in job.apply_url else None
            if not target:
                return Liveness("unknown", "no checkable URL")
            url = target
        return self._http_check(url)
