"""Anti-fabrication checks for generated text (CV bullets, summaries, letters, answers).

Everything an LLM writes about the candidate is checked against the knowledge base *by construction*:

* numbers — every number in the new text must exist (same value, same %-ness, magnitude words resolved:
  "USD 2 billion" == "USD 2B+") in the allowed source texts;
* entities — capitalised/technical terms (LangGraph, Kafka, GPT-4 …) must occur in the allowed corpus
  (for a CV bullet: that role's own bullets, tech, context and related facts — so skills can't migrate
  between roles);
* blocked terms — names from unresolved *blocking* confirmations (e.g. "Acme Labs") must never appear;
* style — buzzwords and (for bullets) first person are rejected;
* experience-length claims ("5 years") must match the knowledge base (the CV summary).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.profile.schema import ProfileData

# ---------------------------------------------------------------------------- vocabularies

BUZZWORDS = [
    "passionate", "leverage", "leveraged", "leverages", "leveraging", "cutting-edge", "cutting edge",
    "results-driven", "results driven", "spearhead", "spearheaded", "spearheading", "synergy", "synergies",
    "rockstar", "rock star", "ninja", "guru", "go-getter", "world-class", "best-in-class", "game-changer",
    "game-changing", "seamless", "seamlessly", "proven track record", "think outside the box", "self-starter",
    "detail-oriented", "team player", "thought leader", "disruptive", "revolutionize", "revolutionise",
    "revolutionary", "state-of-the-art", "next-generation", "visionary", "dynamic", "fast-paced",
    "hit the ground running", "delve", "tapestry", "unleash", "harness the power", "excited to apply",
    "i am writing to express", "perfect fit", "dream job", "hard-working", "hardworking", "go above and beyond",
    "cutting edge", "trailblazing", "groundbreaking", "unparalleled", "paradigm",
]
_BUZZ_RE = re.compile(r"(?<![\w-])(" + "|".join(re.escape(b) for b in sorted(set(BUZZWORDS), key=len, reverse=True))
                      + r")(?![\w-])", re.I)

# Lower-case technology names that are claims even when written in lower case (ambiguous English words
# such as "go", "rest", "express", "spark", "ray", "swift" are only caught when capitalised).
TECH_VOCAB = {
    "aws", "gcp", "azure", "kafka", "hadoop", "airflow", "dbt", "snowflake", "databricks", "terraform",
    "ansible", "pulumi", "kubernetes", "k8s", "docker", "helm", "jenkins", "circleci", "pytorch", "tensorflow",
    "keras", "jax", "scikit-learn", "sklearn", "pandas", "numpy", "huggingface", "vllm", "ollama", "llamaindex",
    "mlflow", "kubeflow", "redis", "mongodb", "cassandra", "elasticsearch", "opensearch", "pinecone", "weaviate",
    "qdrant", "milvus", "pgvector", "graphql", "grpc", "fastapi", "flask", "django", "golang", "rust", "java",
    "kotlin", "scala", "c++", "c#", "php", "typescript", "javascript", "react", "vue", "angular", "svelte",
    "nextjs", "next.js", "node.js", "nodejs", "celery", "rabbitmq", "postgres", "postgresql", "mysql", "sqlite",
    "bigquery", "redshift", "tableau", "salesforce", "hubspot", "zapier", "n8n", "langchain", "langgraph",
    "langsmith", "autogen", "crewai", "openai", "anthropic", "claude", "gemini", "gpt", "cuda", "triton",
    "onnx", "tensorrt", "opencv", "yolo", "linux", "websockets", "websocket", "istio", "prometheus", "grafana",
    "datadog", "sentry", "openshift", "ec2", "s3", "dynamodb", "cloudflare", "vercel", "supabase", "firebase",
    "sagemaker", "bedrock", "vertex", "faiss", "chromadb", "mcp", "rlhf", "lora", "rag",
}
GENERIC_ACRONYMS = {"ai", "ml", "api", "apis", "ui", "ux", "llm", "llms", "sql", "it", "ok", "cv", "q&a"}
COMMON_CAPITALISED = {
    "i", "the", "a", "an", "and", "or", "for", "to", "in", "on", "with", "of", "as", "at", "by", "from",
    "dear", "kind", "regards", "best", "sincerely", "thank", "thanks", "hello", "hi", "team", "hiring",
    "manager", "mr", "ms", "dr", "yes", "no", "monday", "tuesday", "wednesday", "thursday", "friday",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "english", "urdu", "present", "re", "ps", "p.s",
}
WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10}

_FIRST_PERSON_RE = re.compile(r"(?:\bI\b|\b(?:me|my|mine|we|our|us)\b)", re.I)
_FIRST_PERSON_STRICT_RE = re.compile(r"\bI\b|\b(?:me|my|mine|we|our)\b", re.I)

# ---------------------------------------------------------------------------- numbers

_NUM_RE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*(%|percent\b|per cent\b|billion\b|million\b|thousand\b|bn\b|[kKmMbB](?![A-Za-z])))?"
)
_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}


@dataclass(frozen=True)
class Num:
    raw: str
    value: float
    percent: bool


def numbers_in(text: str) -> list[Num]:
    out: list[Num] = []
    for m in _NUM_RE.finditer(text or ""):
        raw_val, unit = m.group(1), (m.group(2) or "").lower()
        try:
            value = float(raw_val.replace(",", ""))
        except ValueError:  # pragma: no cover
            continue
        pct = unit in ("%", "percent", "per cent")
        if not pct and unit in _MULT:
            value *= _MULT[unit]
        out.append(Num(raw=m.group(0).strip(), value=round(value, 6), percent=pct))
    return out


def _is_year(n: Num) -> bool:
    return not n.percent and n.value.is_integer() and 1950 <= n.value <= 2100 and "," not in n.raw


def unsupported_numbers(text: str, sources: list[str], *, allowed_years: set[int] | None = None) -> list[str]:
    """Numbers in ``text`` that do not occur (same value / %-ness) in any of ``sources``."""
    src = [n for s in sources for n in numbers_in(s)]
    values = {n.value for n in src}
    pct_values = {n.value for n in src if n.percent}
    bad: list[str] = []
    for n in numbers_in(text):
        if n.percent:
            if n.value in pct_values:
                continue
        elif n.value in values:
            continue
        if _is_year(n) and (allowed_years is None or int(n.value) in allowed_years):
            continue
        bad.append(n.raw)
    return bad


# ---------------------------------------------------------------------------- entities

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#&.]*(?:[-/][A-Za-z0-9+#&.]+)*")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("–", "-").replace("—", "-").replace("’", "'")).strip().lower()


def _in_corpus(token: str, corpus_lower: str) -> bool:
    t = token.lower().strip(".")
    if not t:
        return True
    return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", corpus_lower) is not None


def _sentence_initial(text: str, start: int) -> bool:
    before = text[:start].rstrip(" \t\"'“‘(")
    return not before or before[-1] in ".!?:;\n•-–—)"


def unknown_entities(text: str, corpus: str) -> list[str]:
    """Technical terms / proper nouns in ``text`` that do not occur in ``corpus``."""
    corpus_lower = _norm(corpus)
    bad: list[str] = []
    for m in _TOKEN_RE.finditer(text or ""):
        if m.start() > 0 and text[m.start() - 1].isdigit():
            continue  # unit suffix of a number ("189B+", "3K", "40MB/s") — checked as a number
        whole = m.group(0).rstrip(".")
        parts = re.split(r"[-/]", whole) if not _in_corpus(whole, corpus_lower) else []
        for part in parts:
            part = part.strip(".&")
            if not part or part.isdigit():
                continue
            low = part.lower()
            if low in GENERIC_ACRONYMS or low in COMMON_CAPITALISED:
                continue
            has_inner_upper = any(c.isupper() for c in part[1:])
            has_digit = any(c.isdigit() for c in part)
            capitalised = part[0].isupper()
            initial = _sentence_initial(text, m.start()) and part == whole.split("-")[0].split("/")[0]
            entity_like = (
                has_inner_upper or has_digit or low in TECH_VOCAB or (capitalised and not initial)
            )
            if entity_like and not _in_corpus(part, corpus_lower):
                bad.append(part)
    seen: set[str] = set()
    return [b for b in bad if not (b.lower() in seen or seen.add(b.lower()))]


# ---------------------------------------------------------------------------- knowledge-base context


def _corpus_parts_for_profile(profile: ProfileData) -> list[str]:
    cv = profile.cv
    b = cv.basics
    parts = [b.name, b.headline, b.city, b.country, cv.summary, *(link.label for link in b.links)]
    for g in cv.skills:
        parts += [g.name, *g.skills]
    for e in cv.experience:
        parts += [e.company, *e.company_aliases, e.title, e.location, e.context, *e.tech]
        for h in e.highlights:
            parts += [h.text, *h.skills]
    for p in cv.projects:
        parts += [p.name, p.context, *p.tech]
        for h in p.highlights:
            parts += [h.text, *h.skills]
    for ed in cv.education:
        parts += [ed.institution, ed.degree, ed.location, ed.gpa or "", *ed.honors, *(h.text for h in ed.highlights)]
    for c in cv.certifications:
        parts += [c.name, c.issuer]
    for f in profile.facts:
        if f.usable_in_documents:
            parts += [f.text, *f.tags]
    for a in profile.answer_bank:
        parts.append(a.answer)
    d = profile.application_defaults
    parts += [d.current_city, d.current_country]
    return [p for p in parts if p]


@dataclass
class KBContext:
    profile: ProfileData
    corpus: str
    allowed_years: set[int]
    experience_years: set[int]
    blocked_terms: set[str]
    item_corpus: dict[str, str] = field(default_factory=dict)  # experience/project/education id -> corpus
    highlight_parent: dict[str, str] = field(default_factory=dict)  # highlight id -> item id
    highlight_text: dict[str, str] = field(default_factory=dict)

    def corpus_for(self, item_id: str) -> str:
        return self.item_corpus.get(item_id, "")


def build_kb_context(profile: ProfileData) -> KBContext:
    cv = profile.cv
    corpus = "\n".join(_corpus_parts_for_profile(profile))
    years: set[int] = set()
    for e in cv.experience:
        years.update(int(d[:4]) for d in (e.start, e.end) if d and d[:4].isdigit())
    for ed in cv.education:
        years.update(int(d[:4]) for d in (ed.start, ed.end) if d and d[:4].isdigit())
    for c in cv.certifications:
        if c.date[:4].isdigit():
            years.add(int(c.date[:4]))
    exp_years = {int(m.group(1)) for m in re.finditer(r"(\d+)\s*\+?\s*years?", cv.summary)}
    ctx = KBContext(profile=profile, corpus=corpus, allowed_years=years, experience_years=exp_years or {3},
                    blocked_terms=set())
    facts_by_item: dict[str, list[str]] = {}
    for f in profile.facts:
        if f.usable_in_documents and f.relates_to:
            facts_by_item.setdefault(f.relates_to, []).extend([f.text, *f.tags])
    base = [cv.basics.name, "AI", "LLM"]
    for e in cv.experience:
        parts = [e.company, *e.company_aliases, e.title, e.location, e.context, *e.tech]
        for h in e.highlights:
            parts += [h.text, *h.skills]
            ctx.highlight_parent[h.id] = e.id
            ctx.highlight_text[h.id] = h.text
        ctx.item_corpus[e.id] = "\n".join([*base, *parts, *facts_by_item.get(e.id, [])])
    for p in cv.projects:
        parts = [p.name, p.context, *p.tech]
        for h in p.highlights:
            parts += [h.text, *h.skills]
            ctx.highlight_parent[h.id] = p.id
            ctx.highlight_text[h.id] = h.text
        ctx.item_corpus[p.id] = "\n".join([*base, *parts, *facts_by_item.get(p.id, [])])
    for ed in cv.education:
        parts = [ed.institution, ed.degree, ed.location, *ed.honors]
        for h in ed.highlights:
            parts += [h.text, *h.skills]
            ctx.highlight_parent[h.id] = ed.id
            ctx.highlight_text[h.id] = h.text
        ctx.item_corpus[ed.id] = "\n".join([*base, *parts, *facts_by_item.get(ed.id, [])])
    ctx.blocked_terms = blocked_terms(profile, corpus)
    return ctx


def blocked_terms(profile: ProfileData, corpus: str | None = None) -> set[str]:
    """Proper nouns mentioned only in unresolved *blocking* confirmations (e.g. 'Acme Labs')."""
    corpus_lower = _norm(corpus if corpus is not None else "\n".join(_corpus_parts_for_profile(profile)))
    terms: set[str] = set()
    for c in profile.confirmations:
        if not c.blocking or c.answer:
            continue
        text = c.question
        for m in re.finditer(r"[A-Z][A-Za-z0-9&.]{2,}", text):
            word = m.group(0).rstrip(".")
            low = word.lower()
            if _sentence_initial(text, m.start()) or low in COMMON_CAPITALISED or low in GENERIC_ACRONYMS:
                continue
            if not _in_corpus(word, corpus_lower):
                terms.add(word)
    return terms


# ---------------------------------------------------------------------------- composite checks


@dataclass
class Issue:
    code: str  # unverified_number | unknown_entity | blocked_term | buzzword | first_person | years_claim | length
    detail: str

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}"


def find_buzzwords(text: str) -> list[str]:
    return sorted({m.group(1).lower() for m in _BUZZ_RE.finditer(text or "")})


def find_blocked(text: str, terms: set[str]) -> list[str]:
    low = _norm(text)
    return sorted(t for t in terms if _in_corpus(t, low))


def years_claims(text: str) -> list[int]:
    out = []
    for m in re.finditer(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*\+?\s*(?:years?|yrs?)\b",
                         text or "", re.I):
        g = m.group(1).lower()
        out.append(int(g) if g.isdigit() else WORD_NUMBERS[g])
    return out


def check_text(
    text: str,
    kb: KBContext,
    *,
    number_sources: list[str],
    entity_corpus: str,
    allow_first_person: bool = True,
    check_buzzwords: bool = True,
) -> list[Issue]:
    issues: list[Issue] = []
    for raw in unsupported_numbers(text, number_sources, allowed_years=kb.allowed_years):
        issues.append(Issue("unverified_number", raw))
    for term in unknown_entities(text, entity_corpus):
        issues.append(Issue("unknown_entity", term))
    for term in find_blocked(text, kb.blocked_terms):
        issues.append(Issue("blocked_term", term))
    if check_buzzwords:
        for b in find_buzzwords(text):
            issues.append(Issue("buzzword", b))
    if not allow_first_person and _FIRST_PERSON_STRICT_RE.search(text or ""):
        issues.append(Issue("first_person", "first person in a CV line"))
    for n in years_claims(text):
        if n not in kb.experience_years:
            issues.append(Issue("years_claim", f"{n} years (knowledge base says {sorted(kb.experience_years)[0]}+)"))
    return issues


def normalise_metric(s: str) -> str:
    return _norm(s).replace(" ", "")


def contains_metric(text: str, metric: str) -> bool:
    return normalise_metric(metric) in normalise_metric(text)


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])", (text or "").strip())
    return [p for p in parts if p.strip()]


def strip_bad_sentences(text: str, kb: KBContext, *, number_sources: list[str], entity_corpus: str | None = None
                        ) -> tuple[str, list[str]]:
    """Remove sentences that carry fabrication risks (numbers/blocked terms/years; entities if a corpus
    is given). Returns (clean text, removed sentences)."""
    kept, removed = [], []
    for sentence in split_sentences(text):
        issues = check_text(sentence, kb, number_sources=number_sources,
                            entity_corpus=entity_corpus if entity_corpus is not None else sentence,
                            check_buzzwords=False)
        hard = [i for i in issues if i.code in ("unverified_number", "blocked_term", "years_claim", "unknown_entity")]
        (removed if hard else kept).append(sentence)
    return " ".join(kept), removed
