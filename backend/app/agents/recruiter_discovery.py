"""Agent 5 — Recruiter Discovery.

``contacts.discover`` {company_id, job_id?}

Finds the people best placed to discuss a role, from legitimate public sources only:
  (a) the job's own Hacker News "Who is hiring" post (emails/names in the post text);
  (b) mailto: links and visible emails on the company's careers / contact / about / team pages
      (robots.txt honoured);
  (c) people (name + title) on team/about pages — JSON-LD ``Person`` and team-card heuristics, plus
      Claude extraction from the page text when configured;
  (d) people named in the job description (recruiter / hiring manager);
  (e) Claude web research (search + fetch with linkedin.com blocked at the tool level): founders, CTO,
      engineering leaders, AI/ML leads, recruiters — each with a source URL and quote;
  (f) Hunter.io domain search when configured.
LinkedIn is never fetched: profile URLs seen in search results / on company pages are recorded only.

Contact status (rule 5 in docs/ARCHITECTURE.md):
  verified_email  — the address literally appears on a public page whose URL is stored (pages fetched in
                    this run, re-fetched and confirmed, or the HN post text itself);
  inferred_email  — Hunter returned it (its confidence is kept) or the pattern of a verified same-domain
                    address was applied; always labelled "inferred — requires verification";
  public_profile  — only a public profile URL (team page, GitHub, LinkedIn URL);
  unavailable     — none of the above.
Every email domain is MX-checked (dnspython). Contacts are upserted by (company, normalised name), capped
at ``AutomationPrefs.max_contacts_per_company`` and prioritised for the job and company size; then, within
daily/per-company caps, ``outreach.draft`` is enqueued for the top reachable contacts.
"""

from __future__ import annotations

import importlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents.company_intel import (
    NEVER_FETCH_HOSTS,
    Page,
    UrlSet,
    _ld_types,
    discover_links,
    fetch_page,
    host_of,
    html_to_text,
    is_never_fetch,
    json_ld_objects,
    norm_url,
    registrable_domain,
    resolve_homepage,
)
from app.agents.prompts import recruiters as P
from app.core.settings_store import AutomationPrefs, get_section
from app.core.untrusted import scan_for_injection, wrap
from app.llm.client import BudgetExceeded, LLMNotConfigured
from app.models import (
    Company,
    CompanyResearch,
    Contact,
    ContactRole,
    ContactStatus,
    CRMStage,
    Job,
    OutreachMessage,
    OutreachStatus,
    Task,
    TaskStatus,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, PermanentError, TaskCancelled
from app.orchestrator.registry import task

log = logging.getLogger("atlas.agents.recruiter_discovery")

AGENT = "recruiter_discovery"
MAX_ATTEMPTS = 3
MAX_PAGE_FETCHES = 6
MAX_EMAIL_CONFIRMATIONS = 3
INFERRED_NOTE = "inferred — requires verification"

ROLE_LABELS = {
    "founder": "founder", "cto": "CTO", "vp_engineering": "engineering leader", "engineering_manager":
    "engineering manager", "ai_lead": "AI/ML lead", "technical_recruiter": "technical recruiter",
    "talent_acquisition": "talent team", "hiring_manager": "hiring manager", "engineer": "engineer", "other": "contact",
}

# Distinct approach per role (guidance for the outreach agent; never sent as-is).
ROLE_STRATEGIES = {
    "founder": "Founder-level note (under ~120 words): one specific, sourced observation about their product or a "
    "recent launch, the single most relevant verified achievement, and a low-friction ask (a short call, or "
    "who owns this hire). Raise sponsorship/relocation once there is interest.",
    "cto": "Technical peer note: reference their stack or engineering direction from the dossier, map it to concrete "
    "verified work (production multi-agent systems, LangGraph/MCP, Azure), link GitHub, and ask about the "
    "team's current technical priorities.",
    "vp_engineering": "Role-focused note: name the opening, give 2-3 requirement → evidence matches from the knowledge "
    "base, emphasise ownership of production AI systems, and ask whether they or an engineering manager own "
    "the hire.",
    "engineering_manager": "Hiring-manager style: reference the specific role and team, show fit with concrete "
    "verified outcomes, and ask for a short conversation about the team's roadmap and next steps.",
    "hiring_manager": "Address the opening directly: why this team, 2-3 requirement → evidence matches, availability, "
    "and a clear question about next steps (including sponsorship/relocation where relevant).",
    "ai_lead": "Technical conversation first: reference a model/agent/evaluation topic from their public work, connect "
    "it to verified LLM/agent experience and ask a genuine question; the job ask comes second.",
    "technical_recruiter": "Concise, logistics-first: role title and link, a 3-bullet fit summary from verified facts, "
    "location stated factually (the candidate's city and country) and a direct question about visa sponsorship/relocation or "
    "remote-from-Pakistan; never assert work authorisation the knowledge base doesn't confirm.",
    "talent_acquisition": "Brief, scannable message: which role, fit in 2-3 bullets, location stated factually, and a "
    "question about the process and the company's sponsorship/relocation policy.",
    "engineer": "Don't pitch: ask for their perspective on the team and engineering culture, referencing shared "
    "technology; a referral request only after they reply.",
    "other": "Ask politely who the right person for this role is; three to four sentences.",
}

_ROLE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("cto", re.compile(r"\bcto\b|chief technology|chief technical", re.I)),
    ("founder", re.compile(r"\b(co-?)?founder\b|\bceo\b|chief executive|managing director|\bowner\b", re.I)),
    ("technical_recruiter", re.compile(r"(technical|tech|engineering)\s+recruit|recruit\w*\s*,?\s*(engineering|technical|tech)", re.I)),
    ("talent_acquisition", re.compile(r"talent|recruit|people (ops|operations|partner|team)|\bhr\b|human resources|head of people", re.I)),
    ("ai_lead", re.compile(r"\b(ai|ml|machine learning|data science|llm|research)\b.*\b(lead|head|director|manager|principal)\b|"
                           r"\b(head|director|vp|chief)\b.*\b(ai|ml|machine learning|data|research)\b|chief ai", re.I)),
    ("vp_engineering", re.compile(r"\bvp\b.*engineering|vice president.*engineering|head of (engineering|technology|product engineering)|"
                                  r"director of engineering|engineering director|\bsvp\b.*engineering", re.I)),
    ("engineering_manager", re.compile(r"engineering manager|manager,? engineering|\bem\b|team lead|tech lead|development manager", re.I)),
    ("hiring_manager", re.compile(r"hiring manager", re.I)),
    ("engineer", re.compile(r"engineer|developer|scientist|architect", re.I)),
]


def classify_role(title: str | None) -> str:
    for role, rx in _ROLE_RULES:
        if title and rx.search(title):
            return role
    return ContactRole.OTHER.value


# ---------------------------------------------------------------------------------------------------
# Names & emails
# ---------------------------------------------------------------------------------------------------

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}(?![\w-])")
_OBFUSCATED_RE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._+-]{0,63})\s*(?:\[at\]|\(at\)|\{at\}|<at>|\s+at\s+)\s*"
    r"([A-Za-z0-9-]+(?:\s*(?:\[dot\]|\(dot\)|\{dot\}|<dot>|\s+dot\s+|\.)\s*[A-Za-z0-9-]+)+)",
    re.I,
)
_PLACEHOLDER_DOMAINS = {"example.com", "example.org", "domain.com", "email.com", "yourcompany.com", "company.com",
                        "sentry.io", "wixpress.com", "acme.example"}
_PLACEHOLDER_LOCALS = {"you", "your", "yourname", "name", "firstname", "first.last", "john.doe", "jane.doe.example",
                       "user", "username", "email"}
GENERIC_HIRING_LOCALS = {"jobs", "job", "careers", "career", "hiring", "recruiting", "recruitment", "recruit", "talent",
                         "people", "hr", "join", "joinus", "apply", "work", "founders", "founder", "team",
                         "engineering", "eng", "tech"}
NON_HIRING_LOCALS = {"support", "help", "sales", "info", "hello", "hi", "contact", "press", "media", "privacy",
                     "security", "legal", "billing", "abuse", "noreply", "no-reply", "donotreply", "marketing",
                     "partners", "partnerships", "investors", "ir", "admin", "webmaster", "dpo", "gdpr", "feedback",
                     "office", "accounts", "finance", "compliance", "events", "community", "newsletter"}
_NAME_STOP = {
    "the", "our", "senior", "junior", "lead", "staff", "principal", "engineer", "engineering", "apply", "email", "contact",
    "team", "remote", "hiring", "inc", "ltd", "llc", "gmbh", "visa", "full", "time", "machine", "learning", "software",
    "head", "chief", "officer", "founder", "manager", "director", "about", "careers", "jobs", "join", "us", "we", "you",
    "please", "send", "reach", "out", "with", "and", "for", "ai", "ml", "product", "platform", "data", "cloud", "open",
    "source", "privacy", "policy", "terms", "read", "more", "learn", "news", "blog", "home", "company", "people",
    "recruiter", "talent", "acquisition", "operations", "partner", "berlin", "london", "europe", "san",
    "francisco", "new", "york", "who", "is", "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december", "monday", "friday", "hacker", "salary", "equity",
}
_NAME_RE = re.compile(r"\b([A-Z][a-zà-öø-ÿ'’\-]{1,20}(?:\s+(?:[A-Z]\.|[A-Z][a-zà-öø-ÿ'’\-]{1,24})){1,3})\b")
LINKEDIN_PROFILE_RE = re.compile(r"^https?://([a-z]{2,3}\.)?(www\.)?linkedin\.com/in/[A-Za-z0-9\-_%.]+/?$", re.I)


def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def normalize_person_name(name: str) -> str:
    s = ascii_fold(name or "").lower()
    s = re.sub(r"\b(dr|mr|mrs|ms|prof|sir)\.?\s+", "", s)
    s = re.sub(r"[^a-z\s-]", " ", s).replace("-", " ")
    return re.sub(r"\s+", " ", s).strip()


def looks_like_person_name(name: str, company_name: str = "") -> bool:
    tokens = (name or "").replace(".", ". ").split()
    if not 2 <= len(tokens) <= 4 or len(name) > 60:
        return False
    company_tokens = {t.lower() for t in re.findall(r"[A-Za-z]+", company_name)}
    words = [t.strip(".,'’").lower() for t in tokens]
    if any(w in _NAME_STOP or w in company_tokens for w in words if len(w) > 1):
        return False
    return all(t[0].isupper() for t in tokens)


def name_parts(name: str) -> tuple[str, str] | None:
    parts = [re.sub(r"[^a-z]", "", p) for p in normalize_person_name(name).split()]
    parts = [p for p in parts if p]
    return (parts[0], parts[-1]) if len(parts) >= 2 else None


def name_from_local(local: str) -> str | None:
    m = re.fullmatch(r"([a-z]{2,20})[._-]([a-z]{2,25})", local.lower())
    return f"{m.group(1).capitalize()} {m.group(2).capitalize()}" if m else None


def deobfuscate(text: str) -> list[str]:
    out = []
    for m in _OBFUSCATED_RE.finditer(text or ""):
        domain = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\}|<dot>|\s+dot\s+|\.)\s*", ".", m.group(2), flags=re.I)
        if "." in domain and (re.search(r"\[at\]|\(at\)|\{at\}|<at>", m.group(0), re.I) or " dot " in m.group(0).lower()):
            out.append(f"{m.group(1)}@{domain}".lower())
    return out


def emails_in(text: str) -> list[str]:
    found: list[str] = []
    for e in [*(m.group(0) for m in EMAIL_RE.finditer(text or "")), *deobfuscate(text)]:
        e = e.strip(".").lower()
        local, _, domain = e.partition("@")
        if (domain in _PLACEHOLDER_DOMAINS or local in _PLACEHOLDER_LOCALS
                or re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", domain) or e in found):
            continue
        found.append(e)
    return found


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", ascii_fold(s or "").replace("’", "'")).strip().lower()


_MX_CACHE: dict[str, tuple[float, bool | None]] = {}


def mx_check(domain: str) -> bool | None:
    """True: domain has MX records; False: NXDOMAIN / no MX; None: lookup failed (unknown)."""
    domain = (domain or "").lower().strip(".")
    cached = _MX_CACHE.get(domain)
    now = datetime.now(UTC).timestamp()
    if cached and now - cached[0] < 6 * 3600:
        return cached[1]
    try:
        import dns.resolver

        answers = dns.resolver.resolve(domain, "MX", lifetime=6)
        result: bool | None = len(answers) > 0
    except ImportError:  # pragma: no cover - dnspython is a declared dependency
        result = None
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        result = False if name in ("NXDOMAIN", "NoAnswer", "NoNameservers") else None
    _MX_CACHE[domain] = (now, result)
    return result


def hunter_client() -> Any | None:
    """``app.integrations.hunter`` if installed (its functions return None when not configured)."""
    try:
        return importlib.import_module("app.integrations.hunter")
    except ImportError:
        return None


# ---------------------------------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------------------------------


@dataclass
class Candidate:
    name: str
    origin: str  # hn | page | team_page | job_description | web_research | hunter | pattern
    title: str | None = None
    role_category: str = "other"
    email: str | None = None
    email_kind: str | None = None  # verified | hunter | pattern
    email_source: str | None = None
    linkedin_url: str | None = None
    profile_url: str | None = None
    sources: list[dict[str, str]] = field(default_factory=list)
    confidence: float = 0.5
    relevance: str | None = None
    generic_inbox: bool = False
    name_from_email: bool = False

    @property
    def key(self) -> str:
        return normalize_person_name(self.name)

    def add_source(self, url: str | None, quote: str | None) -> None:
        if not url:
            return
        item = {"url": url, "quote": (quote or "").strip()[:300]}
        if item not in self.sources:
            self.sources.append(item)

    def status(self) -> str:
        if self.email and self.email_kind == "verified":
            return ContactStatus.VERIFIED_EMAIL.value
        if self.email and self.email_kind in ("hunter", "pattern"):
            return ContactStatus.INFERRED_EMAIL.value
        if self.linkedin_url or self.profile_url:
            return ContactStatus.PUBLIC_PROFILE.value
        return ContactStatus.UNAVAILABLE.value


def merge_into(a: Candidate, b: Candidate) -> None:
    """Merge ``b`` into ``a`` (same person)."""
    if b.email and (not a.email or (a.email_kind != "verified" and b.email_kind == "verified")):
        a.email, a.email_kind, a.email_source = b.email, b.email_kind, b.email_source
    if a.name_from_email and not b.name_from_email:
        a.name, a.name_from_email = b.name, False
    a.title = a.title or b.title
    if a.role_category == "other" and b.role_category != "other":
        a.role_category = b.role_category
    a.linkedin_url = a.linkedin_url or b.linkedin_url
    a.profile_url = a.profile_url or b.profile_url
    a.relevance = a.relevance or b.relevance
    a.confidence = max(a.confidence, b.confidence)
    a.generic_inbox = a.generic_inbox and b.generic_inbox
    for src in b.sources:
        if src not in a.sources:
            a.sources.append(src)


class CandidatePool:
    def __init__(self) -> None:
        self.items: dict[str, Candidate] = {}

    def add(self, cand: Candidate) -> Candidate | None:
        if not cand.name.strip():
            return None
        if cand.role_category == "other" and cand.title:
            cand.role_category = classify_role(cand.title)
        for existing in self.items.values():  # same email => same person
            if cand.email and existing.email == cand.email:
                merge_into(existing, cand)
                self._rekey()
                return existing
        key = cand.key
        if key in self.items:
            merge_into(self.items[key], cand)
        else:
            self.items[key] = cand
        return self.items[key]

    def _rekey(self) -> None:
        """Re-index after a merge renamed someone (e.g. "Jane" from jane@ → "Jane Doe" from a page)."""
        items: dict[str, Candidate] = {}
        for c in self.items.values():
            if c.key in items:
                merge_into(items[c.key], c)
            else:
                items[c.key] = c
        self.items = items

    def __iter__(self):  # noqa: ANN204
        return iter(list(self.items.values()))


def _generic_candidate(email: str, company: str, url: str, quote: str, kind: str = "verified") -> Candidate | None:
    local = email.split("@")[0]
    if local in ("founders", "founder"):
        label, role = "Founders", "founder"
    elif local in ("engineering", "eng", "tech"):
        label, role = "Engineering Team", "hiring_manager"
    elif local == "team":
        label, role = "Team", "other"
    else:
        label, role = "Hiring Team", "talent_acquisition"
    c = Candidate(name=f"{company} {label}", origin="page", role_category=role, email=email, email_kind=kind,
                  email_source=url, confidence=0.9, generic_inbox=True)
    c.add_source(url, quote)
    return c


def _name_near(text: str, email: str, company: str) -> str | None:
    idx = text.lower().find(email.lower())
    if idx < 0:
        return None
    # same line only: on team pages the previous line usually belongs to a different person
    before = text[max(0, idx - 120): idx].rsplit("\n", 1)[-1]
    after = text[idx + len(email): idx + len(email) + 60].split("\n", 1)[0]
    names = []
    for m in _NAME_RE.finditer(before):  # "Email Jane Doe" -> try "Jane Doe" too
        tokens = m.group(1).split()
        hit = next((" ".join(tokens[i:]) for i in range(len(tokens) - 1)
                    if looks_like_person_name(" ".join(tokens[i:]), company)), None)
        if hit:
            names.append(hit)
    if names:
        return names[-1]
    m = re.match(r"\s*[(\[,–—-]\s*" + _NAME_RE.pattern, after)
    if m and looks_like_person_name(m.group(1), company):
        return m.group(1)
    return None


def _snippet(text: str, needle: str, width: int = 120) -> str:
    i = text.lower().find(needle.lower())
    if i < 0:
        return ""
    return re.sub(r"\s+", " ", text[max(0, i - width // 2): i + len(needle) + width // 2]).strip()


def candidates_from_emails(text: str, emails: list[str], url: str, company: str, company_domain: str, *,
                           origin: str, any_domain: bool = False, link_names: dict[str, str] | None = None) -> list[Candidate]:
    """Turn emails published at ``url`` into candidates (verified: they literally appear there)."""
    out = []
    for email in emails:
        local, _, domain = email.partition("@")
        if not any_domain and company_domain and registrable_domain(domain) != company_domain:
            continue  # third-party address (agency, investor, vendor)
        if local in ("noreply", "no-reply", "donotreply") or (origin != "hn" and local in NON_HIRING_LOCALS):
            continue
        quote = _snippet(text, email) or email
        if local in GENERIC_HIRING_LOCALS or (origin == "hn" and local in NON_HIRING_LOCALS):
            c = _generic_candidate(email, company, url, quote)
            if c:
                c.origin = origin
                out.append(c)
            continue
        name = (link_names or {}).get(email) or _name_near(text, email, company)
        local_name = name_from_local(local)
        if name and local_name and not detect_pattern(local, name) and normalize_person_name(local_name) != \
                normalize_person_name(name):
            name = local_name  # "Contact Tom Brown or jane.doe@…": the address itself names its owner
        from_email = False
        if not name:
            name, from_email = name_from_local(local), True
        if not name:
            if len(local) < 3 or not local.isalpha():
                continue
            name = local.capitalize()
        c = Candidate(name=name, origin=origin, email=email, email_kind="verified", email_source=url,
                      confidence=0.85 if not from_email else 0.6, name_from_email=from_email,
                      # the person who posted a "Who is hiring" comment with their own address runs the hire
                      role_category="hiring_manager" if origin == "hn" else "other",
                      relevance="Posted this opening on Hacker News with this address" if origin == "hn" else None)
        c.add_source(url, quote)
        out.append(c)
    return out


_TITLE_HINT = re.compile(r"\b(founder|co-?founder|ceo|cto|chief|vp|vice president|head of|director|manager|lead|"
                         r"principal|engineer|recruit|talent|people|scientist|architect|president)\b", re.I)


def people_from_page(page: Page, company: str) -> list[Candidate]:
    """Deterministic people extraction: JSON-LD Person + "Name / Title" team-card lines."""
    out: list[Candidate] = []
    for obj in json_ld_objects(page.soup):
        if "person" not in _ld_types(obj):
            continue
        name = str(obj.get("name") or "").strip()
        if not looks_like_person_name(name, company):
            continue
        title = str(obj.get("jobTitle") or "").strip() or None
        same_as = obj.get("sameAs") or []
        same_as = same_as if isinstance(same_as, list) else [same_as]
        linkedin = next((u for u in same_as if isinstance(u, str) and LINKEDIN_PROFILE_RE.match(u)), None)
        c = Candidate(name=name, origin="team_page", title=title, role_category=classify_role(title),
                      linkedin_url=linkedin, profile_url=page.url, confidence=0.8)
        email = str(obj.get("email") or "").replace("mailto:", "").strip().lower()
        if email and email in page.html.lower():
            c.email, c.email_kind, c.email_source = email, "verified", page.url
        c.add_source(page.url, f"{name}{f', {title}' if title else ''} (structured data)")
        out.append(c)
    lines = page.text.splitlines()
    for i, line in enumerate(lines):
        line = line.strip()
        m = re.match(r"^(.{3,60}?)\s*[,–—|·-]\s*(.{2,80})$", line)
        pairs = []
        if m and looks_like_person_name(m.group(1).strip(), company) and _TITLE_HINT.search(m.group(2)):
            pairs.append((m.group(1).strip(), m.group(2).strip()))
        elif looks_like_person_name(line, company) and i + 1 < len(lines):
            nxt = lines[i + 1].strip()
            if len(nxt) <= 80 and _TITLE_HINT.search(nxt) and not looks_like_person_name(nxt, company):
                pairs.append((line, nxt))
        for name, title in pairs:
            c = Candidate(name=name, origin="team_page", title=title, role_category=classify_role(title),
                          profile_url=page.url, confidence=0.7)
            c.add_source(page.url, f"{name} — {title}")
            out.append(c)
    return out


_JD_PEOPLE = re.compile(
    r"(?i:hiring manager|recruiter|talent partner|report(?:ing)? (?:directly )?to|contact|reach out to|questions\?)"
    r"\s*(?:is|:|–|—|-)?\s*" + _NAME_RE.pattern + r"(?:\s*,\s*(?:our\s+)?([A-Za-z ,&/]{2,60}))?",
)


def people_from_job_description(job: Job, company: str) -> list[Candidate]:
    out = []
    text = job.description_text or ""
    url = job.source_url or job.apply_url
    for m in _JD_PEOPLE.finditer(text):
        name = m.group(1)
        if not looks_like_person_name(name, company):
            continue
        title = (m.group(2) or "").strip() or None
        if title and not _TITLE_HINT.search(title):
            title = None
        role = classify_role(title) if title else ("hiring_manager" if "report" in m.group(0).lower()
                                                   or "hiring manager" in m.group(0).lower() else
                                                   "talent_acquisition" if "recruit" in m.group(0).lower() else "other")
        c = Candidate(name=name, origin="job_description", title=title, role_category=role, confidence=0.75)
        c.add_source(url, m.group(0)[:200])
        out.append(c)
    return out


def hn_text(job: Job) -> str:
    raw = job.raw or {}
    parts = []
    for key in ("text", "comment_text", "html", "story_text", "body"):
        v = raw.get(key)
        if isinstance(v, str) and v.strip():
            parts.append(html_to_text(v) if ("<" in v or "&" in v) else v)  # bs4 decodes entities
    if job.description_text:
        parts.append(job.description_text)
    return "\n".join(parts)


def hn_mailto_names(job: Job) -> dict[str, str]:
    raw_html = str((job.raw or {}).get("text") or (job.raw or {}).get("comment_text") or "")
    if "mailto:" not in raw_html:
        return {}
    from bs4 import BeautifulSoup

    out = {}
    for a in BeautifulSoup(raw_html, "lxml").select('a[href^="mailto:"]'):
        email = str(a["href"])[7:].split("?")[0].strip().lower()
        text = a.get_text(" ", strip=True)
        if email and looks_like_person_name(text):
            out[email] = text
    return out


# ---------------------------------------------------------------------------------------------------
# LLM schemas
# ---------------------------------------------------------------------------------------------------

RoleLiteral = Literal["founder", "cto", "vp_engineering", "engineering_manager", "ai_lead", "technical_recruiter",
                      "talent_acquisition", "hiring_manager", "engineer", "other"]


class ExtractedPerson(BaseModel):
    name: str
    title: str
    email: str = Field(description='"" if none')
    quote: str
    source_url: str


class PeopleExtraction(BaseModel):
    people: list[ExtractedPerson]
    injection_detected: bool


class ResearchedPerson(BaseModel):
    name: str
    title: str
    role_category: RoleLiteral
    currently_at_company: bool
    source_url: str
    quote: str
    linkedin_url: str = Field(description='linkedin.com/in/... from the sources, or ""')
    profile_url: str = Field(description='other public professional page from the sources, or ""')
    email: str = Field(description='only if published verbatim on a public page, else ""')
    email_source_url: str
    relevance: str


class ContactResearch(BaseModel):
    people: list[ResearchedPerson]
    injection_detected: bool


def _llm_extract(ctx: TaskContext, company: str, company_id: int, blocks: list[tuple[str, str]]) -> list[Candidate]:
    """Claude extraction of named people from texts we fetched; every field is checked against the text."""
    if not blocks:
        return []
    user = (f"Company: {company}\nExtract the people described in the instructions from these blocks.\n\n"
            + "\n\n".join(f"Block source_url: {url}\n{wrap(text, url, max_chars=15000)}" for url, text in blocks))
    result = ctx.llm.structured(purpose=f"contacts.extract:company:{company_id}",
                                instructions=P.EXTRACTION_INSTRUCTIONS, user=user, schema=PeopleExtraction,
                                include_profile=False)
    by_url = {norm_url(u): (u, _norm_text(t), t) for u, t in blocks}
    out = []
    for p in result.people:
        block = by_url.get(norm_url(p.source_url))
        if block is None:
            continue
        url, normed, raw = block
        if not (looks_like_person_name(p.name, company) and _norm_text(p.name) in normed
                and _norm_text(p.quote) in normed):
            continue
        title = p.title.strip() if p.title.strip() and _norm_text(p.title) in normed else None
        c = Candidate(name=p.name.strip(), origin="team_page", title=title, role_category=classify_role(title),
                      confidence=0.75, profile_url=url if "news.ycombinator.com" not in url else None)
        email = p.email.strip().lower()
        if email and email in raw.lower():
            c.email, c.email_kind, c.email_source = email, "verified", url
        c.add_source(url, p.quote)
        out.append(c)
    return out


def _llm_research(ctx: TaskContext, company: Company, job: Job | None, domain: str,
                  notes: list[str]) -> tuple[list[Candidate], list[dict[str, str]]]:
    target = f'the "{job.title}" opening' if job else "engineering roles"
    user = (f"Company: {company.name}\nWebsite: {company.website or (f'https://{domain}' if domain else 'unknown')}\n"
            f"Purpose: identify who the candidate should contact about {target}.\n"
            f"Company size (if known): {company.size or 'unknown'}")
    people, sources, _notes = ctx.llm.research(
        purpose=f"contacts.research:company:{company.id}",
        instructions=P.RESEARCH_INSTRUCTIONS,
        user=user,
        schema=ContactResearch,
        structure_instructions=P.STRUCTURE_INSTRUCTIONS,
        max_searches=5,
        max_fetches=6,
        fetch_blocked_domains=list(NEVER_FETCH_HOSTS),
        include_profile=False,
    )
    allowed = UrlSet(s.get("url") for s in sources)
    titles = {norm_url(s.get("url")): _norm_text(s.get("title") or "") for s in sources}
    out, confirmations = [], 0
    for p in people.people:
        if not p.currently_at_company or p.source_url not in allowed or not looks_like_person_name(p.name, company.name):
            notes.append(f"research: dropped unverifiable person '{p.name[:40]}'")
            continue
        last = normalize_person_name(p.name).split()[-1]
        in_title = last in titles.get(norm_url(p.source_url), "")
        if not in_title and last not in _norm_text(p.quote):
            notes.append(f"research: '{p.name[:40]}' not named in its source")
            continue
        title = p.title.strip() or None
        role = classify_role(title) if title else p.role_category
        c = Candidate(name=p.name.strip(), origin="web_research", title=title,
                      role_category=role if role != "other" else p.role_category,
                      confidence=0.8 if in_title else 0.6, relevance=p.relevance.strip() or None)
        c.add_source(p.source_url, p.quote)
        li = p.linkedin_url.strip() or (p.source_url if LINKEDIN_PROFILE_RE.match(p.source_url) else "")
        if li and LINKEDIN_PROFILE_RE.match(li) and li in allowed:
            c.linkedin_url = li  # recorded from search results; never fetched
        prof = p.profile_url.strip()
        if prof and prof in allowed and not is_never_fetch(prof):
            c.profile_url = prof
        elif not is_never_fetch(p.source_url) and domain and registrable_domain(host_of(p.source_url)) == domain:
            c.profile_url = p.source_url  # the company's own page about the person
        email = p.email.strip().lower()
        if email and EMAIL_RE.fullmatch(email):
            src = p.email_source_url.strip()
            if src and not is_never_fetch(src) and confirmations < MAX_EMAIL_CONFIRMATIONS and (
                    src in allowed or registrable_domain(host_of(src)) == domain):
                confirmations += 1
                page = fetch_page(src, notes)  # re-fetch & confirm the literal address
                if page is not None and email in page.html.lower():
                    c.email, c.email_kind, c.email_source = email, "verified", page.url
                else:
                    notes.append(f"research: email for {p.name[:40]} not confirmed on {src[:80]} — dropped")
            else:
                notes.append(f"research: email for {p.name[:40]} has no fetchable public source — dropped")
        out.append(c)
    return out, sources


def _hunter_candidates(domain: str, company: str, notes: list[str], pool: CandidatePool) -> list[Candidate]:
    hunter = hunter_client()
    if hunter is None or not domain:
        return []
    try:
        data = hunter.domain_search(domain)
    except Exception as exc:  # noqa: BLE001 - optional integration
        notes.append(f"hunter: {type(exc).__name__}")
        return []
    if not data:
        return []
    data = data.get("data", data) if isinstance(data, dict) else {}
    known = {c.key for c in pool}
    out, confirmations = [], 0
    for e in data.get("emails") or []:
        email = str(e.get("value") or "").lower().strip()
        if not EMAIL_RE.fullmatch(email) or registrable_domain(email.split("@")[1]) != domain:
            continue
        name = f"{e.get('first_name') or ''} {e.get('last_name') or ''}".strip()
        position = str(e.get("position") or "").strip() or None
        role = classify_role(position)
        local = email.split("@")[0]
        confidence = e.get("confidence")
        kind, src = "hunter", f"{INFERRED_NOTE}: Hunter.io domain search (confidence {confidence}%)"
        for s in (e.get("sources") or [])[:2]:  # a public page Hunter saw it on can upgrade it to verified
            uri = str(s.get("uri") or "") if isinstance(s, dict) else ""
            if uri.startswith("http") and not is_never_fetch(uri) and confirmations < MAX_EMAIL_CONFIRMATIONS:
                confirmations += 1
                page = fetch_page(uri, notes)
                if page is not None and email in page.html.lower():
                    kind, src = "verified", page.url
                    break
        if name and looks_like_person_name(name):
            if role in ("other", "engineer") and normalize_person_name(name) not in known:
                continue
            c = Candidate(name=name, origin="hunter", title=position, role_category=role, email=email,
                          email_kind=kind, email_source=src, confidence=0.6)
        elif local in GENERIC_HIRING_LOCALS:
            c = _generic_candidate(email, company, src if kind == "verified" else "", "", kind=kind)
            if c is None:
                continue
            c.email_source, c.origin = src, "hunter"
        else:
            continue
        li = str(e.get("linkedin") or "")
        if li and LINKEDIN_PROFILE_RE.match(li):
            c.linkedin_url = li
        c.add_source(src if kind == "verified" else "https://hunter.io", f"Hunter.io domain search ({confidence}%)")
        out.append(c)
    return out


# ---------------------------------------------------------------------------------------------------
# Pattern inference
# ---------------------------------------------------------------------------------------------------

PATTERNS = ["{first}.{last}", "{first}_{last}", "{first}-{last}", "{first}{last}", "{f}{last}", "{f}.{last}",
            "{first}{l}", "{last}.{first}", "{last}{f}", "{first}", "{last}"]


def render_pattern(pattern: str, first: str, last: str) -> str:
    return pattern.format(first=first, last=last, f=first[:1], l=last[:1])


def detect_pattern(local: str, name: str) -> str | None:
    parts = name_parts(name)
    if not parts:
        return None
    for pattern in PATTERNS:
        if render_pattern(pattern, *parts) == local.lower():
            return pattern
    return None


def infer_pattern_emails(pool: CandidatePool, domain: str) -> int:
    """Apply the address pattern revealed by a verified same-domain personal email to named people
    without an email. Results are inferred_email with an explicit note (never verified)."""
    pattern = example = example_src = None
    for c in pool:
        if c.email and c.email_kind == "verified" and not c.generic_inbox and registrable_domain(c.email.split("@")[1]) == domain:
            p = detect_pattern(c.email.split("@")[0], c.name)
            if p:
                pattern, example, example_src = p, c.email, c.email_source
                break
    if not pattern:
        return 0
    n = 0
    for c in pool:
        parts = name_parts(c.name)
        if c.email or c.generic_inbox or not parts:
            continue
        c.email = f"{render_pattern(pattern, *parts)}@{domain}"
        c.email_kind = "pattern"
        c.email_source = (f"{INFERRED_NOTE}: pattern {pattern}@{domain} derived from verified address "
                          f"{example} ({example_src})")[:500]
        n += 1
    return n


# ---------------------------------------------------------------------------------------------------
# Prioritisation, persistence, outreach
# ---------------------------------------------------------------------------------------------------

ROLE_ORDER = {
    "small": ["cto", "founder", "ai_lead", "hiring_manager", "vp_engineering", "engineering_manager",
              "technical_recruiter", "talent_acquisition", "engineer", "other"],
    "mid": ["cto", "hiring_manager", "engineering_manager", "technical_recruiter", "ai_lead", "vp_engineering",
            "founder", "talent_acquisition", "engineer", "other"],
    "large": ["technical_recruiter", "hiring_manager", "engineering_manager", "talent_acquisition", "ai_lead",
              "vp_engineering", "cto", "founder", "engineer", "other"],
}
STATUS_ORDER = {ContactStatus.VERIFIED_EMAIL.value: 0, ContactStatus.PUBLIC_PROFILE.value: 1,
                ContactStatus.INFERRED_EMAIL.value: 2, ContactStatus.UNAVAILABLE.value: 3}
_AI_JOB_RE = re.compile(r"\b(ai|ml|machine learning|llm|genai|gen ai|applied scientist|data scien\w*|nlp)\b", re.I)


def size_bucket(company: Company, job: Job | None) -> str:
    m = re.findall(r"\d[\d,]*", company.size or "")
    if m:
        upper = int(m[-1].replace(",", ""))
        return "small" if upper <= 50 else "mid" if upper <= 200 else "large"
    stage = (company.funding_stage or "").lower()
    if re.search(r"pre-?seed|seed|series a|angel|bootstrapped", stage):
        return "small"
    if re.search(r"series [d-z]|public|ipo|acquired", stage):
        return "large"
    if re.search(r"series [bc]", stage):
        return "mid"
    return "small" if (job is not None and job.source == "hn") or "yc" in (company.tags or []) else "mid"


def rank_key(c: Candidate, order: list[str]) -> tuple:
    return (c.status() == ContactStatus.UNAVAILABLE.value, order.index(c.role_category) if c.role_category in order
            else len(order), STATUS_ORDER.get(c.status(), 9), c.generic_inbox, -c.confidence)


def relevance_text(c: Candidate, company: str, job: Job | None, bucket: str) -> str:
    role = c.role_category
    who = f"{c.title} at {company}" if c.title else f"{ROLE_LABELS.get(role, 'contact').capitalize()} at {company}"
    why = {
        "founder": f"founders at a {bucket}-sized company usually make or strongly influence engineering hires",
        "cto": "owns the technical direction and typically the engineering hiring bar",
        "vp_engineering": "leads engineering and decides on headcount and team placement",
        "engineering_manager": "likely manages the team the role sits in",
        "hiring_manager": "named as the hiring manager or the person the role reports to",
        "ai_lead": "leads AI/ML work, the area this role contributes to",
        "technical_recruiter": "recruits for engineering roles and runs the process",
        "talent_acquisition": "runs hiring logistics, including sponsorship/relocation questions",
        "engineer": "can give an insider view of the team and possibly a referral",
    }.get(role, "may be able to route the application to the right person")
    text = f"{who}: {why}"
    if job is not None:
        text += f" — relevant to the {job.title} opening"
    if c.relevance:
        text += f". Research note: {c.relevance}"
    return text[:1000]


def upsert_contacts(s: Any, company: Company, job: Job | None, selected: list[Candidate],
                    matches: dict[str, Contact], bucket: str) -> tuple[list[Contact], int, int]:
    created = updated = 0
    out: list[Contact] = []
    for c in selected:
        contact = matches.get(c.key)
        status = c.status()
        if contact is None:
            contact = Contact(company_id=company.id, name=c.name[:200], crm_stage=CRMStage.RESEARCHED.value)
            s.add(contact)
            created += 1
        else:
            updated += 1
        contact.title = contact.title or (c.title[:300] if c.title else None)
        if contact.role_category in (None, "", "other") and c.role_category:
            contact.role_category = c.role_category
        contact.linkedin_url = contact.linkedin_url or c.linkedin_url
        contact.profile_url = contact.profile_url or c.profile_url
        user_email = (contact.email_source or "").startswith("added by user")
        if c.email and not user_email:
            replace = (not contact.email or contact.email == c.email
                       or (contact.contact_status != ContactStatus.VERIFIED_EMAIL.value and c.email_kind == "verified"))
            if replace:
                contact.email, contact.email_source = c.email, (c.email_source or "")[:500]
        # recompute status from what the row now holds; never downgrade a verified address
        if contact.contact_status == ContactStatus.VERIFIED_EMAIL.value and contact.email:
            pass
        elif contact.email and contact.email == c.email:
            contact.contact_status = status
        elif contact.email:
            pass  # keep existing classification of an address we did not re-check
        elif contact.linkedin_url or contact.profile_url:
            contact.contact_status = ContactStatus.PUBLIC_PROFILE.value
        else:
            contact.contact_status = ContactStatus.UNAVAILABLE.value
        contact.sources = [*(contact.sources or []), *[x for x in c.sources if x not in (contact.sources or [])]][:20]
        contact.confidence = max(contact.confidence or 0.0, round(c.confidence, 2))
        if contact.crm_stage in (CRMStage.DISCOVERED.value, CRMStage.RESEARCHED.value):
            contact.crm_stage = CRMStage.RESEARCHED.value
            contact.relevance = relevance_text(c, company.name, job, bucket)
            contact.outreach_strategy = ROLE_STRATEGIES.get(contact.role_category, ROLE_STRATEGIES["other"])
        if job is not None:
            contact.job_id = contact.job_id or job.id
            if job.id not in (contact.related_job_ids or []):
                contact.related_job_ids = [*(contact.related_job_ids or []), job.id]
        out.append(contact)
    s.flush()
    return out, created, updated


def outreach_drafts_today(s: Any) -> int:
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    messages = s.scalar(select(func.count(OutreachMessage.id)).where(OutreachMessage.created_at >= start)) or 0
    pending = s.scalar(select(func.count(Task.id)).where(
        Task.kind == kinds.OUTREACH_DRAFT, Task.status.in_((TaskStatus.QUEUED.value, TaskStatus.RUNNING.value)))) or 0
    return int(messages) + int(pending)


def enqueue_outreach(ctx: TaskContext, s: Any, company: Company, job: Job | None, contacts: list[Contact],
                     automation: AutomationPrefs, bucket: str) -> list[int]:
    if not automation.auto_draft_outreach:
        return []
    remaining = automation.max_outreach_drafts_per_day - outreach_drafts_today(s)
    since = datetime.now(UTC) - timedelta(days=30)
    company_recent = s.scalar(select(func.count(OutreachMessage.id)).where(
        OutreachMessage.company_id == company.id, OutreachMessage.created_at >= since,
        OutreachMessage.status.notin_((OutreachStatus.REJECTED.value, OutreachStatus.CANCELLED.value)))) or 0
    remaining = min(remaining, automation.max_outreach_per_company_per_30d - int(company_recent),
                    1 if bucket == "small" else 2)
    if remaining <= 0:
        return []
    contacted = set(s.scalars(select(OutreachMessage.contact_id).where(
        OutreachMessage.contact_id.in_([c.id for c in contacts]),
        OutreachMessage.status.notin_((OutreachStatus.REJECTED.value, OutreachStatus.CANCELLED.value)))).all())
    task_ids = []
    for c in contacts:
        if len(task_ids) >= remaining:
            break
        if (c.do_not_contact or c.id in contacted or c.crm_stage != CRMStage.RESEARCHED.value
                or c.contact_status not in (ContactStatus.VERIFIED_EMAIL.value, ContactStatus.PUBLIC_PROFILE.value)):
            continue
        payload: dict[str, Any] = {"contact_id": c.id}
        if job is not None:
            payload["job_id"] = job.id
        task_ids.append(ctx.enqueue(
            kinds.OUTREACH_DRAFT, payload, dedupe_key=f"outreach-draft:{c.id}:{job.id if job else 'none'}",
            entity_type="contact", entity_id=c.id, title=f"Drafting outreach to {c.name}", db=s))
    return task_ids


# ---------------------------------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------------------------------


def _candidate_pages(company: Company, homepage: str | None, links: dict[str, list[str]]) -> list[tuple[str, str]]:
    """(url, kind) pages worth checking for emails/people, in priority order, deduplicated."""
    pages: list[tuple[str, str]] = []
    for kind in ("team", "about", "contact", "careers"):
        for u in links.get(kind, [])[:1]:
            pages.append((u, kind))
    if company.careers_url:
        pages.append((company.careers_url, "careers"))
    if homepage:
        base = homepage.rstrip("/")
        for path, kind in (("/team", "team"), ("/about", "about"), ("/careers", "careers"), ("/contact", "contact")):
            pages.append((base + path, kind))
    seen, out = set(), []
    for u, kind in pages:
        if norm_url(u) not in seen and not is_never_fetch(u):
            seen.add(norm_url(u))
            out.append((u, kind))
    return out


@task(kinds.CONTACTS_DISCOVER, agent=AGENT, concurrency=2, timeout_s=900, max_attempts=MAX_ATTEMPTS)
def discover_contacts(ctx: TaskContext, payload: dict) -> dict:
    """Find decision-makers and recruiters at a company from public sources; classify and store them."""
    try:
        company_id = int(payload["company_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentError(f"contacts.discover needs an integer company_id: {payload!r}") from exc
    job_id = payload.get("job_id")
    notes: list[str] = []

    with ctx.session() as s:
        company = s.get(Company, company_id)
        if company is None:
            return {"status": "skipped", "reason": "company not found"}
        job = s.get(Job, int(job_id)) if job_id else None
        jobs = [job] if job else list(s.scalars(select(Job).where(Job.company_id == company_id).limit(5)).all())
        homepage = resolve_homepage(company, jobs)
        domain = registrable_domain(company.domain or host_of(homepage)) if (company.domain or homepage) else ""
        research = s.scalar(select(CompanyResearch).where(CompanyResearch.company_id == company_id)
                            .order_by(CompanyResearch.created_at.desc(), CompanyResearch.id.desc()).limit(1))
        links: dict[str, list[str]] = dict((research.dossier or {}).get("links") or {}) if research else {}
        name = company.name
        s.expunge_all()
    ctx.log(f"Finding decision-makers at {name}", entity_type="company", entity_id=company_id)

    pool = CandidatePool()
    llm_blocks: list[tuple[str, str]] = []
    # (a) HN "Who is hiring" post: emails in the post text are published by the poster.
    if job is not None and (job.source or "").lower() in ("hn", "hackernews", "hn_whoishiring"):
        text = hn_text(job)
        url = job.source_url or f"https://news.ycombinator.com/item?id={job.source_job_id}"
        listed = [str(e).lower() for e in (job.raw or {}).get("contact_emails") or []]
        found = emails_in(text)
        emails = [*found, *[e for e in listed if e in found]]
        for c in candidates_from_emails(text, list(dict.fromkeys(emails)), url, name, domain, origin="hn",
                                        any_domain=True, link_names=hn_mailto_names(job)):
            c.email_source = f"{url} (Hacker News 'Who is hiring' post)"
            pool.add(c)
        llm_blocks.append((url, text[:15000]))
    # (d) people named in the job description
    if job is not None:
        for c in people_from_job_description(job, name):
            pool.add(c)
        if (job.source or "").lower() not in ("hn", "hackernews", "hn_whoishiring") and job.description_text:
            if _JD_PEOPLE.search(job.description_text):
                llm_blocks.append((job.source_url or job.apply_url or f"job:{job.id}", job.description_text[:15000]))

    # (b)+(c) company pages (robots.txt honoured; LinkedIn never fetched)
    fetched_pages: list[str] = []
    if homepage and not links:
        home = fetch_page(homepage, notes)
        if home is not None:
            links = discover_links(home.soup, home.url)
            fetched_pages.append(home.url)
            for c in candidates_from_emails(home.text, emails_in(home.text + " " + home.html), home.url, name, domain,
                                            origin="page"):
                pool.add(c)
    fetches = 0
    for url, kind in _candidate_pages(company, homepage, links):
        if fetches >= MAX_PAGE_FETCHES:
            break
        ctx.check_cancelled()
        fetches += 1
        page = fetch_page(url, notes)
        if page is None or norm_url(page.url) in {norm_url(u) for u in fetched_pages}:
            continue
        fetched_pages.append(page.url)
        mailto_names = {}
        for a in page.soup.select('a[href^="mailto:"]'):
            email = str(a["href"])[7:].split("?")[0].strip().lower()
            if looks_like_person_name(a.get_text(" ", strip=True), name):
                mailto_names[email] = a.get_text(" ", strip=True)
        page_emails = emails_in(page.text + " " + " ".join(f"{e} " for e in mailto_names) + " ".join(
            str(a["href"])[7:].split("?")[0] for a in page.soup.select('a[href^="mailto:"]')))
        for c in candidates_from_emails(page.text, page_emails, page.url, name, domain, origin="page",
                                        link_names=mailto_names):
            pool.add(c)
        if kind in ("team", "about"):
            for c in people_from_page(page, name):
                pool.add(c)
            if scan_for_injection(page.text):
                notes.append(f"{page.url}: text addressed to AI systems ignored")
            llm_blocks.append((page.url, page.text[:15000]))

    # Claude: extraction from our own pages + web research
    method = "deterministic"
    research_sources: list[dict[str, str]] = []
    if ctx.llm.available():
        try:
            for c in _llm_extract(ctx, name, company_id, llm_blocks[:4]):
                pool.add(c)
            with ctx.session() as s:
                company_row = s.get(Company, company_id)
                job_row = s.get(Job, job.id) if job else None
                s.expunge_all()
            ctx.log(f"Researching founders, the CTO and hiring leads of {name}", entity_type="company",
                    entity_id=company_id)
            people, research_sources = _llm_research(ctx, company_row, job_row, domain, notes)
            for c in people:
                pool.add(c)
            method = "llm_web"
        except LLMNotConfigured:
            notes.append("Claude not configured — deterministic sources only")
        except BudgetExceeded as exc:
            notes.append(f"Claude budget reached ({exc}) — deterministic sources only")
        except (DeferTask, TaskCancelled):
            raise
        except PermanentError as exc:
            notes.append(f"Claude research unavailable: {exc}")
        except Exception as exc:  # noqa: BLE001
            if ctx.attempt < MAX_ATTEMPTS:
                raise
            notes.append(f"Claude research failed: {type(exc).__name__}")
    if any(s_.get("fetched") and is_never_fetch(s_.get("url")) for s_ in research_sources):
        log.error("web research fetched a blocked host for company %s", company_id)

    # (f) Hunter.io (inferred unless confirmed on a public page) and pattern inference
    for c in _hunter_candidates(domain, name, notes, pool):
        pool.add(c)
    inferred = infer_pattern_emails(pool, domain) if domain else 0

    with ctx.session() as s:
        company = s.get(Company, company_id)
        job = s.get(Job, int(job_id)) if job_id else None
        automation = get_section(s, "automation", AutomationPrefs)
        bucket = size_bucket(company, job)
        order = list(ROLE_ORDER[bucket])
        if job is not None and _AI_JOB_RE.search(job.title or "") and "ai_lead" in order:
            order.remove("ai_lead")
            order.insert(1, "ai_lead")
        existing = list(s.scalars(select(Contact).where(Contact.company_id == company_id)).all())
        by_name = {normalize_person_name(c.name): c for c in existing}
        by_email = {c.email.lower(): c for c in existing if c.email}
        by_li = {norm_url(c.linkedin_url): c for c in existing if c.linkedin_url}
        matches: dict[str, Contact] = {}
        for cand in pool:
            hit = by_name.get(cand.key) or (by_email.get(cand.email) if cand.email else None) or (
                by_li.get(norm_url(cand.linkedin_url)) if cand.linkedin_url else None)
            if hit is not None:
                matches[cand.key] = hit
        ranked = sorted(pool, key=lambda c: rank_key(c, order))
        merges = [c for c in ranked if c.key in matches and not matches[c.key].do_not_contact]
        active_existing = sum(1 for c in existing if not c.do_not_contact)
        slots = max(0, automation.max_contacts_per_company - active_existing)
        new = [c for c in ranked if c.key not in matches][:slots]
        selected = sorted([*merges, *new], key=lambda c: rank_key(c, order))

        # MX-check every email we are about to store; inferred addresses on dead domains are dropped.
        for i, c in enumerate(selected):
            if i < 2 and not c.generic_inbox and c.role_category not in ("other", "engineer"):
                ctx.log(f"Researching the {ROLE_LABELS[c.role_category]} of {name}: {c.name}",
                        entity_type="company", entity_id=company_id)
            if not c.email:
                continue
            mx = mx_check(c.email.split("@")[1])
            if mx is False:
                if c.email_kind == "verified":
                    c.email_source = f"{c.email_source} (warning: domain has no MX record)"[:500]
                    c.confidence = min(c.confidence, 0.4)
                else:
                    notes.append(f"dropped inferred {c.email}: domain has no MX record")
                    c.email = c.email_kind = c.email_source = None
            elif mx is None and c.email_kind != "verified":
                c.email_source = f"{c.email_source} (MX lookup failed)"[:500]

        stored, created, updated = upsert_contacts(s, company, job, selected, matches, bucket)
        stored.sort(key=lambda ct: (STATUS_ORDER.get(ct.contact_status, 9) >= 3,
                                    order.index(ct.role_category) if ct.role_category in order else 99,
                                    STATUS_ORDER.get(ct.contact_status, 9)))
        draft_tasks = enqueue_outreach(ctx, s, company, job, stored, automation, bucket)
        summary = [{"id": ct.id, "name": ct.name, "role": ct.role_category, "status": ct.contact_status} for ct in stored]
        verified = sum(1 for ct in stored if ct.contact_status == ContactStatus.VERIFIED_EMAIL.value)

    decision_makers = [x for x in summary if x["role"] not in ("engineer", "other")]
    if summary:
        ctx.log(f"Found {len(decision_makers) or len(summary)} decision-maker{'s' if (len(decision_makers) or len(summary)) != 1 else ''}"
                f" at {name} ({verified} verified email{'s' if verified != 1 else ''})",
                level="success", entity_type="company", entity_id=company_id, contacts=summary)
    else:
        ctx.log(f"No public decision-maker contacts found at {name}", entity_type="company", entity_id=company_id)
    return {"status": "ok", "method": method, "created": created, "updated": updated, "verified_emails": verified,
            "pattern_inferred": inferred, "candidates_seen": len(pool.items), "contacts": summary,
            "outreach_draft_tasks": draft_tasks, "pages_fetched": len(fetched_pages), "notes": notes[:30]}
