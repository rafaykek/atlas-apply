"""Cross-source job deduplication.

Matching cascade (``find_duplicate``):
1. exact ``(source, source_job_id)``
2. same posting URL (apply/source URL canonicalised, tracking parameters removed; ATS job references
   such as ``boards.greenhouse.io/acme/jobs/123`` resolve to the ATS-direct job row)
3. same fingerprint (normalised company + normalised title + primary country / "remote")
4. same company and ``rapidfuzz.token_set_ratio(title) >= 92`` among active jobs, guarded so that
   different seniority levels, conflicting specialisations or incompatible countries never merge.

Canonical preference: ATS-direct > careers page > Hacker News > aggregators/feeds > alert emails; a job that
already has an application always stays canonical. The non-canonical job gets ``stage=duplicate`` +
``duplicate_of_id`` and the canonical job's ``also_seen_on`` lists it, so two active jobs for the same
position can never both reach the application stage.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from rapidfuzz import fuzz
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.intel.ats_detect import parse_ats_job_url
from app.models import Company, Job, JobStage
from app.sources.text import strip_tracking

if TYPE_CHECKING:
    from app.sources.base import RawJob

FUZZY_THRESHOLD = 92
ATS_SOURCES = {"greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "personio", "workday"}
EMAIL_SOURCES = {"linkedin", "indeed", "glassdoor", "wellfound", "otta", "email_alerts"}


def source_rank(source: str | None) -> int:
    """Lower is more canonical."""
    if source in ATS_SOURCES:
        return 0
    if source == "careers_page":
        return 1
    if source == "hackernews":
        return 2
    if source in EMAIL_SOURCES:
        return 4
    return 3


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

_LEGAL_SUFFIXES = [
    "gmbh & co. kg", "gmbh & co kg", "se & co. kg", "se & co kg", "& co. kg", "& co kg", "co. kg", "pvt. ltd.",
    "pvt ltd", "private limited", "pte. ltd.", "pte ltd", "pty ltd", "pty. ltd.", "s.a.r.l.", "s.r.l.", "s.p.a.",
    "s.a.s.", "s.a.", "b.v.", "n.v.", "inc.", "inc", "incorporated", "ltd.", "ltd", "limited", "llc", "l.l.c.",
    "llp", "plc", "gmbh", "ag", "ug", "kg", "bv", "nv", "ab", "sas", "sarl", "srl", "spa", "sa", "oy", "oyj",
    "aps", "a/s", "as", "asa", "pvt", "corp.", "corp", "corporation", "co.", "company", "se", "kft", "sp. z o.o.",
    "sp z oo", "pte", "pty", "fzco", "fz-llc", "fze", "dmcc", "oü", "ou", "s.l.", "sl", "k.k.", "bvba", "sprl",
]
_SUFFIX_RE = re.compile(
    r"(?:[\s,]+(?:" + "|".join(re.escape(s) for s in sorted(_LEGAL_SUFFIXES, key=len, reverse=True)) + r"))+\s*$",
    re.IGNORECASE,
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", html.unescape(text))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


def normalize_company(name: str | None) -> str:
    """'Hugging Face, Inc.' -> 'hugging face'; 'Personio SE & Co. KG' -> 'personio'; 'Acme (YC W21)' -> 'acme'."""
    if not name:
        return ""
    text = _fold(name)
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)  # (YC W21), [Series B]
    text = text.replace("&", " and ") if not re.search(r"&\s*co\.?\s*kg", text) else text
    prev = None
    while prev != text:
        prev = text
        text = _SUFFIX_RE.sub("", text.strip())
    text = re.sub(r"^the\s+", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_GENDER_RE = re.compile(
    r"\(\s*(?:[mwfdhx*]\s*[/|,]\s*){1,3}[mwfdhx*]\s*\)|\b(?:[mwfd]\s*/\s*){2}[mwfdx]\b|\(\s*all genders?\s*\)"
    r"|\(\s*gn\s*\)|\(\s*w/m/d\s*\)|\bm/w/d\b|\bf/m/d\b|\bm/f/d\b|\bm/f/x\b|\bh/f\b|\bf/h\b",
    re.IGNORECASE,
)
_REQ_ID_RE = re.compile(
    r"\((?:req(?:uisition)?\.?\s*(?:id)?\s*[:#]?\s*)?[A-Z]{0,4}[-_]?\d{3,}[A-Z0-9-]*\)|\[[A-Z]{0,4}[-_]?\d{3,}\]"
    r"|\b(?:req|job)\s*(?:id)?\s*[:#]\s*[A-Z0-9-]+|\b(?:jr|req|r)[-_]?\d{4,}\b|#\d{3,}",
    re.IGNORECASE,
)
_LOCATION_WORDS = (
    r"remote|hybrid|on-?site|onsite|in-office|wfh|anywhere|worldwide|global|emea|apac|latam|americas|eu|europe|"
    r"us|usa|uk|united states|united kingdom|canada|germany|netherlands|india|pakistan|asia|cet|utc|gmt|est|pst|"
    r"timezone|time zone|berlin|munich|london|amsterdam|paris|dublin|stockholm|toronto|vancouver|new york|nyc|"
    r"san francisco|sf|bay area|seattle|austin|boston|singapore|dubai|zurich|zürich|lisbon|barcelona|madrid|"
    r"warsaw|copenhagen|helsinki|oslo|tallinn|prague|vienna|remote-first|remote first|full[- ]time|part[- ]time|"
    r"contract|freelance|f/t|ft"
)
_LOC_PAREN_RE = re.compile(r"[(\[]([^)\]]*)[)\]]")
_LOC_TOKEN_RE = re.compile(r"\b(?:" + _LOCATION_WORDS + r")\b", re.IGNORECASE)
_SEPARATORS_RE = re.compile(r"\s+(?:-|–|—|\||/|@|·|•|:)\s+|,\s+")
_ABBREVIATIONS = [
    (r"\bsr\.?(?=\s|$)", "senior"), (r"\bsnr\.?(?=\s|$)", "senior"), (r"\bjr\.?(?=\s|$)", "junior"),
    (r"\bswe\b", "software engineer"), (r"\bsde\b", "software engineer"), (r"\bml\b", "machine learning"),
    (r"\bfull[\s-]?stack\b", "fullstack"), (r"\bback[\s-]?end\b", "backend"), (r"\bfront[\s-]?end\b", "frontend"),
    (r"\bengr?\.?(?=\s|$)", "engineer"), (r"\bdev\b", "developer"), (r"\bmgr\.?(?=\s|$)", "manager"),
    (r"\biii\b", "3"), (r"\bii\b", "2"), (r"\biv\b", "4"), (r"\bai/ml\b", "ai machine learning"),
    (r"\bgen[\s-]?ai\b", "generative ai"), (r"\bllms\b", "llm"),
]


def _is_location_segment(segment: str) -> bool:
    words = re.findall(r"[a-zA-Zäöüé'-]+", segment)
    if not words:
        return True
    hits = len(_LOC_TOKEN_RE.findall(segment))
    return hits > 0 and hits >= len(words) / 2


def normalize_title(title: str | None) -> str:
    """Comparable title: casefolded, abbreviations expanded, gender markers / requisition ids / trailing
    location or remote qualifiers removed. Seniority words (senior, staff, lead ...) are kept."""
    if not title:
        return ""
    text = html.unescape(title)
    text = _GENDER_RE.sub(" ", text)
    text = _REQ_ID_RE.sub(" ", text)
    # parenthesised qualifiers that are purely location/workplace: "(Remote, EU)", "[Berlin]"
    text = _LOC_PAREN_RE.sub(lambda m: " " if _is_location_segment(m.group(1)) else f" {m.group(1)} ", text)
    # trailing " - Remote", " | London", ", Berlin"
    parts = _SEPARATORS_RE.split(text)
    while len(parts) > 1 and _is_location_segment(parts[-1]):
        parts.pop()
    while len(parts) > 1 and _is_location_segment(parts[0]):  # "Remote - Senior Backend Engineer"
        parts.pop(0)
    text = " ".join(parts)
    text = re.sub(r"^\s*(?:remote|hybrid)\s+(?=\w)", "", text, flags=re.IGNORECASE)
    text = _fold(text).replace("&", " and ")
    for pattern, repl in _ABBREVIATIONS:
        text = re.sub(pattern, repl, text)
    text = re.sub(r"[^a-z0-9+#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# ISO codes for the countries / hubs that matter most to the dedupe location key. Full geo parsing is
# done by app.intel.geo during qualification; this only needs to be stable and cheap.
_COUNTRY_HINTS: dict[str, str] = {
    "united states": "us", "usa": "us", "u.s.": "us", "us": "us", "america": "us", "san francisco": "us",
    "new york": "us", "nyc": "us", "seattle": "us", "austin": "us", "boston": "us", "chicago": "us",
    "los angeles": "us", "palo alto": "us", "mountain view": "us", "bay area": "us", "denver": "us",
    "california": "us", ", ca": "us", ", ny": "us", ", wa": "us", ", tx": "us", ", ma": "us",
    "united kingdom": "gb", "uk": "gb", "england": "gb", "london": "gb", "manchester": "gb", "cambridge, uk": "gb",
    "edinburgh": "gb", "germany": "de", "deutschland": "de", "berlin": "de", "munich": "de", "münchen": "de",
    "hamburg": "de", "frankfurt": "de", "cologne": "de", "köln": "de", "stuttgart": "de", "netherlands": "nl",
    "amsterdam": "nl", "rotterdam": "nl", "utrecht": "nl", "the hague": "nl", "eindhoven": "nl", "france": "fr",
    "paris": "fr", "ireland": "ie", "dublin": "ie", "sweden": "se", "stockholm": "se", "denmark": "dk",
    "copenhagen": "dk", "finland": "fi", "helsinki": "fi", "norway": "no", "oslo": "no", "switzerland": "ch",
    "zurich": "ch", "zürich": "ch", "geneva": "ch", "spain": "es", "madrid": "es", "barcelona": "es",
    "portugal": "pt", "lisbon": "pt", "poland": "pl", "warsaw": "pl", "krakow": "pl", "austria": "at",
    "vienna": "at", "czech": "cz", "prague": "cz", "estonia": "ee", "tallinn": "ee", "canada": "ca",
    "toronto": "ca", "vancouver": "ca", "montreal": "ca", "ottawa": "ca", "waterloo": "ca", "singapore": "sg",
    "united arab emirates": "ae", "uae": "ae", "dubai": "ae", "abu dhabi": "ae", "india": "in", "bangalore": "in",
    "bengaluru": "in", "pakistan": "pk", "lahore": "pk", "karachi": "pk", "islamabad": "pk", "australia": "au",
    "sydney": "au", "melbourne": "au", "japan": "jp", "tokyo": "jp", "israel": "il", "tel aviv": "il",
    "italy": "it", "milan": "it", "belgium": "be", "brussels": "be", "brazil": "br", "mexico": "mx",
}
_HINT_RE = re.compile(
    r"(?<![a-z])(" + "|".join(re.escape(k) for k in sorted(_COUNTRY_HINTS, key=len, reverse=True)) + r")(?![a-z])"
)
_REMOTE_RE = re.compile(r"\b(remote|anywhere|worldwide|distributed|work from home|wfh)\b", re.IGNORECASE)


def location_key(location_raw: str | None, remote: bool | None = None, countries: list[str] | None = None) -> str:
    """'remote' | ISO-2 (lowercase) of the first recognisable country | '' (unknown)."""
    if remote:
        return "remote"
    text = (location_raw or "").lower()
    if text and _REMOTE_RE.search(text) and not re.search(r"\bhybrid\b", text):
        return "remote"
    if countries:
        return str(countries[0]).lower()
    m = _HINT_RE.search(text)
    return _COUNTRY_HINTS[m.group(1)] if m else ""


def fingerprint(company: str | None, title: str | None, primary_country_or_remote: str | None) -> str:
    key = f"{normalize_company(company)}|{normalize_title(title)}|{(primary_country_or_remote or '').lower()}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def job_fingerprint(job: Job | RawJob) -> str:
    countries = getattr(job, "countries", None) or None
    remote = getattr(job, "remote", None)
    if remote is None and getattr(job, "remote_type", None) == "remote":
        remote = True
    return fingerprint(job.company_name, job.title, location_key(job.location_raw, remote, countries))


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------


def canonical_url(url: str | None) -> str | None:
    """Comparable posting URL: tracking removed, host lowercased without www, apply-suffix and trailing slash
    removed, ATS postings collapsed to a stable form (``ats:greenhouse:acme:123``)."""
    if not url:
        return None
    ref = parse_ats_job_url(url)
    if ref is not None and ref.slug:
        return f"ats:{ref.ats_type}:{ref.key}"
    if ref is not None:
        return f"ats:{ref.ats_type}:*:{ref.job_id}"
    cleaned = strip_tracking(url)
    if not cleaned or not cleaned.lower().startswith("http"):
        return cleaned
    parts = urlsplit(cleaned)
    host = parts.netloc.lower().removeprefix("www.")
    path = re.sub(r"/(apply|application|applications/new)/?$", "", parts.path.rstrip("/")) or "/"
    return urlunsplit(("https", host, path, parts.query, ""))


def _url_variants(url: str | None) -> set[str]:
    if not url:
        return set()
    out = {url.strip()}
    cleaned = strip_tracking(url)
    if cleaned:
        out |= {cleaned, cleaned.rstrip("/"), cleaned.rstrip("/") + "/"}
        for prefix in ("https://www.", "http://www.", "https://", "http://"):
            if cleaned.startswith(prefix):
                rest = cleaned[len(prefix):]
                out |= {f"https://{rest}", f"https://www.{rest}", f"https://{rest}".rstrip("/")}
    return {u for u in out if u}


# ---------------------------------------------------------------------------
# Fuzzy title comparison
# ---------------------------------------------------------------------------

_SENIORITY = {"intern", "junior", "associate", "mid", "senior", "staff", "principal", "lead", "head", "director",
              "manager", "chief", "vp", "founding", "distinguished", "2", "3", "4", "5", "i", "1"}
_NOISE = {"engineer", "engineering", "developer", "software", "and", "the", "of", "for", "with", "in", "team",
          "a", "an", "to", "role", "position", "m", "w", "d", "f"}


def titles_match(a: str, b: str) -> bool:
    """token_set_ratio >= 92 with guards: same seniority markers and no conflicting specialisations."""
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if fuzz.token_set_ratio(na, nb) < FUZZY_THRESHOLD:
        return False
    ta, tb = set(na.split()), set(nb.split())
    if (ta & _SENIORITY) != (tb & _SENIORITY):
        return False
    only_a, only_b = (ta - tb) - _NOISE, (tb - ta) - _NOISE
    if only_a and only_b:  # "backend" vs "frontend": two different positions
        return fuzz.ratio(na, nb) >= 95
    # one title is a strict refinement of the other: accept a single extra qualifier only
    return len(only_a | only_b) <= 1


def locations_compatible(a: str, b: str) -> bool:
    return not a or not b or a == b or a == "remote" or b == "remote"


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default)


def _company_id_for(db: Session, item: Any) -> int | None:
    cid = _attr(item, "company_id")
    if cid:
        return cid
    norm = normalize_company(item.company_name)
    if not norm:
        return None
    return db.scalar(select(Company.id).where(Company.normalized_name == norm).limit(1))


def find_duplicate(db: Session, item: Job | RawJob, *, exclude_id: int | None = None) -> Job | None:
    """Return an existing job representing the same position as ``item`` (a RawJob or a Job), or None.

    When ``item`` is a persisted Job its own row is excluded. Only canonical rows (not themselves marked
    duplicate) are returned; for exact (source, id) hits the stored row is returned as-is."""
    own_id = exclude_id if exclude_id is not None else _attr(item, "id")
    source, source_job_id = _attr(item, "source"), _attr(item, "source_job_id")

    def _canonical(job: Job | None) -> Job | None:
        seen: set[int] = set()
        while job is not None and job.duplicate_of_id and job.id not in seen:
            seen.add(job.id)
            parent = db.get(Job, job.duplicate_of_id)
            if parent is None:
                break
            job = parent
        if job is not None and own_id is not None and job.id == own_id:
            return None
        return job

    # 1. exact source id
    if source and source_job_id:
        q = select(Job).where(Job.source == source, Job.source_job_id == source_job_id)
        if own_id is not None:
            q = q.where(Job.id != own_id)
        hit = db.scalar(q.limit(1))
        if hit is not None:
            return hit

    def _active(q):  # noqa: ANN001, ANN202
        q = q.where(Job.is_active.is_(True))
        if own_id is not None:
            q = q.where(Job.id != own_id)
        return q

    # 2. same posting URL (ATS reference first, then literal URL variants)
    urls = [u for u in (_attr(item, "apply_url"), _attr(item, "source_url")) if u]
    for url in urls:
        ref = parse_ats_job_url(url)
        if ref is None:
            continue
        q = select(Job).where(Job.source == ref.ats_type)
        q = q.where(Job.source_job_id == ref.key) if ref.slug else q.where(Job.source_job_id.like(f"%:{ref.job_id}"))
        hit = _canonical(db.scalar(_active(q).limit(1)))
        if hit is not None and hit.source != source:
            return hit
    variants: set[str] = set()
    for url in urls:
        variants |= _url_variants(url)
    if variants:
        q = _active(select(Job).where(or_(Job.apply_url.in_(variants), Job.source_url.in_(variants))))
        hit = _canonical(db.scalar(q.order_by(Job.id).limit(1)))
        if hit is not None:
            return hit
        wanted = {canonical_url(u) for u in urls} - {None}
        cid = _company_id_for(db, item)
        if wanted and cid:
            for job in db.scalars(_active(select(Job).where(Job.company_id == cid)).limit(800)):
                if wanted & {canonical_url(job.apply_url), canonical_url(job.source_url)}:
                    return _canonical(job)

    # 3. fingerprint
    fp = _attr(item, "fingerprint") or job_fingerprint(item)
    hit = _canonical(db.scalar(_active(select(Job).where(Job.fingerprint == fp)).order_by(Job.id).limit(1)))
    if hit is not None:
        return hit

    # 4. fuzzy title within the same company (cross-source only: one board never lists a posting twice
    #    under different ids unless it is a deliberate separate requisition)
    cid = _company_id_for(db, item)
    if not cid:
        return None
    loc = location_key(item.location_raw, _attr(item, "remote") or (_attr(item, "remote_type") == "remote"),
                       _attr(item, "countries") or None)
    q = _active(select(Job).where(Job.company_id == cid, Job.stage != JobStage.DUPLICATE.value))
    for job in db.scalars(q.order_by(Job.id.desc()).limit(800)):
        if job.source == source:
            continue
        if not locations_compatible(loc, location_key(job.location_raw, job.remote_type == "remote",
                                                      job.countries or None)):
            continue
        if titles_match(item.title, job.title):
            return _canonical(job)
    return None


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

def _seen_entry(job: Job) -> dict[str, Any]:
    return {"source": job.source, "url": job.source_url or job.apply_url, "source_job_id": job.source_job_id,
            "job_id": job.id, "location": job.location_raw}


def choose_canonical(a: Job, b: Job) -> tuple[Job, Job]:
    """(canonical, duplicate). A job with an application, or one the user skipped/rated, stays canonical;
    otherwise the more authoritative source wins, then the older row."""
    def pinned(j: Job) -> bool:
        return j.application is not None

    if pinned(a) != pinned(b):
        return (a, b) if pinned(a) else (b, a)
    ra, rb = source_rank(a.source), source_rank(b.source)
    if ra != rb:
        return (a, b) if ra < rb else (b, a)
    return (a, b) if (a.id or 0) <= (b.id or 0) else (b, a)


def _adopt_direct_apply_url(db: Session, canonical: Job, duplicate: Job) -> None:
    """If the canonical row only has a job-board listing URL (e.g. it was found on an aggregator first and an
    application already pins it) and the duplicate is the employer's own posting, apply on the employer's page.
    A pending, not-yet-approved application is re-prepared against the real form."""
    from app.sources.apply_links import is_listing_only

    current = canonical.apply_url or canonical.source_url
    direct = duplicate.apply_url or duplicate.source_url
    if not direct or not is_listing_only(current) or is_listing_only(direct):
        return
    canonical.raw = {**(canonical.raw or {}), "listing_apply_url": current}
    canonical.apply_url = direct
    app = canonical.application
    if app is None or app.status not in ("drafting", "needs_review", "needs_human", "paused"):
        return
    from app.agents.application import detect_method
    from app.orchestrator import kinds
    from app.orchestrator.queue import enqueue

    app.apply_url = direct
    app.method = detect_method(direct, duplicate.source)
    enqueue(kinds.APPLICATION_PREPARE, {"job_id": canonical.id, "force": True}, dedupe_key=f"prepare:{canonical.id}",
            entity_type="job", entity_id=canonical.id, title="Re-preparing on the employer's application form", db=db)


def mark_duplicate(db: Session, canonical: Job, duplicate: Job) -> None:
    """Record ``duplicate`` as another listing of ``canonical`` (idempotent)."""
    if canonical.id == duplicate.id:
        return
    entries = list(canonical.also_seen_on or [])
    known = {(e.get("source"), e.get("source_job_id")) for e in entries}
    for entry in [_seen_entry(duplicate), *(duplicate.also_seen_on or [])]:
        k = (entry.get("source"), entry.get("source_job_id"))
        if k not in known and k != (canonical.source, canonical.source_job_id):
            entries.append(entry)
            known.add(k)
    canonical.also_seen_on = entries
    # carry user decisions and missing structured data over to the canonical row
    if duplicate.stage == JobStage.SKIPPED.value and canonical.application is None:
        canonical.stage = JobStage.SKIPPED.value
        canonical.stage_reason = duplicate.stage_reason or "skipped by user (on another listing)"
    if canonical.user_rating is None and duplicate.user_rating is not None:
        canonical.user_rating = duplicate.user_rating
    if canonical.salary_min is None and canonical.salary_max is None and (duplicate.salary_min or duplicate.salary_max):
        canonical.salary_min, canonical.salary_max = duplicate.salary_min, duplicate.salary_max
        canonical.salary_currency, canonical.salary_period = duplicate.salary_currency, duplicate.salary_period
    if canonical.posted_at is None or (duplicate.posted_at and duplicate.posted_at < canonical.posted_at):
        canonical.posted_at = duplicate.posted_at or canonical.posted_at
    _adopt_direct_apply_url(db, canonical, duplicate)
    # re-point anything that pointed at the duplicate
    for child in db.scalars(select(Job).where(Job.duplicate_of_id == duplicate.id)).all():
        if child.id != canonical.id:
            child.duplicate_of_id = canonical.id
    duplicate.duplicate_of_id = canonical.id
    duplicate.stage = JobStage.DUPLICATE.value
    duplicate.stage_reason = f"duplicate of job #{canonical.id} ({canonical.source})"
    duplicate.also_seen_on = []
    db.flush()


def resolve_duplicate(db: Session, new_job: Job, existing: Job) -> Job:
    """Merge two listings of one position; returns the canonical job."""
    canonical, dup = choose_canonical(existing, new_job)
    mark_duplicate(db, canonical, dup)
    return canonical


def promote_duplicates_of(db: Session, closed: Job) -> Job | None:
    """When a canonical job closes, its best still-active duplicate becomes canonical again."""
    dups = [j for j in db.scalars(select(Job).where(Job.duplicate_of_id == closed.id)).all() if j.is_active]
    if not dups:
        return None
    dups.sort(key=lambda j: (source_rank(j.source), j.id))
    heir = dups[0]
    heir.duplicate_of_id = None
    heir.stage = JobStage.DISCOVERED.value
    heir.stage_reason = f"was duplicate of closed job #{closed.id}"
    for other in dups[1:]:
        other.duplicate_of_id = heir.id
    heir.also_seen_on = [_seen_entry(o) for o in dups[1:]]
    db.flush()
    return heir


def duplicate_cluster_ids(db: Session, job_id: int) -> set[int]:
    """All job ids that represent the same position as ``job_id`` (canonical + duplicates)."""
    job = db.get(Job, job_id)
    if job is None:
        return set()
    root = job
    seen: set[int] = set()
    while root.duplicate_of_id and root.id not in seen:
        seen.add(root.id)
        parent = db.get(Job, root.duplicate_of_id)
        if parent is None:
            break
        root = parent
    ids = {root.id}
    ids |= set(db.scalars(select(Job.id).where(Job.duplicate_of_id == root.id)).all())
    return ids
