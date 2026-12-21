"""Title relevance + role family.

``is_relevant_title(title, search) -> (relevant, role_family, reason)`` is called by discovery for every listing,
so it is pure, fast and cached. It does not restrict to the literal phrase "AI Engineer": any software
engineering family relevant to an AI/LLM/backend engineer passes; excluded keywords (word-boundary aware,
"VP" never matches "MVP"), non-engineering roles and seniority far above the candidate are rejected.
"""

from __future__ import annotations

import re
from functools import lru_cache

from app.core.settings_store import SearchPrefs
from app.intel.text import fold

ROLE_FAMILIES = (
    "ai_engineer", "llm_engineer", "ml_engineer", "applied_ai", "backend", "fullstack", "platform", "data_engineer",
    "product_engineer", "forward_deployed", "solutions_engineer", "research", "frontend", "devops", "other",
)
RELEVANT_FAMILIES = {
    "ai_engineer", "llm_engineer", "ml_engineer", "applied_ai", "backend", "fullstack", "platform", "data_engineer",
    "product_engineer", "forward_deployed", "solutions_engineer", "research",
}

_AI = r"(?:ai|a\.i\.|artificial\s+intelligence|genai|gen\s*ai|generative\s+ai|llms?|agentic|agents?|ml|machine\s+learning|" \
      r"nlp|computer\s+vision|deep\s+learning|ai/ml|ml/ai)"
# (family, pattern) — first match wins
_FAMILY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("forward_deployed", re.compile(r"\bforward[- ]deployed\b|\bfde\b", re.I)),
    ("solutions_engineer", re.compile(r"\b(?:solutions?|sales|customer|field|implementation|integrations?|"
                                      r"deployment|partner)\s+(?:engineer|architect|developer)\b|\bsolutions?\s+architect\b",
                                      re.I)),
    ("research", re.compile(r"\bresearch\s+(?:engineer|scientist)\b|\bapplied\s+scientist\b|\b(?:ai|ml)\s+researcher\b|"
                            r"\bresearch(?:er)?\b.*\b(?:ai|ml|llm|machine\s+learning)\b|\bscientist\b", re.I)),
    ("llm_engineer", re.compile(r"\b(?:llm|large\s+language\s+models?|genai|gen\s*ai|generative\s+ai|prompt|nlp)\b", re.I)),
    ("applied_ai", re.compile(r"\bapplied\s+(?:ai|ml|machine\s+learning)\b", re.I)),
    ("ml_engineer", re.compile(r"\b(?:machine\s+learning|ml|mle|mlops|ml\s*ops|computer\s+vision|deep\s+learning|"
                               r"data\s+scientist|ai/ml|ml/ai)\b", re.I)),
    ("ai_engineer", re.compile(r"\b(?:ai|a\.i\.|artificial\s+intelligence|agentic|ai\s+agents?|agents?\s+engineer|"
                               r"automation\s+engineer)\b", re.I)),
    ("data_engineer", re.compile(r"\b(?:data|analytics|etl|big\s+data)\s+(?:engineer|developer|platform)\b", re.I)),
    ("platform", re.compile(r"\b(?:platform|infrastructure|infra)\s+(?:engineer|developer)\b|\bplatform\b", re.I)),
    ("devops", re.compile(r"\b(?:devops|dev\s*ops|devsecops|sre|site\s+reliability|cloud\s+engineer|cloud\s+architect|"
                          r"systems?\s+administrator|release\s+engineer|build\s+engineer)\b", re.I)),
    ("fullstack", re.compile(r"\bfull[- ]?stack\b", re.I)),
    ("frontend", re.compile(r"\b(?:front[- ]?end|ui\s+engineer|ui\s+developer|web\s+developer|react\s+developer|"
                            r"angular|vue)\b", re.I)),
    ("product_engineer", re.compile(r"\bproduct\s+(?:engineer|developer)\b", re.I)),
    ("backend", re.compile(r"\b(?:back[- ]?end|python|golang|go\s+engineer|java|node(?:\.js)?|api|server|"
                           r"django|fastapi|rails|typescript|rust|scala|kotlin|c\+\+|\.net)\b", re.I)),
]
_ENGINEERING_NOUN = re.compile(r"\b(?:engineer(?:ing)?|developer|programmer|swe|sde|mle|scientist|architect|"
                               r"technologist|hacker|coder|member\s+of\s+(?:the\s+)?technical\s+staff|mts)\b", re.I)
_GENERIC_SWE = re.compile(r"\b(?:software|swe|sde|member\s+of\s+(?:the\s+)?technical\s+staff|mts|founding|engineer|"
                          r"developer|programmer)\b", re.I)
# Seniority far above a ~3-year engineer (always excluded); Staff / Lead pass and are penalised in scoring.
_TOO_SENIOR = re.compile(r"\b(?:principal|distinguished|fellow|director|head\s+of|vp|vice\s+president|chief|cto|cio|"
                         r"cpo|svp|evp|partner|engineering\s+manager|manager)\b", re.I)
_NON_ENGINEERING = re.compile(
    r"\b(?:product\s+manager|project\s+manager|program\s+manager|product\s+owner|scrum\s+master|analyst|"
    r"consultant|writer|editor|copywriter|content|marketing|marketer|sales|account\s+(?:executive|manager)|"
    r"business\s+development|bdr|sdr|recruiter|recruiting|talent|sourcer|hr|people\s+(?:partner|operations)|"
    r"operations\s+(?:manager|associate|specialist)|coordinator|assistant|administrator|receptionist|accountant|"
    r"bookkeeper|finance|legal|counsel|paralegal|lawyer|attorney|designer|illustrator|animator|teacher|tutor|"
    r"instructor|trainer|annotator|labeler|labeller|rater|evaluator|transcriber|translator|nurse|physician|"
    r"driver|technician|customer\s+(?:success|support|service)|support\s+specialist|community|evangelist|"
    r"advocate|intern(?:ship)?)\b", re.I)
_AI_GIG = re.compile(r"\b(?:ai\s+(?:trainer|tutor|rater|evaluator|annotator|data\s+specialist)|data\s+(?:annotator|"
                     r"labell?er|labell?ing)|prompt\s+(?:writer|rater)|llm\s+(?:trainer|rater))\b", re.I)
_NON_SOFTWARE_ENG = re.compile(r"\b(?:civil|chemical|process|structural|manufacturing|mechanical|electrical|"
                               r"hardware|firmware|embedded|rf|network|telecom|field\s+service|quality\s+assurance|"
                               r"qa|test|validation|verification|hvac|piping|mining|petroleum|biomedical|"
                               r"construction|maintenance|production|security|ios|android|mobile|game|"
                               r"audio|optical|fpga|asic|silicon|chip|robotics\s+technician)\b", re.I)
_SOFTWARE_SIGNAL = re.compile(rf"\b(?:{_AI}|software|backend|back[- ]end|full[- ]?stack|frontend|front[- ]end|"
                              r"platform|data|cloud|python|api|web|devops|infrastructure|systems)\b", re.I)


# Internal test or placeholder postings that ATS boards sometimes expose publicly ("TEST Software Engineer").
_PLACEHOLDER = re.compile(r"^\s*(?:TEST|DUMMY|DO NOT APPLY)\b|\b(?i:do\s+not\s+apply|test\s+(?:job|posting|listing|req)|"
                          r"dummy\s+(?:job|posting|role)|placeholder\s+(?:job|role|posting))\b")


def _norm_title(title: str) -> str:
    t = fold(title)
    t = re.sub(r"\bsr\.?\b", "senior", t)
    t = re.sub(r"\bjr\.?\b", "junior", t)
    return re.sub(r"\s+", " ", t).strip()


def _kw_regex(keyword: str) -> re.Pattern[str]:
    kw = fold(keyword).strip()
    body = r"\s+".join(re.escape(w) for w in kw.split())
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


@lru_cache(maxsize=64)
def _exclusions(keywords: tuple[str, ...]) -> list[tuple[str, re.Pattern[str]]]:
    return [(k.strip(), _kw_regex(k)) for k in keywords if k and k.strip()]


@lru_cache(maxsize=64)
def _targets(titles: tuple[str, ...]) -> list[tuple[str, re.Pattern[str]]]:
    return [(t, _kw_regex(t)) for t in titles if t and t.strip()]


# function keywords that may legitimately appear as a *domain qualifier* of an engineering title
# ("Software Engineer, Finance Platform", "Backend Engineer (Marketing Tech)")
_FUNCTION_KEYWORDS = {"sales", "marketing", "finance", "legal", "hr", "customer success", "people partner",
                      "account executive", "accountant", "counsel", "recruiter", "designer", "support specialist"}


def role_family(title: str) -> str:
    t = _norm_title(title)
    for fam, rx in _FAMILY_RULES:
        if rx.search(t):
            if fam == "research" and not re.search(rf"\b{_AI}\b|research\s+engineer|applied\s+scientist|scientist", t):
                continue
            return fam
    return "other"


@lru_cache(maxsize=8192)
def _relevance(title: str, excludes: tuple[str, ...], targets: tuple[str, ...]) -> tuple[bool, str | None, str]:
    t = _norm_title(title)
    if not t:
        return False, None, "empty title"
    if _PLACEHOLDER.search(title):
        return False, role_family(title), "placeholder / test posting"
    family = role_family(title)
    core = re.split(r"\s*(?:,|\(|\s[-–—|]\s|:|\s/\s)\s*", t, maxsplit=1)[0]
    is_eng = bool(_ENGINEERING_NOUN.search(t))

    # 1. user-excluded keywords (word-boundary aware)
    for kw, rx in _exclusions(excludes):
        m = rx.search(t)
        if not m:
            continue
        kwf = fold(kw)
        if kwf in _FUNCTION_KEYWORDS and is_eng and not rx.search(core) and _ENGINEERING_NOUN.search(core):
            continue  # domain qualifier: "Software Engineer, Finance Platform"
        return False, family, f"excluded keyword '{kw}' in title"
    # 2. non-engineering roles
    m = _NON_ENGINEERING.search(core)
    if m and not (_ENGINEERING_NOUN.search(core) and m.group(0) in ("content", "community", "talent", "data")):
        if not (_ENGINEERING_NOUN.search(core) and re.search(rf"\b{_AI}\b", core)
                and m.group(0) in ("consultant", "specialist", "trainer", "instructor")):
            return False, family, f"non-engineering role ('{m.group(0)}')"
    # 3. AI data-labeling / training gigs
    if _AI_GIG.search(t):
        return False, family, "AI training/labeling gig, not an engineering role"
    # 4. seniority far above target
    m = _TOO_SENIOR.search(t)
    if m:
        return False, family, f"seniority above target ('{m.group(0)}')"
    # 5. explicit target titles from Settings
    for target, rx in _targets(targets):
        if rx.search(t):
            return True, family, f"matches target title '{target}'"
    if not is_eng:
        if re.search(rf"\b{_AI}\b", t) and re.search(r"\b(?:specialist|expert|builder|consultant)\b", t):
            return True, family if family != "other" else "applied_ai", "AI specialist title"
        return False, family, "not an engineering title"
    # 6. non-software engineering disciplines
    m = _NON_SOFTWARE_ENG.search(t)
    if m and not re.search(rf"\b{_AI}\b|\bsoftware\b|\bbackend\b|\bplatform\b|\bdata\b|\bcloud\b", t):
        return False, family, f"non-software engineering discipline ('{m.group(0)}')"
    if m and m.group(0).lower() in ("ios", "android", "mobile", "game", "embedded", "firmware", "hardware", "fpga",
                                     "asic", "qa", "test"):
        return False, family, f"specialisation outside target ('{m.group(0)}')"
    # 7. families
    if family in RELEVANT_FAMILIES:
        return True, family, f"{family.replace('_', ' ')} role"
    if family in ("frontend", "devops"):
        if re.search(rf"\b{_AI}\b", t):
            return True, family, f"{family} role with AI focus"
        return False, family, f"{family} role outside target families"
    if _GENERIC_SWE.search(t) or _SOFTWARE_SIGNAL.search(t):
        return True, "other", "general software engineering title"
    return False, "other", "engineering title outside software"


def is_relevant_title(title: str, search: SearchPrefs) -> tuple[bool, str | None, str]:
    """(relevant, role_family, reason) for a job title under the user's search preferences."""
    return _relevance(title or "", tuple(search.exclude_title_keywords), tuple(search.target_titles))
