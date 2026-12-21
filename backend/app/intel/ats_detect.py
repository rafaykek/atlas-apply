"""Applicant-tracking-system detection.

* ``detect_ats(url_or_html)`` -> ``(ats_type, slug)`` from a board/job URL or a careers page's HTML.
* ``detect_ats_details`` -> ``AtsMatch`` incl. Workday ``config`` (host/tenant/site).
* ``parse_ats_job_url(url)`` -> ``AtsJobRef`` for a link to one posting (used by dedupe + liveness).
* ``probe_ats(company_name, website)`` -> tries the company's careers page, then likely slugs against the
  public board APIs. Results (positive and negative) are cached in-process and, when a DB session is
  given, in the ``_ats_probe_cache`` settings row (negative results expire after 30 days).
"""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urljoin

from rapidfuzz import fuzz

log = logging.getLogger("atlas.ats_detect")

_SLUG = r"[A-Za-z0-9][A-Za-z0-9_.\-]*"
_IGNORED_SLUGS = {
    "embed", "api", "v0", "v1", "v2", "v3", "jobs", "j", "www", "careers", "static", "assets", "app", "js",
    "css", "widget", "widgets", "job_board", "boards", "search", "login", "signup", "apply", "home", "en",
    "en-us", "share", "images", "favicon.ico", "robots.txt",
}

# (ats_type, regex with group "slug") for *board-level* URLs
_BOARD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/(?P<slug>" + _SLUG + ")", re.I)),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board(?:/js)?\?(?:[^\"'\s]*&)?for=(?P<slug>" + _SLUG + ")",
                              re.I)),
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?P<slug>" + _SLUG + ")", re.I)),
    ("lever", re.compile(r"api\.(?:eu\.)?lever\.co/v0/postings/(?P<slug>" + _SLUG + ")", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/(?P<slug>" + _SLUG + ")", re.I)),
    ("ashby", re.compile(r"api\.ashbyhq\.com/posting-api/job-board/(?P<slug>[^/?#\"'\s]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/(?P<slug>[^/?#\"'\s]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/api/v\d/(?:widget/)?accounts/(?P<slug>" + _SLUG + ")", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?P<slug>" + _SLUG + ")", re.I)),
    ("workable", re.compile(r"//(?P<slug>[a-z0-9][a-z0-9-]*)\.workable\.com", re.I)),
    ("smartrecruiters", re.compile(r"api\.smartrecruiters\.com/v1/companies/(?P<slug>" + _SLUG + ")", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/(?P<slug>" + _SLUG + ")", re.I)),
    ("recruitee", re.compile(r"//(?P<slug>[a-z0-9][a-z0-9-]*)\.recruitee\.com", re.I)),
    ("personio", re.compile(r"//(?P<slug>[a-z0-9][a-z0-9-]*)\.jobs\.personio\.(?:de|com)", re.I)),
]
_WORKDAY_RE = re.compile(
    r"(?P<host>(?P<tenant>[a-z0-9-]+)\.(?P<dc>wd\d+)\.myworkdayjobs\.com)/(?:wday/cxs/[a-z0-9-]+/)?"
    r"(?:[a-z]{2}-[A-Z]{2}/)?(?P<site>[A-Za-z0-9_-]+)",
    re.I,
)
# Job-level URLs: (ats_type, regex with groups slug + job_id)
_JOB_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?P<slug>" + _SLUG
                              + r")/jobs/(?P<job_id>\d+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/(?P<slug>" + _SLUG + r")/jobs/(?P<job_id>\d+)",
                              re.I)),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_app\?(?:[^\"'\s]*&)?for=(?P<slug>" + _SLUG
                              + r")&(?:[^\"'\s]*&)?token=(?P<job_id>\d+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/(?P<slug>" + _SLUG + r")/(?P<job_id>[0-9a-f-]{36})", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/(?P<slug>[^/?#\"'\s]+)/(?P<job_id>[0-9a-f-]{36})", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?P<slug>" + _SLUG + r")/j/(?P<job_id>[A-Z0-9]{6,12})", re.I)),
    ("smartrecruiters", re.compile(r"jobs\.smartrecruiters\.com/(?P<slug>" + _SLUG + r")/(?P<job_id>\d{6,})", re.I)),
    ("recruitee", re.compile(r"//(?P<slug>[a-z0-9-]+)\.recruitee\.com/o/(?P<job_id>[a-z0-9-]+)", re.I)),
    ("personio", re.compile(r"//(?P<slug>[a-z0-9-]+)\.jobs\.personio\.(?:de|com)/job/(?P<job_id>\d+)", re.I)),
]
_GH_JID_RE = re.compile(r"[?&]gh_jid=(?P<job_id>\d+)", re.I)


@dataclass(frozen=True)
class AtsMatch:
    ats_type: str
    slug: str
    config: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True)
class AtsJobRef:
    ats_type: str
    slug: str | None
    job_id: str

    @property
    def key(self) -> str:
        """Same shape as ``Job.source_job_id`` for ATS sources (``<slug>:<id>``)."""
        return f"{(self.slug or '').lower()}:{self.job_id}"


def _clean_slug(ats: str, slug: str) -> str | None:
    slug = unquote(slug).strip().strip("/.")
    if not slug or slug.lower() in _IGNORED_SLUGS:
        return None
    if ats in ("recruitee", "personio", "workable") and slug.lower() in ("www", "apply", "jobs", "app"):
        return None
    return slug


def _matches_in(text: str) -> list[AtsMatch]:
    out: list[AtsMatch] = []
    for m in _WORKDAY_RE.finditer(text):
        site = m.group("site")
        if site.lower() in ("wday", "job", "jobs") or re.fullmatch(r"[a-z]{2}-[A-Z]{2}", site):
            continue
        tenant = m.group("tenant").lower()
        out.append(AtsMatch("workday", tenant, {"host": m.group("host").lower(), "tenant": tenant, "site": site}))
    for ats, pattern in _BOARD_PATTERNS:
        for m in pattern.finditer(text):
            slug = _clean_slug(ats, m.group("slug"))
            if slug:
                out.append(AtsMatch(ats, slug))
    return out


def detect_ats_details(url_or_html: str | None) -> AtsMatch | None:
    """Most likely ATS board referenced by a URL or an HTML document (most frequent match wins)."""
    if not url_or_html:
        return None
    text = url_or_html.replace("\\/", "/")
    matches = _matches_in(text)
    if not matches:
        return None
    counts = Counter((m.ats_type, m.slug.lower()) for m in matches)
    (ats, slug_lower), _ = counts.most_common(1)[0]
    for m in matches:
        if m.ats_type == ats and m.slug.lower() == slug_lower:
            return m
    return None  # pragma: no cover


def detect_ats(url_or_html: str | None) -> tuple[str, str] | None:
    match = detect_ats_details(url_or_html)
    return (match.ats_type, match.slug) if match else None


def parse_ats_job_url(url: str | None) -> AtsJobRef | None:
    """Identify a single posting on a known ATS from its URL (job page or apply page)."""
    if not url:
        return None
    for ats, pattern in _JOB_PATTERNS:
        m = pattern.search(url)
        if m:
            slug = _clean_slug(ats, m.group("slug"))
            return AtsJobRef(ats, slug, m.group("job_id"))
    m = _GH_JID_RE.search(url)
    if m:  # Greenhouse embedded on a company site: https://acme.com/careers?gh_jid=123
        return AtsJobRef("greenhouse", None, m.group("job_id"))
    wd = _WORKDAY_RE.search(url)
    if wd and "/job/" in url:
        job_id = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        return AtsJobRef("workday", wd.group("tenant").lower(), job_id)
    return None


# ---------------------------------------------------------------------------
# Identity verification + probing
# ---------------------------------------------------------------------------


def _norm(name: str | None) -> str:
    from app.intel.dedupe import normalize_company

    return normalize_company(name or "")


# Words a company may add to or drop from its name without becoming a different company.
_GENERIC_NAME_WORDS = {
    "ai", "labs", "lab", "hq", "inc", "io", "app", "apps", "tech", "technologies", "technology", "software",
    "systems", "solutions", "group", "global", "the", "company", "co", "careers", "jobs", "team", "studio", "dev",
    "data", "health", "bank", "pay", "cloud", "platform", "international", "intl",
}


def name_matches(company_name: str, other: str | None, threshold: int = 90) -> bool:
    """Same company? Exact after normalisation, extra tokens only generic ("Acme" = "Acme AI Labs"), or a
    near-identical spelling. "Lindy" vs "Lindy-Elektronik GmbH" is *not* a match."""
    a = _norm(company_name)
    if not a or not other:
        return False
    # Board names carry taglines and prefixes: "Careers at Tide", "Cognite - AI for Industry", "Wolt - English".
    head = re.split(r"\s+[-–—|:]\s+", other.strip())[0]
    variants = {other, head, _BOARD_PREFIX.sub("", head)}
    return any(_same_name(a, _norm(v), threshold) for v in variants if v)


_BOARD_PREFIX = re.compile(r"^\s*(?:careers|jobs|work|join(?: us)?)\s+(?:at|with)\s+", re.I)


def _same_name(a: str, b: str, threshold: int) -> bool:
    if not b:
        return False
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return True
    ta, tb = set(re.split(r"[^a-z0-9]+", a)) - {""}, set(re.split(r"[^a-z0-9]+", b)) - {""}
    core_a, core_b = ta - _GENERIC_NAME_WORDS, tb - _GENERIC_NAME_WORDS
    if core_a and core_a == core_b:
        return True
    return min(len(a), len(b)) >= 4 and fuzz.ratio(a, b) >= threshold


def verify_board_identity(meta: Any, company_name: str, website: str | None = None) -> tuple[bool, str]:
    """Does a probed board (``BoardMeta``) belong to ``company_name``? Returns (ok, evidence)."""
    from app.sources.text import domain_of

    if not meta.exists:
        return False, "board does not exist"
    if meta.name:
        if name_matches(company_name, meta.name):
            return True, f"board name '{meta.name}'"
        return False, f"board name '{meta.name}' does not match"
    norm = _norm(company_name)
    text = (meta.sample_text or "").lower()
    domain = domain_of(website) if website else None
    if domain and domain.lower() in text:
        return True, f"descriptions mention {domain}"
    # A bare name mention is only evidence for distinctive names; "Ghost", "Close" or "Neon" appear in any text.
    distinctive = " " in norm or len(norm) >= 6
    if distinctive and re.search(r"\b" + re.escape(norm) + r"\b", _norm(text)):
        return True, f"descriptions mention '{company_name}'"
    if meta.job_count == 0:
        return False, "empty board (cannot verify)"
    return False, "descriptions never mention the company"


def candidate_slugs(company_name: str, website: str | None = None) -> list[str]:
    from app.sources.text import domain_of

    norm = _norm(company_name)
    words = [w for w in re.split(r"[^a-z0-9]+", norm) if w]
    slugs: list[str] = []
    if words:
        slugs.append("".join(words))
        if len(words) > 1:
            slugs.append("-".join(words))
    domain = domain_of(website) if website else None
    if domain:
        labels = domain.split(".")
        stem = labels[-2] if len(labels) >= 2 else labels[0]
        if stem in ("co", "com") and len(labels) >= 3:
            stem = labels[-3]
        slugs.append(stem)
    if len(words) > 1 and len(words[0]) >= 4:
        slugs.append(words[0])
    out: list[str] = []
    for s in slugs:
        if s and s not in out and len(s) >= 2:
            out.append(s)
    return out[:4]


PROBE_ORDER = ("ashby", "greenhouse", "lever", "workable", "recruitee", "smartrecruiters", "personio")
_CACHE_KEY = "_ats_probe_cache"
_NEGATIVE_TTL = timedelta(days=30)
_mem_cache: dict[str, dict[str, Any]] = {}
_mem_lock = threading.Lock()


def _cache_get(key: str, db: Any) -> dict[str, Any] | None:
    with _mem_lock:
        hit = _mem_cache.get(key)
    if hit is None and db is not None:
        from app.models import Setting

        row = db.get(Setting, _CACHE_KEY)
        hit = (row.value or {}).get(key) if row else None
    if not hit:
        return None
    if hit.get("ats_type") is None:
        try:
            if datetime.fromisoformat(hit["checked_at"]) < datetime.now(UTC) - _NEGATIVE_TTL:
                return None
        except (KeyError, ValueError):
            return None
    return hit


def _cache_put(key: str, value: dict[str, Any], db: Any) -> None:
    with _mem_lock:
        _mem_cache[key] = value
    if db is not None:
        from app.models import Setting

        row = db.get(Setting, _CACHE_KEY)
        if row is None:
            db.add(Setting(key=_CACHE_KEY, value={key: value}))
        else:
            data = dict(row.value or {})
            data[key] = value
            if len(data) > 5000:  # bound the row: drop oldest negatives
                for k in [k for k, v in data.items() if v.get("ats_type") is None][: len(data) - 5000]:
                    data.pop(k, None)
            row.value = data
        db.flush()


def find_careers_page(website: str, html: str) -> str | None:
    """Pick the most careers-like link on a homepage."""
    from bs4 import BeautifulSoup

    best: tuple[int, str] | None = None
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        href = str(a["href"]).strip()
        label = (a.get_text(" ") or "").strip().lower()
        target = href.lower()
        score = 0
        if re.search(r"/(careers?|jobs|join(-us)?|work-with-us|open-positions|hiring)\b", target):
            score += 3
        if re.search(r"\b(careers?|jobs|join us|we'?re hiring|open (roles|positions))\b", label):
            score += 2
        if score and (best is None or score > best[0]):
            best = (score, urljoin(website, href))
    return best[1] if best else None


def detect_from_website(website: str) -> AtsMatch | None:
    """Fetch the homepage (and its careers link) politely and look for embedded ATS links."""
    from app.core.http import HttpError, get_http

    http = get_http()
    if not website.startswith("http"):
        website = "https://" + website
    try:
        home = http.get(website, respect_robots=True, retries=1)
    except HttpError:
        return None
    match = detect_ats_details(home.text) or detect_ats_details(str(home.url))
    if match:
        return match
    careers = find_careers_page(str(home.url), home.text)
    if not careers:
        return None
    try:
        page = http.get(careers, respect_robots=True, retries=1)
    except HttpError:
        return None
    return detect_ats_details(str(page.url)) or detect_ats_details(page.text)


def probe_ats(
    company_name: str,
    website: str | None = None,
    *,
    db: Any = None,
    providers: tuple[str, ...] = PROBE_ORDER,
    use_cache: bool = True,
    check_website: bool = True,
) -> tuple[str, str] | None:
    """Find a company's ATS board: careers-page detection first, then likely slugs on each provider.
    Every hit is verified against the board's employer name / descriptions before it is returned."""
    match = probe_ats_details(company_name, website, db=db, providers=providers, use_cache=use_cache,
                              check_website=check_website)
    return (match.ats_type, match.slug) if match else None


def probe_ats_details(
    company_name: str,
    website: str | None = None,
    *,
    db: Any = None,
    providers: tuple[str, ...] = PROBE_ORDER,
    use_cache: bool = True,
    check_website: bool = True,
) -> AtsMatch | None:
    from app.sources.base import SourceError
    from app.sources.registry import get_connector

    key = _norm(company_name) or (website or "").lower()
    if use_cache:
        hit = _cache_get(key, db)
        if hit is not None:
            return AtsMatch(hit["ats_type"], hit["slug"], hit.get("config") or {}) if hit.get("ats_type") else None

    def _verified(m: AtsMatch) -> AtsMatch | None:
        try:
            conn = get_connector(m.ats_type)
            meta = conn.board_meta(m.slug, m.config)  # type: ignore[attr-defined]
        except (SourceError, KeyError, NotImplementedError):
            return None
        ok, why = verify_board_identity(meta, company_name, website)
        log.debug("probe %s %s/%s: %s (%s)", company_name, m.ats_type, m.slug, ok, why)
        return AtsMatch(m.ats_type, m.slug, meta.config or m.config) if ok else None

    result: AtsMatch | None = None
    if website and check_website:
        try:
            detected = detect_from_website(website)
        except Exception:  # noqa: BLE001 - detection is best effort
            detected = None
        if detected:
            result = _verified(detected) if detected.ats_type != "workday" else detected
    if result is None:
        for slug in candidate_slugs(company_name, website):
            for ats in providers:
                result = _verified(AtsMatch(ats, slug))
                if result:
                    break
            if result:
                break
    now = datetime.now(UTC).isoformat()
    if use_cache:
        _cache_put(key, {"ats_type": result.ats_type if result else None, "slug": result.slug if result else None,
                         "config": result.config if result else {}, "checked_at": now}, db)
    return result
