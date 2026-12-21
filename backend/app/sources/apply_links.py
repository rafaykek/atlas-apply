"""Resolve where to actually apply for a posting found on an aggregator.

Aggregators (Arbeitnow, Himalayas, Remotive, …) list jobs on their own pages; the application itself lives on
the employer's ATS or careers site. Their "Apply" button is usually an internal link that redirects there.
Preparing or submitting an application against the aggregator page would fill the wrong form (often a
newsletter / job-alert signup), so application preparation always resolves the real destination first.

Sites whose terms forbid automated access (LinkedIn, Indeed, Glassdoor, Wellfound, Otta) are never fetched:
postings from them are applied to manually unless the same job is found on the employer's own board.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

log = logging.getLogger("atlas.sources.apply_links")

# Job aggregators whose listing pages are not application forms (fetching them is permitted; robots.txt applies).
# An entry ending in "." matches the site under any country domain (arbeitnow.com, arbeitnow.co.uk, arbeitnow.de).
AGGREGATOR_HOSTS = (
    "arbeitnow.", "himalayas.app", "remotive.com", "remoteok.com", "remoteok.io", "jobicy.com",
    "weworkremotely.com", "workingnomads.com", "news.ycombinator.com", "workatastartup.com",
)
# Never fetched automatically (site terms). Apply manually.
NO_FETCH_HOSTS = (
    "linkedin.com", "indeed.com", "glassdoor.", "wellfound.com", "angel.co", "otta.com", "welcometothejungle.com",
)
_APPLY_TEXT = re.compile(r"\bapply\b|\bbewerben\b|\bpostuler\b|\bsolliciteer\b", re.I)
_SKIP_HREF = re.compile(r"/(?:blog|news|guides?|login|signin|signup|register|pricing|post-a-job|employers?)\b", re.I)
_TRACKING_PARAMS = re.compile(r"^(?:utm_[a-z]+|ref|source|src|gh_src|lever-source|lever-origin)$", re.I)


def _host(url: str | None) -> str:
    return (urlparse(url or "").hostname or "").lower()


def _host_in(host: str, domains: tuple[str, ...]) -> bool:
    def match(d: str) -> bool:
        if d.endswith("."):  # site name under any TLD, at a label boundary
            return host.startswith(d) or ("." + d) in host
        return host == d or host.endswith("." + d)

    return any(match(d) for d in domains)


def is_aggregator(url: str | None) -> bool:
    return _host_in(_host(url), AGGREGATOR_HOSTS)


def is_no_fetch(url: str | None) -> bool:
    return _host_in(_host(url), NO_FETCH_HOSTS)


def is_listing_only(url: str | None) -> bool:
    """True for URLs that point at a job board listing rather than an employer's application."""
    return is_aggregator(url) or is_no_fetch(url)


def strip_tracking(url: str) -> str:
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_PARAMS.match(k)]
    return urlunparse(parts._replace(query=urlencode(query)))


def _candidate_links(page_url: str, html: str) -> list[str]:
    """Apply links on an aggregator listing, best first: direct ATS job URLs, then "Apply" buttons."""
    from bs4 import BeautifulSoup

    from app.intel.ats_detect import parse_ats_job_url

    soup = BeautifulSoup(html, "lxml")
    ats: list[str] = []
    apply: list[str] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, str(a["href"]).strip())
        if not href.startswith("http") or _SKIP_HREF.search(urlparse(href).path):
            continue
        if parse_ats_job_url(href) is not None:
            ats.append(href)
            continue
        label = " ".join([a.get_text(" ", strip=True), str(a.get("title") or ""), str(a.get("aria-label") or "")])
        if _APPLY_TEXT.search(label) or re.search(r"/apply\b", urlparse(href).path, re.I):
            apply.append(href)
    seen: set[str] = set()
    return [u for u in [*ats, *apply] if not (u in seen or seen.add(u))]


def resolve_apply_url(url: str | None) -> tuple[str | None, str]:
    """(employer application URL or None, explanation).

    Direct (non-aggregator) URLs are returned unchanged. For aggregator listings the page's apply link is
    followed (redirects included) until it leaves the aggregator. ``None`` means "apply manually".
    """
    if not url or not url.startswith("http"):
        return None, "no application URL"
    if is_no_fetch(url):
        return None, f"{_host(url)} is not accessed automatically (site terms) — apply via the listing"
    if not is_aggregator(url):
        return url, "direct"

    from app.core.http import HttpError, RobotsDisallowed, get_http

    http = get_http()
    try:
        page = http.get(url, retries=1)
    except RobotsDisallowed:
        return None, f"{_host(url)} does not allow automated access to this page (robots.txt)"
    except HttpError as exc:
        return None, f"could not open the listing on {_host(url)} ({exc.status or 'network error'})"
    landed = str(getattr(page, "url", "") or url)
    if not is_listing_only(landed):  # the listing itself redirected to the employer
        return strip_tracking(landed), f"listing on {_host(url)} redirects to {_host(landed)}"
    for link in _candidate_links(landed, page.text or "")[:4]:
        if not is_listing_only(link):
            return strip_tracking(link), f"apply link on {_host(url)} points to {_host(link)}"
        try:
            resp = http.get(link, retries=1)
        except (RobotsDisallowed, HttpError) as exc:
            log.info("apply link %s not followed: %s", link, exc)
            continue
        final = str(getattr(resp, "url", "") or "")
        if final and not is_listing_only(final):
            return strip_tracking(final), f"apply link on {_host(url)} redirects to {_host(final)}"
    return None, f"no employer application link found on {_host(url)} — apply via the listing"


def _title_key(title: str | None) -> str:
    return re.sub(r"[^a-z0-9+#]+", " ", (title or "").lower()).strip()


def find_on_employer_board(company_name: str, title: str, website: str | None = None, *,
                           db: object = None) -> tuple[str | None, str]:
    """(direct ATS job URL or None, explanation): the same job on the employer's own ATS board.

    For listings whose apply link can't be followed (the aggregator blocks automated access, or the posting came
    from a site Atlas Apply never fetches). The board is found and verified by ``probe_ats_details`` and read through
    its official board API. Only an exact title match on exactly one posting counts: "Software Engineer" is not
    "Senior Software Engineer – Go", and two postings with the same title (several cities) are left to you.
    """
    from app.intel.ats_detect import probe_ats_details
    from app.sources.registry import get_connector

    try:
        match = probe_ats_details(company_name, website, db=db)
    except Exception as exc:  # noqa: BLE001 - best effort
        return None, f"could not look for {company_name}'s ATS board ({type(exc).__name__})"
    if match is None:
        return None, f"no public ATS board found for {company_name}"
    if match.ats_type == "workday":
        return None, f"{company_name} uses Workday (no public board API)"
    try:
        jobs = get_connector(match.ats_type).fetch_board(match.slug, match.config)
    except Exception as exc:  # noqa: BLE001
        return None, f"could not read {company_name}'s {match.ats_type} board ({type(exc).__name__})"
    want = _title_key(title)
    urls: list[str] = []
    for job in jobs:
        url = job.apply_url or job.source_url
        if url and _title_key(job.title) == want and url not in urls:
            urls.append(url)
    if len(urls) == 1:
        return strip_tracking(urls[0]), f"the same job is on {company_name}'s {match.ats_type} board"
    if urls:
        return None, f"{len(urls)} postings titled {title!r} on {company_name}'s {match.ats_type} board — ambiguous"
    return None, f"{company_name}'s {match.ats_type} board doesn't list {title!r}"
