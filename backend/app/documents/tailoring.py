"""Rules for job-specific CV tailoring that need no LLM: the tailored headline guard, roles that may be
left out for a job, and which of a job's keywords the knowledge base actually supports.

Used by the CV optimizer (to validate Claude's draft and for the deterministic fallback) and by QA.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.profile.schema import CVData, Experience

# ---------------------------------------------------------------------------- headline

MAX_HEADLINE_CHARS = 60
ROLE_NOUNS = {"engineer", "developer"}
# Seniority, levels and job families the candidate's history does not show. A tailored headline may adapt
# the job title's focus, never its level or a different profession.
FORBIDDEN_HEADLINE_WORDS = {
    "senior", "sr", "staff", "lead", "principal", "head", "chief", "director", "manager", "vp", "vice",
    "president", "founding", "distinguished", "fellow", "architect", "scientist", "researcher", "research",
    "consultant", "analyst", "intern", "expert", "specialist", "member", "technical", "ii", "iii", "iv", "v",
    "l1", "l2", "l3", "l4", "l5", "l6", "junior", "jr", "graduate", "trainee",
}
# Words a headline may use besides knowledge-base skill words: role nouns, generic fields and joiners.
HEADLINE_WORDS = {
    "engineer", "developer", "engineering", "software", "ai", "ml", "machine", "learning", "applied", "backend",
    "back-end", "back", "end", "full-stack", "fullstack", "full", "stack", "product", "platform", "llm", "llms",
    "genai", "generative", "agent", "agents", "agentic", "ai-native", "automation", "solutions", "systems",
    "system", "applications", "application", "apps", "integration", "integrations", "infrastructure",
    "python", "nlp", "search", "retrieval", "and", "&", "of", "for", "with", "in", "on", "the", "ai/ml",
    "workflows", "workflow", "tooling", "tools", "language", "models", "model", "products", "context",
}
_HEADLINE_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.'’-]*(?:/[A-Za-z0-9+#.-]+)*|&")
_LEVEL_RE = re.compile(r"^(?:[ivx]+|l?\d+|\d+)$", re.I)


def kb_term_words(cv: CVData, extra_terms: Iterable[str] = ()) -> set[str]:
    """Lower-case words the knowledge base evidences as skills/technologies (allowed in a headline)."""
    terms = [s for g in cv.skills for s in g.skills]
    for item in [*cv.experience, *cv.projects]:
        terms += list(item.tech)
        terms += [s for h in item.highlights for s in h.skills]
    terms += list(extra_terms)
    words: set[str] = set()
    for t in terms:
        for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.]*", t or ""):
            words.add(w.lower().strip("."))
    return words - FORBIDDEN_HEADLINE_WORDS


def profile_headline_terms(profile: Any) -> set[str]:
    """``kb_term_words`` for a whole profile: CV skills/tech plus technology tags of usable facts."""
    from app.documents.validation import TECH_VOCAB

    tags = [t for f in profile.facts if f.usable_in_documents for t in f.tags
            if t.lower() in TECH_VOCAB or any(c.isupper() for c in t)]
    return kb_term_words(profile.cv, tags)


def kb_titles(cv: CVData) -> list[str]:
    return [e.title for e in cv.experience] + ([cv.basics.headline] if cv.basics.headline else [])


def _tokens(text: str) -> list[str]:
    return [t.lower().strip(".,'’") for t in _HEADLINE_TOKEN_RE.findall(text or "")]


def headline_problems(headline: str, *, allowed_terms: set[str], company: str | None = None,
                      kb_titles: Iterable[str] = ()) -> list[str]:
    """Why a tailored headline is not acceptable ([] = fine). ``allowed_terms`` from ``kb_term_words``."""
    h = re.sub(r"\s+", " ", headline or "").strip()
    if not h:
        return ["empty headline"]
    problems: list[str] = []
    if len(h) > MAX_HEADLINE_CHARS:
        problems.append(f"longer than {MAX_HEADLINE_CHARS} characters")
    tokens = _tokens(h)
    if not any(t in ROLE_NOUNS for t in tokens):
        problems.append("must name an Engineer or Developer role")
    title_words = {w for t in kb_titles for w in _tokens(t)}
    forbidden = [t for t in tokens if (t in FORBIDDEN_HEADLINE_WORDS or _LEVEL_RE.match(t)) and t not in title_words]
    if forbidden:
        problems.append("implies a level or role not in the knowledge base: " + ", ".join(dict.fromkeys(forbidden)))
    allowed = HEADLINE_WORDS | allowed_terms | title_words
    unknown = [t for t in tokens if t not in allowed and t not in forbidden
               and not all(p in allowed for p in re.split(r"[-/]", t) if p)]
    if unknown:
        problems.append("not evidenced in the knowledge base: " + ", ".join(dict.fromkeys(unknown)))
    if company and len(company.strip()) >= 3 and re.search(
            rf"(?<![a-z0-9]){re.escape(company.strip().lower())}(?![a-z0-9])", h.lower()):
        problems.append("names the employer")
    if h.count("|") > 1 or h.count(",") > 1:
        problems.append("keyword list, not a title")
    return problems


def headline_from_job_title(title: str, *, allowed_terms: set[str], company: str | None = None,
                            kb_titles: Iterable[str] = ()) -> str | None:
    """Adapt a job title into a truthful headline ("Senior Software Engineer - Applied AI (Remote)" →
    "Software Engineer, Applied AI"), or None when it cannot be done honestly."""
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title or "")
    segments = [s.strip() for s in re.split(r"\s+[-–—|]\s+|:\s+|,\s*|\s+/\s+", t) if s.strip()]
    title_words = {w for kt in kb_titles for w in _tokens(kt)}
    allowed = HEADLINE_WORDS | allowed_terms | title_words

    def clean(seg: str) -> str:
        words = [w for w in seg.split() if w.lower().strip(".,") not in FORBIDDEN_HEADLINE_WORDS
                 and not _LEVEL_RE.match(w.strip(".,"))]
        return " ".join(words)

    def ok(text: str) -> bool:
        return not headline_problems(text, allowed_terms=allowed_terms, company=company, kb_titles=kb_titles)

    def word_allowed(word: str) -> bool:
        toks = _tokens(word)
        return bool(toks) and all(p in allowed for t in toks for p in re.split(r"[-/]", t) if p)

    cleaned = [clean(s) for s in segments]
    role_idx = next((i for i, s in enumerate(cleaned) if any(t in ROLE_NOUNS for t in _tokens(s))), None)
    if role_idx is None:
        return None
    role = cleaned[role_idx]
    if not ok(role):  # drop unevidenced qualifiers ("Golang Backend Engineer" → "Backend Engineer")
        role = " ".join(w for w in role.split() if word_allowed(w))
    if len(_tokens(role)) < 2 or not ok(role):
        return None
    for q in cleaned[role_idx + 1:] + cleaned[:role_idx]:
        if q and not any(t in ROLE_NOUNS for t in _tokens(q)) and ok(f"{role}, {q}"):
            return f"{role}, {q}"
    return role


# ---------------------------------------------------------------------------- roles that may be left out

_TEACHING_TITLE_RE = re.compile(r"\b(?:instructor|teacher|tutor|trainer|teaching|lecturer|educator)\b", re.I)
_VALUES_TEACHING_RE = re.compile(
    r"\b(?:teach\w*|instructor\w*|curricul\w+|workshops?|enablement|developer (?:relations|advocacy|advocates?|"
    r"education)|devrel|evangel\w+|solutions? (?:engineer\w*|architect\w*|consultant\w*)|"
    r"forward[- ]deployed|customer[- ]facing|client[- ]facing|pre-?sales|technical training|"
    r"training (?:programs?|sessions?|materials?|courses?)|train(?:ing)? (?:customers|users|partners|teams)|"
    r"edtech|e-learning|online learning|learners|educational content|public speaking|presentations? to)\b",
    re.I,
)


def _month(d: str | None) -> int | None:
    if not d or not re.match(r"^\d{4}-\d{2}", d):
        return None
    return int(d[:4]) * 12 + int(d[5:7])


def _overlaps(a: Experience, b: Experience, today: int) -> bool:
    a0, b0 = _month(a.start), _month(b.start)
    if a0 is None or b0 is None:
        return False
    a1, b1 = _month(a.end) or today, _month(b.end) or today
    return a0 <= b1 and b0 <= a1


def droppable_role_ids(cv: CVData, *, today_month: int | None = None) -> set[str]:
    """Roles that can be left out without leaving a gap: part-time/contract or teaching roles held at the
    same time as a full-time role (e.g. a part-time instructor job alongside a full-time engineering job)."""
    from datetime import date

    today = today_month or (date.today().year * 12 + date.today().month)
    out: set[str] = set()
    for e in cv.experience:
        side_role = (e.employment_type or "") in ("part_time", "contract", "freelance", "volunteer") or bool(
            _TEACHING_TITLE_RE.search(e.title or ""))
        if not side_role:
            continue
        if any(o.id != e.id and (o.employment_type or "full_time") == "full_time" and _overlaps(e, o, today)
               for o in cv.experience):
            out.add(e.id)
    return out


def job_values_teaching(job: Any) -> bool:
    """Does the job value teaching, training, enablement or customer-facing technical work?"""
    text = f"{getattr(job, 'title', '') or ''}\n{getattr(job, 'description_text', '') or ''}"
    return bool(_VALUES_TEACHING_RE.search(text))


def role_adds_value(exp: Experience, job: Any) -> bool:
    """For a droppable role: keep it only when the job values that kind of work."""
    if _TEACHING_TITLE_RE.search(exp.title or ""):
        return job_values_teaching(job)
    return False


# ---------------------------------------------------------------------------- job keywords vs knowledge base

KEYWORD_ALIASES: dict[str, list[str]] = {
    "machine learning": ["ml"],
    "llm": ["llms", "large language model", "large language models"],
    "large language models": ["llm", "llms"],
    "anthropic claude": ["claude"],
    "openai api": ["openai"],
    "kubernetes": ["k8s"],
    "vector databases": ["faiss", "chromadb", "vector store", "vector database"],
    "multi-agent systems": ["multi-agent"],
    "ai agents": ["agents", "agentic", "multi-agent"],
    "rag": ["retrieval-augmented generation", "retrieval augmented generation"],
    "javascript": ["javascript/typescript"],
    "typescript": ["javascript/typescript"],
    "node.js": ["nodejs", "node"],
    "data pipelines": ["data ingestion pipeline", "ingestion pipeline", "data processing"],
    "llm evaluation": ["model evaluation"],
    "fine-tuning": ["fine-tuned", "fine-tune", "fine tuning"],
    "workflow automation": ["ai workflow automation", "automating"],
    "embeddings": ["embedding"],
    "sql": ["mysql", "postgresql"],
}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("–", "-").replace("—", "-")).strip().lower()


def _has_phrase(phrase: str, text_lower: str) -> bool:
    p = _norm(phrase)
    if not p:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9+#])", text_lower) is not None


def keyword_supported(keyword: str, corpus_lower: str) -> bool:
    k = _norm(keyword)
    variants = {k, k + "s", *KEYWORD_ALIASES.get(k, [])}
    if k.endswith("s") and len(k) > 4:
        variants.add(k[:-1])
    return any(_has_phrase(v, corpus_lower) for v in variants if len(v) >= 2)


def job_keywords(job: Any) -> list[str]:
    """The skills the job names (required first), de-duplicated, original spelling."""
    seen: dict[str, str] = {}
    for s in [*(getattr(job, "skills_required", None) or []), *(getattr(job, "skills_nice", None) or [])]:
        s = str(s).strip()
        if s and len(s) <= 40 and s.lower() not in seen:
            seen[s.lower()] = s
    return list(seen.values())


def keyword_support(job: Any, kb_corpus: str) -> tuple[list[str], list[str]]:
    """(keywords the knowledge base supports, keywords it does not) for the job's named skills."""
    low = _norm(kb_corpus)
    supported, unsupported = [], []
    for kw in job_keywords(job):
        (supported if keyword_supported(kw, low) else unsupported).append(kw)
    return supported, unsupported


def unsupported_mentions(text: str, unsupported: Iterable[str]) -> list[str]:
    """Unsupported job keywords that appear in ``text`` (short ones like "Go" only as written)."""
    hits = []
    for kw in unsupported:
        k = kw.strip()
        if len(k) <= 3:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9+#])", text or ""):
                hits.append(kw)
        elif _has_phrase(k, _norm(text)):
            hits.append(kw)
    return hits


def keyword_coverage(text: str, supported: Iterable[str]) -> tuple[list[str], list[str]]:
    """(supported keywords present in ``text``, supported keywords missing)."""
    low = _norm(text)
    present, missing = [], []
    for kw in supported:
        (present if keyword_supported(kw, low) else missing).append(kw)
    return present, missing
