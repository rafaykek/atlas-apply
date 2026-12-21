"""Job-alert emails from the user's own mailbox (LinkedIn, Indeed, Wellfound, Otta / Welcome to the Jungle,
Glassdoor). This is the only way Atlas Apply ingests those platforms: their terms forbid scraping, but the user
may subscribe to alerts and Atlas Apply may read the user's own mail (via ``app.integrations.email_imap``).

``parse_alert_email(sender, subject, html, text)`` extracts title, company, location and a clean job URL
(tracking parameters stripped, redirect wrappers unwrapped where the target is in the URL).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from bs4 import BeautifulSoup, Tag

from app.sources.base import BaseConnector, RawJob, SourceUnavailable
from app.sources.text import collapse_ws, extract_urls, strip_tracking

log = logging.getLogger("atlas.sources.email_alerts")


@dataclass(frozen=True)
class Platform:
    source: str
    sender: re.Pattern[str]
    job_url: re.Pattern[str]  # group "id" identifies the posting

    def canonical(self, job_id: str, url: str) -> str:
        if self.source == "linkedin":
            return f"https://www.linkedin.com/jobs/view/{job_id}/"
        if self.source == "indeed":
            host = urlsplit(url).netloc or "www.indeed.com"
            return f"https://{host}/viewjob?jk={job_id}"
        if self.source == "glassdoor":
            return f"https://www.glassdoor.com/job-listing/j?jl={job_id}"
        return strip_tracking(url) or url


PLATFORMS = [
    Platform("linkedin", re.compile(r"linkedin\.com", re.I),
             re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[\w-]*-)?(?P<id>\d{6,})", re.I)),
    Platform("indeed", re.compile(r"indeed\.", re.I),
             re.compile(r"indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead/clk|m/viewjob|applystart)[^\"'\s]*?[?&]jk="
                        r"(?P<id>[0-9a-f]{12,20})", re.I)),
    Platform("glassdoor", re.compile(r"glassdoor\.", re.I),
             re.compile(r"glassdoor\.[a-z.]+/[^\"'\s]*?(?:[?&](?:jl|jobListingId)=)(?P<id>\d{6,})", re.I)),
    Platform("wellfound", re.compile(r"wellfound\.com|angel\.co", re.I),
             re.compile(r"(?:wellfound\.com|angel\.co)/(?:company/[\w-]+/)?jobs/(?P<id>\d{4,})(?:-[\w-]+)?", re.I)),
    Platform("otta", re.compile(r"otta\.com|welcometothejungle\.com", re.I),
             re.compile(r"(?:app\.otta\.com|app\.welcometothejungle\.com|otta\.com)/jobs/(?P<id>[A-Za-z0-9_-]{5,})",
                        re.I)),
]
_NOISE_TEXT = re.compile(
    r"^(view( job)?|apply( now)?|easy apply|see (all )?jobs?|see more|save|more jobs|unsubscribe|new|"
    r"actively recruiting|promoted|be an early applicant|\d+ (applicants?|connections?).*|.*\bago)$", re.I)
_SPLIT = re.compile(r"\s+[·•|]\s+|\s+-\s+|\s+–\s+")


def platform_for(sender: str | None, html: str | None, text: str | None) -> Platform | None:
    s = sender or ""
    for p in PLATFORMS:
        if p.sender.search(s):
            return p
    body = (html or "") + (text or "")
    for p in PLATFORMS:  # forwarded alerts: decide by links
        if p.job_url.search(body):
            return p
    return None


def _unwrap(url: str) -> str:
    """Follow redirect wrappers that carry the target in a query parameter (url=, u=, dest=, redirect=)."""
    for _ in range(3):
        qs = parse_qs(urlsplit(url).query)
        target = next((qs[k][0] for k in ("url", "u", "dest", "destination", "redirect", "target") if k in qs), None)
        if not target or not target.startswith("http"):
            return url
        url = unquote(target)
    return url


def _card_lines(anchor: Tag, job_id: str, platform: Platform) -> list[str]:
    """Text lines of the smallest ancestor that contains this job's links but no other job's."""
    node: Tag | None = anchor
    best: Tag = anchor
    for _ in range(8):
        node = node.parent if node is not None else None
        if node is None or node.name in ("body", "html", "[document]"):
            break
        ids = {m.group("id") for a in node.find_all("a", href=True) if (m := platform.job_url.search(_unwrap(a["href"])))}
        if ids and ids != {job_id}:
            break
        best = node
    lines = [collapse_ws(x) for x in best.get_text("\n").split("\n")]
    return [ln for ln in lines if ln and not _NOISE_TEXT.match(ln) and not re.fullmatch(r"[-–—·•|,]+", ln)]


def parse_alert_email(sender: str | None, subject: str | None, html: str | None, text: str | None) -> list[RawJob]:
    """Extract postings from a job-alert email. Unknown senders/formats return []."""
    platform = platform_for(sender, html, text)
    if platform is None:
        return []
    jobs: dict[str, dict[str, Any]] = {}
    if html:
        soup = BeautifulSoup(html, "lxml")
        for a in soup.find_all("a", href=True):
            url = _unwrap(str(a["href"]))
            m = platform.job_url.search(url)
            if not m:
                continue
            job_id = m.group("id")
            entry = jobs.setdefault(job_id, {"url": url, "anchors": []})
            label = collapse_ws(a.get_text(" "))
            if label and not _NOISE_TEXT.match(label):
                entry["anchors"].append((label, a))
        for job_id, entry in jobs.items():
            anchors = entry["anchors"]
            title = max((lbl for lbl, _ in anchors), key=len, default="") if anchors else ""
            anchor = anchors[0][1] if anchors else None
            lines = _card_lines(anchor, job_id, platform) if anchor is not None else []
            if not title and lines:
                title = lines[0]
            rest = [ln for ln in lines if ln != title and title not in ln]
            company, location = _company_location(rest)
            entry.update(title=title, company=company, location=location, lines=lines[:8])
    elif text:
        lines = [collapse_ws(x) for x in text.split("\n")]
        for i, line in enumerate(lines):
            for url in extract_urls(line):
                url = _unwrap(url)
                m = platform.job_url.search(url)
                if not m or m.group("id") in jobs:
                    continue
                before = [ln for ln in lines[max(0, i - 3):i] if ln and not _NOISE_TEXT.match(ln)
                          and not ln.startswith("http")]
                title = before[0] if before else ""
                company, location = _company_location(before[1:])
                jobs[m.group("id")] = {"url": url, "title": title, "company": company, "location": location,
                                       "lines": before}
    out: list[RawJob] = []
    for job_id, entry in jobs.items():
        title = entry.get("title") or ""
        if not title or len(title) > 200:
            continue
        url = platform.canonical(job_id, entry["url"])
        location = entry.get("location")
        out.append(RawJob(
            source=platform.source,
            source_job_id=job_id,
            company_name=entry.get("company") or "Unknown company",
            title=title,
            location_raw=location,
            locations=[location] if location else [],
            remote=True if location and re.search(r"\bremote\b", location, re.I) else None,
            apply_url=url,
            source_url=url,
            raw={"email_subject": (subject or "")[:300], "card": entry.get("lines") or [], "platform": platform.source},
        ))
    return out


def _company_location(lines: list[str]) -> tuple[str | None, str | None]:
    if not lines:
        return None, None
    first = lines[0]
    parts = [p.strip() for p in _SPLIT.split(first) if p.strip()]
    if len(parts) >= 2:
        return parts[0], parts[1]
    location = lines[1] if len(lines) > 1 and len(lines[1]) < 120 else None
    return first if len(first) < 120 else None, location


class EmailAlertsConnector(BaseConnector):
    name = "email_alerts"
    label = "Job alert emails (LinkedIn, Indeed, Wellfound, Otta, Glassdoor)"
    kind = "email"

    def requirement_status(self) -> tuple[bool, str | None]:
        try:
            from app.integrations import email_imap  # noqa: F401
        except ImportError:
            return False, "requires IMAP (mail integration not installed)"
        from app.config import get_settings

        if get_settings().imap_host:
            return True, None
        try:
            from app.db import session_scope
            from app.models import IntegrationCredential

            with session_scope() as s:
                cred = s.get(IntegrationCredential, "imap")
                if cred is not None and cred.enabled and cred.secret_encrypted:
                    return True, None
        except Exception:  # noqa: BLE001
            pass
        return False, "requires IMAP (configure Settings → Integrations → IMAP)"

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        ready, reason = self.requirement_status()
        if not ready:
            raise SourceUnavailable(reason or "requires IMAP")
        from app.integrations.email_imap import fetch_messages

        since = options.get("since")
        if isinstance(since, str):
            since = datetime.fromisoformat(since)
        since = since or datetime.now(UTC) - timedelta(days=int(options.get("lookback_days", 3)))
        allowed = set(options.get("platforms") or [p.source for p in PLATFORMS])
        messages = fetch_messages(folder=options.get("folder", "INBOX"), since=since,
                                  limit=int(options.get("limit", 200)))
        for msg in messages:
            platform = platform_for(getattr(msg, "from_address", None), None, None)
            if platform is None or platform.source not in allowed:
                continue
            try:
                jobs = parse_alert_email(msg.from_address, msg.subject, msg.html, msg.text)
            except Exception:  # noqa: BLE001 - one odd email must not stop the sync
                log.exception("could not parse alert email %s", getattr(msg, "message_id", "?"))
                continue
            for job in jobs:
                job.raw["message_id"] = getattr(msg, "message_id", None)
                if getattr(msg, "date", None):
                    job.posted_at = msg.date if msg.date.tzinfo else msg.date.replace(tzinfo=UTC)
                yield job

