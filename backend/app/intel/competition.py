"""How crowded a job is likely to be: an explainable estimate, not a measurement.

Nobody publishes applicant counts, so this uses signals that track applicant volume: how famous the employer
is (household-name AI labs and big tech receive thousands of applications per opening), its size, whether the
role is open to the whole world, whether it is spread across public job boards, and entry-level titles.

``score`` is 0-100 where **higher means less competition** (better odds), so it can sit in the priority
formula next to match and category. Every point deducted comes with a reason the dashboard shows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.intel.dedupe import normalize_company

BASELINE = 85.0  # an unknown company hiring through its own careers page, for a location-bound role

LEVELS = (  # (min score, level)
    (70.0, "low"),
    (55.0, "medium"),
    (40.0, "high"),
    (0.0, "very_high"),
)
HIGH_COMPETITION_BELOW = 55.0  # scores under this are "high" or "very_high"
LEVEL_LABELS = {"low": "Low", "medium": "Medium", "high": "High", "very_high": "Very high"}

# Household names: frontier AI labs, big tech and the most talked-about AI / developer-tool companies.
DEFAULT_FAMOUS_COMPANIES: list[str] = [
    "OpenAI", "Anthropic", "Google", "Google DeepMind", "DeepMind", "Meta", "Apple", "Microsoft", "Amazon", "AWS",
    "NVIDIA", "Netflix", "Tesla", "SpaceX", "xAI", "Mistral AI", "Perplexity", "Stripe", "Databricks", "Spotify",
    "Airbnb", "Uber", "Figma", "Notion", "Discord", "Reddit", "Coinbase", "Duolingo", "Scale AI", "Character.AI",
    "Hugging Face", "ElevenLabs", "Runway", "Stability AI", "Midjourney", "Anysphere", "Cursor", "Replit",
    "Palantir", "Shopify", "GitHub", "LinkedIn", "Canva", "Revolut", "Cohere", "Vercel", "Lovable", "Linear",
    "Supabase", "Black Forest Labs", "Isomorphic Labs", "Thinking Machines Lab", "Safe Superintelligence",
    "Snowflake", "Cloudflare",
]
# Widely known employers and well-funded scale-ups: still many applicants per opening.
DEFAULT_WELL_KNOWN_COMPANIES: list[str] = [
    "Salesforce", "Adobe", "Oracle", "IBM", "Intel", "AMD", "Samsung", "SAP", "Atlassian", "Booking.com",
    "MongoDB", "Datadog", "Elastic", "GitLab", "Twilio", "Dropbox", "Pinterest", "Robinhood", "Instacart", "Lyft",
    "Zalando", "Delivery Hero", "HelloFresh", "Grab", "Airwallex", "Klarna", "Adyen", "Wise", "Monzo", "N26",
    "Checkout.com", "Celonis", "Personio", "DeepL", "Synthesia", "Wolt", "Deliveroo", "JetBrains", "Glean",
    "Harvey", "Sierra", "Ramp", "Brex", "Mercury", "Vanta", "PostHog", "n8n", "Nebius", "CoreWeave",
    "Together AI", "Lambda", "Modal", "Poolside", "Suno", "Zapier", "Webflow", "Airtable", "Asana", "1Password",
    "Grafana Labs", "Sentry", "Mozilla", "Wikimedia Foundation", "Toptal", "Turing", "Faire", "Plaid", "Retool",
    "Miro", "Cerebras", "Writer", "Decagon", "LangChain", "Pinecone", "ClickHouse", "Confluent", "Okta", "Unity",
    "Roblox", "Snap", "TikTok", "ByteDance", "Bloomberg", "Jane Street", "Citadel", "Two Sigma",
]

FAMOUS_PENALTY = 50.0
WELL_KNOWN_PENALTY = 32.0

# Public boards where one posting reaches a very large audience.
JOB_BOARD_SOURCES = frozenset({
    "weworkremotely", "remoteok", "remotive", "himalayas", "jobicy", "workingnomads", "arbeitnow", "hackernews",
    "linkedin", "indeed", "wellfound", "glassdoor",
})
_WORLDWIDE_RE = re.compile(r"\b(?:world\s*-?wide|anywhere|global(?:ly)?|all countries|any (?:country|location))\b",
                           re.IGNORECASE)
_ENTRY_RE = re.compile(r"\b(?:intern(?:ship)?|graduate|new grad|junior|entry[- ]level|trainee|apprentice)\b",
                       re.IGNORECASE)
_SIZE_NUM_RE = re.compile(r"\d[\d,]*")


@dataclass
class Competition:
    score: float
    level: str
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"score": self.score, "level": self.level, "reasons": list(self.reasons)}


def level_for(score: float) -> str:
    return next(level for floor, level in LEVELS if score >= floor)


def _norm(name: str | None) -> str:
    return normalize_company(name) if name else ""


def brand_tier(names: list[str | None], famous: list[str], well_known: list[str]) -> str | None:
    """'famous', 'well_known' or None. 'NVIDIA Corporation' matches 'NVIDIA'; 'Mistral.ai' matches 'Mistral AI'."""
    candidates = {n for n in (_norm(x) for x in names) if n}
    if not candidates:
        return None

    def hit(entries: list[str]) -> bool:
        for entry in entries:
            e = _norm(entry)
            if not e:
                continue
            for c in candidates:
                if c == e or c.startswith(e + " ") or c.replace(" ", "") == e.replace(" ", ""):
                    return True
        return False

    if hit(famous):
        return "famous"
    if hit(well_known):
        return "well_known"
    return None


def company_size(size: str | None) -> int | None:
    """Upper bound of a size string: '1000+' -> 1000, '201-500' -> 500, '20' -> 20."""
    if not size:
        return None
    nums = [int(n.replace(",", "")) for n in _SIZE_NUM_RE.findall(size)]
    return max(nums) if nums else None


def estimate_competition(job: Any, company: Any, *, famous: list[str] | None = None,
                         well_known: list[str] | None = None) -> Competition:
    """Estimate how many people compete for this job. ``job``/``company`` are ORM rows (or look-alikes)."""
    famous = DEFAULT_FAMOUS_COMPANIES if famous is None else famous
    well_known = DEFAULT_WELL_KNOWN_COMPANIES if well_known is None else well_known
    pressure = 0.0
    reasons: list[str] = []

    name = getattr(company, "name", None) or getattr(job, "company_name", None) or "This company"
    tier = brand_tier([getattr(company, "name", None), getattr(job, "company_name", None)], famous, well_known)
    if tier == "famous":
        pressure += FAMOUS_PENALTY
        reasons.append(f"{name} is a household name: openings draw very large applicant pools")
    elif tier == "well_known":
        pressure += WELL_KNOWN_PENALTY
        reasons.append(f"{name} is a widely known employer: many applicants per opening")
    else:
        size = company_size(getattr(company, "size", None))
        if size is not None and size >= 5000:
            pressure += 15
            reasons.append(f"large employer ({company.size} people)")
        elif size is not None and size >= 1000:
            pressure += 10
            reasons.append(f"large employer ({company.size} people)")
        elif size is not None and size >= 200:
            pressure += 4
        elif size is not None and size <= 50:
            pressure -= 5
            reasons.append(f"small team ({company.size} people): fewer people know about it")

    remote = str(getattr(getattr(job, "remote_type", None), "value", getattr(job, "remote_type", None)) or "")
    scope = getattr(job, "remote_scope", None) or ""
    if remote == "remote":
        if _WORLDWIDE_RE.search(scope):
            pressure += 15
            reasons.append("remote and open worldwide: anyone, anywhere can apply")
        else:
            pressure += 8
            reasons.append("remote role: wider applicant pool than an office role")

    sources = {str(getattr(job, "source", "") or "").lower()}
    sources |= {str(e.get("source") or "").lower() for e in (getattr(job, "also_seen_on", None) or [])
                if isinstance(e, dict)}
    boards = sorted(s for s in sources if s in JOB_BOARD_SOURCES)
    if boards:
        pressure += 8
        reasons.append(f"advertised on public job boards ({', '.join(boards)})")
    listings = 1 + len(getattr(job, "also_seen_on", None) or [])
    if listings >= 3:
        pressure += 5
        reasons.append(f"posted on {listings} sites")

    seniority = str(getattr(getattr(job, "seniority", None), "value", getattr(job, "seniority", None)) or "")
    if seniority in ("intern", "junior", "entry") or _ENTRY_RE.search(getattr(job, "title", "") or ""):
        pressure += 10
        reasons.append("entry-level title: the most crowded tier")

    score = round(max(5.0, min(100.0, BASELINE - pressure)), 1)
    if not reasons:
        reasons.append("lesser-known employer hiring through its own careers page")
    return Competition(score=score, level=level_for(score), reasons=reasons)
