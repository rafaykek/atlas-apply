"""Quality Assurance agent: catches fabrication, unsafe answers and low-quality text before anything
reaches the user's Approval Center.

Public, synchronous API (other agents call these directly — keep the names):

    qa_document(db, document, profile, *, llm=None) -> QAReport
    qa_outreach(db, msg, profile, *, llm=None) -> QAReport
    qa_application(db, app, profile, *, llm=None) -> QAReport

``QAReport = {"status": "passed"|"warnings"|"failed", "issues": [{severity, message, location?}],
"checked_at": iso, "counts": {...}, ...}``. Each function also sets ``qa_status``/``qa_report`` on the row
and flushes when the row belongs to ``db`` (the caller's session commits). Any ``error`` ⇒ failed, any
``warning`` ⇒ warnings.

All checks are deterministic. Passing ``llm`` (an ``app.llm.client.LLM``) adds Claude's claim-by-claim
fact-check against the knowledge base for documents/outreach; its unsupported claims become errors. With
SQLite, call with ``llm`` before writing anything in ``db`` (single writer: the LLM cost ledger writes in
its own session).

Tasks: ``qa.document`` {document_id}, ``qa.outreach`` {outreach_id}, ``qa.application`` {application_id}.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel
from rapidfuzz import fuzz
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.agents.prompts.qa import FACT_CHECK_INSTRUCTIONS
from app.core.untrusted import wrap
from app.documents.tailoring import headline_problems, kb_titles, profile_headline_terms
from app.models import (
    Application,
    ApplicationStatus,
    Channel,
    Company,
    CompanyResearch,
    Contact,
    ContactStatus,
    CRMStage,
    Document,
    DocumentKind,
    DocumentStatus,
    Job,
    OutreachKind,
    OutreachMessage,
    QAStatus,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import PermanentError
from app.orchestrator.registry import task
from app.profile.schema import Experience, ProfileData
from app.profile.service import FactIndex, build_fact_index, get_profile, unverified_numbers

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

# ---------------------------------------------------------------------------------------------------
# Issue collection + report
# ---------------------------------------------------------------------------------------------------


class Issues:
    """Ordered, de-duplicated list of QA issues."""

    def __init__(self) -> None:
        self._items: list[dict[str, str]] = []
        self._seen: set[tuple[str, str, str | None]] = set()

    def add(self, severity: str, message: str, location: str | None = None) -> None:
        key = (severity, message, location)
        if key in self._seen:
            return
        self._seen.add(key)
        item = {"severity": severity, "message": message}
        if location:
            item["location"] = location
        self._items.append(item)

    def error(self, message: str, location: str | None = None) -> None:
        self.add("error", message, location)

    def warning(self, message: str, location: str | None = None) -> None:
        self.add("warning", message, location)

    def info(self, message: str, location: str | None = None) -> None:
        self.add("info", message, location)

    def count(self, severity: str) -> int:
        return sum(1 for i in self._items if i["severity"] == severity)

    def sorted(self) -> list[dict[str, str]]:
        return sorted(self._items, key=lambda i: SEVERITY_ORDER.get(i["severity"], 9))


def build_report(issues: Issues, **extra: Any) -> dict[str, Any]:
    items = issues.sorted()
    counts = {s: sum(1 for i in items if i["severity"] == s) for s in SEVERITY_ORDER}
    if counts["error"]:
        status = QAStatus.FAILED.value
    elif counts["warning"]:
        status = QAStatus.WARNINGS.value
    else:
        status = QAStatus.PASSED.value
    return {
        "status": status,
        "issues": items,
        "checked_at": datetime.now(UTC).isoformat(),
        "counts": counts,
        **extra,
    }


def _persist(db: Session, row: Any, report: dict[str, Any]) -> None:
    row.qa_status = report["status"]
    row.qa_report = report  # reassign: JSON columns are not mutation-tracked
    state = sa_inspect(row)
    if state.session is db:
        db.flush()


def error_messages(report: dict[str, Any], limit: int = 20) -> list[str]:
    """Error/warning lines of a report, formatted for feeding back into a regeneration prompt."""
    out = []
    for i in report.get("issues") or []:
        if i.get("severity") in ("error", "warning"):
            loc = f" ({i['location']})" if i.get("location") else ""
            out.append(f"[{i['severity']}] {i['message']}{loc}")
    return out[:limit]


# ---------------------------------------------------------------------------------------------------
# Knowledge-base view
# ---------------------------------------------------------------------------------------------------

_LEGAL_SUFFIX_RE = re.compile(r"\b(inc|ltd|llc|gmbh|plc|corp|co|limited|pvt|private|bv|ag|sa|srl|oy|ab)\.?$")
_SENIORITY_WORDS = {
    "senior", "sr", "lead", "principal", "staff", "head", "chief", "founding", "director", "vp", "vice",
    "manager", "distinguished", "president",
}
_STOP_CAPS = {
    "i", "the", "a", "an", "this", "that", "these", "those", "your", "you", "my", "we", "our", "if", "was",
    "were", "is", "are", "which", "what", "when", "where", "why", "how", "please", "used", "cv", "and",
    "or", "but", "so", "it", "its", "he", "she", "they", "their", "also", "only", "not", "no", "yes", "as",
    "for", "of", "in", "on", "at", "to", "by", "with", "from", "does", "do", "did", "can", "could", "would",
    "should", "will", "has", "have", "had", "be", "been", "being", "brief", "job", "title", "start", "end",
    "dates", "employment", "type", "government", "project", "projects", "including", "satellite",
    "dashboard", "employer", "entry", "give", "e.g", "eg", "uk", "us", "usd", "eur", "gbp", "cad",
}
_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "at", "for", "with", "by", "from", "as",
    "is", "are", "was", "were", "be", "been", "being", "it", "its", "this", "that", "these", "those", "i",
    "my", "me", "we", "our", "you", "your", "they", "their", "he", "she", "his", "her", "them", "us", "so",
    "if", "than", "then", "there", "here", "about", "into", "over", "under", "up", "down", "out", "not",
    "no", "do", "does", "did", "have", "has", "had", "will", "would", "can", "could", "should", "may",
    "might", "just", "also", "very", "more", "most", "some", "any", "all", "each", "which", "who", "what",
    "when", "where", "how", "why", "i'm", "i've", "i'd", "it's", "you're", "we're", "that's",
}
_SKILL_SYNONYMS = {
    "js": "javascript", "ts": "typescript", "k8s": "kubernetes", "llms": "llm", "llm": "llm",
    "genai": "generative ai", "mcp": "model context protocol", "postgres": "postgresql",
    "gpt": "openai", "chatgpt": "openai", "openai api": "openai", "anthropic": "claude",
    "azure functions": "azure", "function apps": "azure", "vit": "vision transformers",
    "nodejs": "node.js", "node": "node.js", "reactjs": "react", "react.js": "react", "ci cd": "ci/cd",
    "cicd": "ci/cd", "multi-agent systems": "multi-agent architectures", "agents": "agentic ai systems",
    "ai agents": "agentic ai systems", "retrieval-augmented generation": "rag",
    "retrieval augmented generation": "rag", "vector databases": "faiss", "embeddings": "rag",
}
# Commonly claimed technologies — mentions of these in candidate-voice text must exist in the KB.
_CURATED_TECH = [
    "AWS", "Amazon Web Services", "SageMaker", "AWS Lambda", "EC2", "Terraform", "Ansible", "Pulumi", "Helm",
    "Kafka", "RabbitMQ", "PySpark", "Apache Spark", "Hadoop", "Airflow", "Dagster", "Prefect", "dbt",
    "Snowflake", "BigQuery", "Redshift", "Databricks", "MLflow", "Kubeflow", "PyTorch", "TensorFlow", "Keras",
    "JAX", "scikit-learn", "XGBoost", "Hugging Face", "LlamaIndex", "DSPy", "CrewAI", "AutoGen",
    "Semantic Kernel", "Pinecone", "Weaviate", "Qdrant", "Milvus", "pgvector", "Redis", "MongoDB", "Cassandra",
    "DynamoDB", "Elasticsearch", "OpenSearch", "Neo4j", "GraphQL", "gRPC", "Django", "Flask", "NestJS",
    "Next.js", "Vue", "Angular", "Svelte", "Java", "Kotlin", "Scala", "Golang", "Rust", "C++", "C#", ".NET",
    "Ruby on Rails", "PHP", "Laravel", "Flutter", "React Native", "CUDA", "Triton", "vLLM", "TensorRT",
    "ONNX", "Grafana", "Prometheus", "Datadog", "Jenkins", "GitLab CI", "CircleCI", "Argo CD", "Supabase",
    "Firebase", "Salesforce", "Tableau", "Power BI", "Snowpark", "Vertex AI", "Bedrock",
]
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _norm_org(name: str | None) -> str:
    if not name:
        return ""
    s = name.lower().replace("’", "'")
    s = re.sub(r"'s\b", "", s)
    s = re.sub(r"[^a-z0-9.+&]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = re.sub(r"^the\s+", "", s)
    s = _LEGAL_SUFFIX_RE.sub("", s).strip(" .")
    return s


def _norm_text(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace("’", "'").replace("–", "-").replace("—", "-")).strip()


def _norm_skill(s: str) -> str:
    n = re.sub(r"\s+", " ", s.lower().strip().strip(".,;:"))
    n = re.sub(r"\s*\(.*?\)\s*", " ", n).strip() or n
    return _SKILL_SYNONYMS.get(n, n)


def _norm_url(url: str | None) -> str:
    if not url:
        return ""
    url = url.strip().strip(".,;)>]\"'")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "https://" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url.lower()
    host = parts.netloc.lower().removeprefix("www.")
    path = re.sub(r"/+$", "", parts.path)
    query = "&".join(
        q for q in parts.query.split("&") if q and not q.lower().startswith(("utm_", "ref=", "source=", "src="))
    )
    return f"{host}{path}" + (f"?{query}" if query else "")


def _norm_month(value: str | None) -> str | None:
    """'2025-07', '07/2025', 'Jul 2025', 'July 2025' → '2025-07'. Present/None → None."""
    if value is None:
        return None
    v = str(value).strip().lower()
    if not v or v in {"present", "current", "now", "ongoing", "today"}:
        return None
    m = re.match(r"^(\d{4})[-/.](\d{1,2})", v)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.match(r"^(\d{1,2})[-/.](\d{4})$", v)
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    m = re.match(r"^([a-z]{3})[a-z]*\.?\s+(\d{4})$", v)
    if m and m.group(1) in _MONTHS:
        return f"{m.group(2)}-{_MONTHS[m.group(1)]:02d}"
    m = re.match(r"^(\d{4})$", v)
    if m:
        return m.group(1)
    return v


def _digits(s: str | None) -> str:
    return re.sub(r"\D", "", s or "")


@dataclass
class KBView:
    profile: ProfileData
    index: FactIndex
    corpus: str  # lower-cased text corpus
    employers: dict[str, Experience]  # normalised name/alias → experience
    canonical_employers: set[str]
    known_orgs: set[str]
    titles: list[str]
    years: set[str]
    skills: set[str]
    degree_text: str
    degree_fields: list[str]
    institutions: list[str]
    honors: list[str]
    cert_keywords: list[str]
    cert_names: list[str]
    email: str
    phone_digits: str
    link_urls: set[str]
    handles: dict[str, str]
    experience_years: float
    experience_years_soft: float
    blocked_terms: list[tuple[str, str]] = field(default_factory=list)  # (term, confirmation question)
    soft_terms: list[tuple[str, str]] = field(default_factory=list)
    work_auth_known: bool = False
    availability_known: bool = False
    salary_known: bool = False


def _confirmation_terms(question: str, corpus: str, extra_known: set[str]) -> list[str]:
    """Proper nouns in a confirmation question that the KB doesn't contain (e.g. 'Acme Labs')."""
    terms: list[str] = []
    for sentence in re.split(r"(?<=[.?!])\s+|\(", question):
        words = re.findall(r"[A-Za-z][\w.&-]*", sentence)
        for i, w in enumerate(words):
            if i == 0 or not w[0].isupper() or len(w) < 4:
                continue
            lw = w.lower().strip(".")
            if lw in _STOP_CAPS or lw in extra_known:
                continue
            if re.search(rf"\b{re.escape(lw)}\b", corpus):
                continue
            if w not in terms:
                terms.append(w)
    return terms


def kb_view(profile: ProfileData) -> KBView:
    idx = build_fact_index(profile)
    cv = profile.cv
    corpus = idx.text_corpus.lower()
    employers: dict[str, Experience] = {}
    canonical: set[str] = set()
    titles: list[str] = [cv.basics.headline] if cv.basics.headline else []
    years: set[str] = set()
    for e in cv.experience:
        canonical.add(_norm_org(e.company))
        for name in [e.company, *e.company_aliases]:
            employers[_norm_org(name)] = e
        titles.append(e.title)
        for d in (e.start, e.end):
            if d:
                years.add(d[:4])
    known = set(employers)
    institutions: list[str] = []
    honors: list[str] = []
    degree_fields: list[str] = []
    degree_texts: list[str] = []
    for ed in cv.education:
        institutions.append(ed.institution)
        known.add(_norm_org(ed.institution))
        for inner in re.findall(r"\(([^)]+)\)", ed.institution):
            known.add(_norm_org(inner))
            known.update(_norm_org(p) for p in re.split(r"[-/]", inner) if len(p) >= 3)
        outer = re.sub(r"\(.*?\)", "", ed.institution).strip()
        if outer:
            known.add(_norm_org(outer))
        honors.extend(ed.honors)
        degree_texts.append(ed.degree)
        m = re.search(r".*\b(?:in|of)\s+([A-Za-z &/-]+)$", ed.degree)  # last "in/of": "B.Sc. of Science in AI"
        if m:
            degree_fields.append(m.group(1).strip().lower())
        for d in (ed.start, ed.end):
            if d:
                years.add(d[:4])
    for p in cv.projects:
        known.add(_norm_org(p.name))
        known.add(_norm_org(re.split(r"\s[–—-]\s", p.name)[0]))
        if p.context:
            known.add(_norm_org(p.context))
    cert_keywords = ["model context protocol", "mcp"]
    for c in cv.certifications:
        known.add(_norm_org(c.issuer))
        cert_keywords.append(c.name.lower())
        cert_keywords.append(c.issuer.lower())
        if c.date:
            years.add(c.date[:4])
    # Organisations/products the KB itself names (e.g. "YC-backed", tools in the skills list).
    for m in re.finditer(r"\b([A-Z][\w.&-]{2,})", idx.text_corpus):
        known.add(_norm_org(m.group(1)))
    skills = {_norm_skill(s) for s in idx.skills}
    for f in profile.facts:
        if f.usable_in_documents:
            skills.update(_norm_skill(t) for t in f.tags)
    basics = cv.basics
    link_urls = {_norm_url(link.url) for link in basics.links}
    link_urls.update(_norm_url(p.url) for p in cv.projects if p.url)
    link_urls.update(_norm_url(c.url) for c in cv.certifications if c.url)
    handles: dict[str, str] = {}
    for link in basics.links:
        nu = _norm_url(link.url)
        for site in ("linkedin.com/in/", "github.com/"):
            if nu.startswith(site):
                handles[site.split(".")[0]] = nu[len(site):].split("/")[0].lower()
    exp_years = 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*years", cv.summary)
    if m:
        exp_years = float(m.group(1))
    soft = exp_years
    statement = str(profile.positioning.get("experience_years_statement", ""))
    m2 = re.findall(r"(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*years", statement)
    if m2:
        soft = max(soft, *(float(b) for _, b in m2))
    defaults = profile.application_defaults
    bank_keys = " ".join(a.key.lower() for a in profile.answer_bank)
    basics_known = {_norm_org(x) for x in (basics.city, basics.country, defaults.current_city, defaults.current_country) if x}
    view = KBView(
        profile=profile,
        index=idx,
        corpus=corpus,
        employers=employers,
        canonical_employers=canonical,
        known_orgs={k for k in known if k},
        titles=[t for t in titles if t],
        years=years,
        skills=skills,
        degree_text=" | ".join(degree_texts).lower(),
        degree_fields=degree_fields,
        institutions=institutions,
        honors=honors,
        cert_keywords=cert_keywords,
        cert_names=[c.name for c in cv.certifications],
        email=(basics.email or "").lower(),
        phone_digits=_digits(basics.phone),
        link_urls={u for u in link_urls if u},
        handles=handles,
        experience_years=exp_years,
        experience_years_soft=soft,
        work_auth_known=bool(defaults.work_authorizations) or bool(defaults.citizenships)
        or "work_authorization" in bank_keys or "citizenship" in bank_keys,
        availability_known=bool(defaults.notice_period or defaults.earliest_start_date)
        or "notice" in bank_keys or "start_date" in bank_keys,
        salary_known=bool(defaults.salary_expectation_notes) or "salary" in bank_keys,
    )
    stop_known = basics_known | {_norm_org(x) for x in defaults.relocation_countries}
    canonical_names = {e.company.lower() for e in cv.experience} | {e.title.lower() for e in cv.experience}
    for c in profile.confirmations:
        if c.answer:
            continue
        if c.blocking:
            for term in _confirmation_terms(c.question, corpus, stop_known):
                view.blocked_terms.append((term, c.question))
        else:
            for quoted in re.findall(r"'([^']{3,40})'", c.question):
                if quoted.lower() not in canonical_names:
                    view.soft_terms.append((quoted, c.question))
    return view


def _org_known(name: str, kb: KBView, extra: set[str]) -> bool:
    n = _norm_org(name)
    if not n or len(n) < 2:
        return True
    pool = kb.known_orgs | extra
    if n in pool:
        return True
    for k in pool:
        if len(k) >= 4 and len(n) >= 4 and (k in n or n in k):
            return True
    if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", kb.corpus):
        return True
    return any(fuzz.ratio(n, k) >= 88 for k in pool if k)


def _skill_known(skill: str, kb: KBView) -> bool:
    n = _norm_skill(skill)
    if not n or n in kb.skills:
        return True
    candidates = {n, n.rstrip("s"), _SKILL_SYNONYMS.get(n.rstrip("s"), n)}
    for c in candidates:
        if c in kb.skills:
            return True
        if len(c) >= 2 and re.search(rf"(?<![\w]){re.escape(c)}(?![\w])", kb.corpus):
            return True
    parts = [p.strip() for p in re.split(r"/|,|&|\band\b", n) if p.strip()]
    if len(parts) > 1 and all(_skill_known(p, kb) for p in parts):
        return True
    for k in kb.skills:
        if len(k) >= 4 and len(n) >= 4 and (k in n.split("/") or fuzz.ratio(n, k) >= 90):
            return True
        if "/" in k and n in k.split("/"):
            return True
    return False


# ---------------------------------------------------------------------------------------------------
# Text heuristics
# ---------------------------------------------------------------------------------------------------

_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+")
_FIRST_PERSON_RE = re.compile(r"\b(?:I|I'm|I’m|I've|I’ve|I'd|I’d|I'll|my|me|mine)\b")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’+#./-]*")

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>()\"']+|\b(?:[a-z0-9-]+\.)*(?:linkedin\.com|github\.com)/[^\s<>()\"']+",
    re.I,
)
_PHONE_RE = re.compile(r"(?<![\w/.])\+?\(?\d[\d\s().-]{7,}\d(?![\w/])")
_DATE_TOKEN_RE = re.compile(
    r"\b(?:\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?|\d{1,2}[-/.]\d{4}|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4})\b",
    re.I,
)
_IDENT_RE = re.compile(r"\b[A-Za-z]+[-_]?\d[\w.]*\b")  # GPT-4o, H100, EC2, ES2022, Llama-3
_YEAR_RE = re.compile(r"\b(19[5-9]\d|20\d{2})\b")
_NUM_TOKEN_RE = re.compile(r"\d[\d,.]*\s*(?:%|\+|k|K|x|X|MB/s|dB|LOC|seconds|ms)?")

_PLACEHOLDER_GENERIC_RE = re.compile(r"\[[^\]\n]{1,40}\](?!\()")
_PLACEHOLDER_KEYWORD_RE = re.compile(
    r"\[[^\]\n]{0,30}(?:company|name|role|title|position|recipient|hiring manager|insert|your |link|date|"
    r"city|country|xx|tbd|todo|placeholder)[^\]\n]{0,30}\](?!\()",
    re.I,
)
_PLACEHOLDER_PATTERNS = [
    (re.compile(r"\{\{?\s*[A-Za-z_][\w .-]{0,30}\}?\}"), "template variable"),
    (re.compile(r"<\s*(?:name|company|role|title|first[_ ]?name|recipient|position|insert[^>]{0,20})\s*>", re.I),
     "angle-bracket placeholder"),
    (re.compile(r"\blorem\b(?:\s+ipsum)?", re.I), "Lorem ipsum filler"),
    (re.compile(r"\b(?:TODO|TBD|FIXME|TKTK)\b|\bXXX+\b"), "unfinished marker"),
    (re.compile(r"\bINSERT\s+[A-Z]{2,}|\[\s*\.\.\.\s*\]"), "unfinished marker"),
]

SLOP_PHRASES: list[tuple[str, str]] = [
    (r"\bI(?:'m|’m| am) writing to express my (?:strong |keen |sincere |great )?interest\b",
     "I am writing to express my interest"),
    (r"\bI hope (?:this|my) (?:e-?mail|message|note) finds you well\b", "I hope this email finds you well"),
    (r"\bto whom it may concern\b", "To whom it may concern"),
    (r"\bdear (?:sir or madam|sir/madam|sir|madam)\b", "Dear Sir/Madam"),
    (r"\bpassion(?:ate|ately)?\b", "passionate"),
    (r"\bleverag(?:e|es|ed|ing)\b", "leverage"),
    (r"\bsynerg(?:y|ies|istic)\b", "synergy"),
    (r"\bcutting[- ]edge\b", "cutting-edge"),
    (r"\bdynamic\b(?!\s+(?:programming|routing|batching|graphs?|typing|pricing|dispatch|workflows?|allocation|"
     r"memory|loading|scaling|range|content|forms?|imports?|linking|analysis|tools?|prompts?|context|"
     r"agents?|planning|retrieval))", "dynamic"),
    (r"\bfast[- ]paced\b", "fast-paced"),
    (r"\bresults?[- ]driven\b", "results-driven"),
    (r"\brock ?stars?\b", "rockstar"),
    (r"\bninjas?\b", "ninja"),
    (r"\bdelv(?:e|es|ed|ing)\b", "delve"),
    (r"\bgame[- ]?chang(?:er|ers|ing)\b", "game-changer"),
    (r"\bthrilled to\b", "thrilled to"),
    (r"\besteemed\b", "esteemed"),
    (r"\bexcited to apply\b", "excited to apply"),
    (r"\bperfect (?:fit|match|candidate)\b", "perfect fit"),
    (r"\bworld[- ]class\b", "world-class"),
    (r"\bproven track record\b", "proven track record"),
    (r"\bteam player\b", "team player"),
    (r"\bgo[- ]getter\b", "go-getter"),
    (r"\bthink outside the box\b", "think outside the box"),
    (r"\bhit the ground running\b", "hit the ground running"),
    (r"\bwealth of (?:experience|knowledge)\b", "wealth of experience"),
    (r"\bunparalleled\b", "unparalleled"),
    (r"\bseamless(?:ly)?\b", "seamless"),
    (r"\brevolutioni[sz](?:e|es|ed|ing)\b", "revolutionize"),
    (r"\bgroundbreaking\b", "groundbreaking"),
    (r"\btapestry\b", "tapestry"),
    (r"\btestament to\b", "testament to"),
    (r"\bin today'?s (?:fast-paced|digital|ever-changing|rapidly evolving)\b", "in today's ... world"),
    (r"\bever[- ]evolving\b", "ever-evolving"),
    (r"\b(?:huge|big) fan\b", "huge fan"),
    (r"\bjust (?:circling|checking) (?:back|in)\b|\bjust bumping\b|\bbumping this\b|\btouching base\b",
     "follow-up cliché"),
    (r"\bI would love the opportunity\b", "I would love the opportunity"),
    (r"\bunique opportunity\b", "unique opportunity"),
    (r"\bplethora\b", "plethora"),
    (r"\butili[sz](?:e|es|ed|ing|ation)\b", "utilize"),
    (r"\bdeeply (?:passionate|committed|excited)\b", "deeply passionate"),
]
_SLOP_RES = [(re.compile(p, re.I), label) for p, label in SLOP_PHRASES]
_GENERIC_OPENER_LABELS = {
    "I am writing to express my interest", "I hope this email finds you well", "To whom it may concern",
    "Dear Sir/Madam",
}

_ORG_PATTERN = r"(?P<org>[A-Z0-9][\w&.\-]*(?:\s+(?:[A-Z0-9][\w&.\-]*|&)){0,3})"
_EMPLOYMENT_RES = [
    re.compile(r"(?i:\b(?:worked|working|work|interned|interning|employed|consulted|consulting|freelanced)"
               r"(?:\s+as\s+an?\s+[\w ,/&-]{2,50}?)?\s+(?:at|for|with|by))\s+" + _ORG_PATTERN),
    re.compile(r"(?i:\b(?:joined|joining))\s+" + _ORG_PATTERN),
    re.compile(r"(?i:\bmy\s+(?:time|role|work|tenure|position|job|years?|months?|internship|stint)\s+(?:at|with))\s+"
               + _ORG_PATTERN),
    re.compile(r"(?i:\b(?:currently|previously|formerly)\s+(?:an?\s+[\w ,/&-]{2,50}?\s+)?(?:at|with))\s+"
               + _ORG_PATTERN),
    re.compile(r"(?i:\b(?:engineer|developer|scientist|intern|consultant|instructor|architect|researcher|"
               r"analyst)\s+at)\s+" + _ORG_PATTERN),
]
_TITLE_CLAIM_RE = re.compile(
    r"(?i:\b(?:as|I am|I'm|I’m|I was|worked as|working as|role as|position as)\s+(?:a|an|the)\s+)"
    r"(?P<title>(?:[A-Z][\w/&+.-]*,?\s+){0,4}?(?:Engineer|Developer|Scientist|Architect|Lead|Manager|"
    r"Instructor|Researcher|Intern|Consultant|Analyst|Head|Director|CTO|Founder)(?:,\s*(?:AI|ML))?)"
    r"(?:\s+(?:at|with|for)\s+" + _ORG_PATTERN + r")?"
)
_HIGHER_DEGREE_RE = re.compile(
    r"\b(?:Master'?s|Masters|MSc|M\.Sc\.?|M\.S\.|MS in|MBA|Ph\.?D\.?|PhD|Doctorate)\b"
    r"|(?i:\b(?:master'?s|masters) degree\b|\bmaster of (?:science|arts|engineering)\b|\bdoctoral\b)"
)
_BACHELOR_RE = re.compile(
    r"(?:(?i:\bbachelor'?s?\b)|\bB\.?Sc\.?|\bBSc\b|\bBS\b|\bB\.S\.|\bB\.?E\.\b|\bBTech\b|\bB\.Tech\b)"
    r"(?i:(?:\s+degree)?(?:\s+of\s+(?:science|arts|engineering))?\s+(?:in|of)\s+)"
    r"(?P<field>[A-Za-z][A-Za-z &/-]{1,60})"
)
_CERT_RE = re.compile(r"\bcertif(?:ied|ication|ications|icate|icates)\b", re.I)
# A bare section heading ("## Certifications", "**Licenses & Certifications**", "CERTIFICATIONS:") is not a claim.
_HEADING_RE = re.compile(r"[#*_\s]*(?:[A-Za-z]+\s*(?:&|and)\s*)?certifications?(?:\s*(?:&|and)\s*[A-Za-z]+)?[*_:\s]*",
                         re.I)
_YEARS_EXP_RE = re.compile(
    r"(?P<n>\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?(?:\s+[\w-]+){0,3}?\s+experience", re.I
)
_REQUIREMENT_CONTEXT_RE = re.compile(
    r"\b(?:require[sd]?|requirement|prefer(?:s|red)?|ideally|asks? for|looking for|minimum|nice to have|"
    r"you(?:'re| are) seeking|the role)\b", re.I
)
_WORK_AUTH_CLAIM_RE = re.compile(
    r"\bI(?:'m|’m| am)\s+(?:legally\s+|fully\s+)?(?:authori[sz]ed|eligible|permitted|allowed|cleared)\s+to\s+work"
    r"|\b(?:have|hold|possess)\s+(?:the\s+|a\s+|an\s+|full\s+)?(?:legal\s+)?(?:right|permission|authori[sz]ation|"
    r"work\s+permit|visa)\s+to\s+(?:work|live)"
    r"|\b(?:do\s+not|don't|don’t|won't|will\s+not|wouldn't|would\s+not)\s+(?:need|require)\s+(?:a\s+)?"
    r"(?:visa\s+|work\s+)?(?:sponsorship|visa|work\s+permit)"
    r"|\bno\s+(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:needed|required)"
    r"|\bI(?:'m|’m| am)\s+an?\s+(?:[A-Za-z]+\s+)?(?:citizen|national|permanent\s+resident)\b"
    r"|\bcitizen\s+of\b|\bhold\s+(?:an?\s+)?[A-Za-z]+\s+(?:passport|citizenship)\b"
    r"|\bgreen\s+card\s+holder\b|\bpermanent\s+residen(?:t|cy)\s+(?:in|of)\b",
    re.I,
)
_AVAILABILITY_RE = re.compile(
    r"\b(?:notice\s+period|available\s+to\s+(?:start|join|begin)|(?:can|could)\s+(?:start|join|begin)\s+"
    r"(?:immediately|right\s+away|within|in\s+\d|on|from|by)|start\s+(?:immediately|right\s+away)|"
    r"immediately\s+available|available\s+immediately|earliest\s+start)\b",
    re.I,
)
_SALARY_RE = re.compile(
    r"\b(?:salary|compensation|pay|rate|expect(?:ing|ation|ations))\b[^.\n]{0,80}?"
    r"(?:[$€£]\s?\d|\d[\d,.]*\s?(?:k\b|K\b|USD|EUR|GBP|CAD|PKR|per\s+(?:year|month|hour|annum)|"
    r"/\s?(?:yr|year|mo|month|hr|hour)))",
    re.I,
)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT_RE.split(text or "") if s and s.strip()]


def _word_count(text: str) -> int:
    return len(_WORD_RE.findall(text or ""))


def _excerpt(s: str, n: int = 90) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _number_tokens(text: str) -> set[str]:
    out = set()
    for m in _NUM_TOKEN_RE.finditer(text or ""):
        tok = re.sub(r"[\s,]", "", m.group()).rstrip(".").lower()
        if tok:
            out.add(tok)
    return out


def _strip_non_claim_numbers(text: str, kb: KBView) -> str:
    t = _URL_RE.sub(" ", text)
    t = _EMAIL_RE.sub(" ", t)
    t = _DATE_TOKEN_RE.sub(" ", t)
    t = _IDENT_RE.sub(" ", t)

    def _phone(m: re.Match[str]) -> str:
        return " " if len(_digits(m.group())) >= 9 else m.group()

    return _PHONE_RE.sub(_phone, t)


def _check_placeholders(issues: Issues, text: str, location: str, *, strict_brackets: bool) -> None:
    bracket_re = _PLACEHOLDER_GENERIC_RE if strict_brackets else _PLACEHOLDER_KEYWORD_RE
    for m in bracket_re.finditer(text):
        issues.error(f"Placeholder left in text: '{m.group()}'", location)
    for rx, label in _PLACEHOLDER_PATTERNS:
        for m in rx.finditer(text):
            issues.error(f"{label.capitalize()} left in text: '{_excerpt(m.group(), 40)}'", location)


def _check_numbers(
    issues: Issues, text: str, kb: KBView, location: str, *, mode: str, context_numbers: set[str]
) -> None:
    cleaned = _strip_non_claim_numbers(text, kb)
    for token in dict.fromkeys(unverified_numbers(cleaned, kb.index)):
        norm = re.sub(r"[\s,]", "", token).rstrip(".").lower()
        bare = re.sub(r"[^\d.]", "", norm)
        in_context = norm in context_numbers or any(bare and bare in n for n in context_numbers)
        if in_context and mode == "outreach":
            continue  # company facts (from research/job text) — verified against evidence separately
        if in_context and mode in ("letter", "answer"):
            issues.warning(
                f"Number '{token}' is not in your knowledge base (it appears in the job/company text) — make "
                "sure it isn't presented as your own metric", location)
            continue
        issues.error(f"Number/metric '{token}' is not in your knowledge base (possible fabrication)", location)


def _check_years(issues: Issues, text: str, kb: KBView, location: str, *, mode: str, context_text: str) -> None:
    now = datetime.now(UTC).year
    allowed = set(kb.years) | {str(now), str(now + 1), str(now - 1)}
    allowed |= set(_YEAR_RE.findall(context_text or ""))
    cleaned = _URL_RE.sub(" ", text)
    for y in dict.fromkeys(_YEAR_RE.findall(cleaned)):
        if y in allowed:
            continue
        msg = f"Year {y} does not match any date in your knowledge base"
        (issues.error if mode == "cv" else issues.warning)(msg, location)


# "working with Fraud analysts", "work with Platform teams": a group of people, not an employer.
_PEOPLE_AFTER_ORG_RE = re.compile(
    r"\s+(?:analysts?|teams?|engineers?|customers?|colleagues|stakeholders|partners|users|clients|researchers|"
    r"scientists|designers|managers|leads|specialists|experts|operators|squads?|groups?|departments?|people|"
    r"staff|folks)\b")


def _check_orgs_and_titles(issues: Issues, text: str, kb: KBView, location: str, extra_orgs: set[str]) -> None:
    for rx in _EMPLOYMENT_RES:
        for m in rx.finditer(text):
            org = m.group("org").strip(" .,")
            if not org or org.split()[0].lower() in _STOP_CAPS:
                continue
            if _PEOPLE_AFTER_ORG_RE.match(text, m.end("org")):
                continue
            if not _org_known(org, kb, extra_orgs):
                issues.error(f"Possible employer/organisation not in your knowledge base: '{org}'", location)
    for m in _TITLE_CLAIM_RE.finditer(text):
        title = m.group("title").strip(" ,")
        org = (m.group("org") or "").strip(" .,")
        _check_title_claim(issues, title, org, kb, location)


def _check_title_claim(issues: Issues, title: str, org: str, kb: KBView, location: str) -> None:
    tnorm = _norm_text(title)
    words = set(re.findall(r"[a-z]+", tnorm))
    exp = kb.employers.get(_norm_org(org)) if org else None
    if exp is not None:
        kb_title = _norm_text(exp.title)
        extra_seniority = (words & _SENIORITY_WORDS) - set(re.findall(r"[a-z]+", kb_title))
        if extra_seniority or fuzz.token_set_ratio(tnorm, kb_title) < 80:
            issues.error(
                f"Title '{title}' at {exp.company} doesn't match your knowledge base ('{exp.title}')", location)
        return
    kb_titles = [_norm_text(t) for t in kb.titles]
    kb_words = set(re.findall(r"[a-z]+", " ".join(kb_titles)))
    if (words & _SENIORITY_WORDS) - kb_words:
        issues.error(f"Title claim '{title}' implies a seniority not in your knowledge base", location)
    elif not any(fuzz.token_set_ratio(tnorm, t) >= 80 for t in kb_titles):
        issues.warning(f"Title '{title}' is not one of your knowledge-base titles", location)


def _check_degrees_certs(issues: Issues, text: str, kb: KBView, location: str) -> None:
    for sentence in _sentences(text):
        if _HIGHER_DEGREE_RE.search(sentence) and not _REQUIREMENT_CONTEXT_RE.search(sentence):
            if not re.search(r"\b(?:master'?s|msc|m\.s|mba|ph\.?d|doctor)", kb.degree_text):
                issues.error(f"Degree not in your knowledge base: '{_excerpt(sentence)}'", location)
        for m in _BACHELOR_RE.finditer(sentence):
            fld = m.group("field").lower()
            fld_tokens = set(re.findall(r"[a-z]+", fld))
            ok = False
            for kf in kb.degree_fields:
                kf_tokens = set(re.findall(r"[a-z]+", kf))
                abbrev = "".join(w[0] for w in kf.split() if w)
                if kf_tokens <= fld_tokens or fld.startswith(kf) or fld.split()[0] == abbrev:
                    ok = True
            if not ok and kb.degree_fields:
                issues.error(
                    f"Degree field '{m.group('field').strip()}' doesn't match your knowledge base "
                    f"({kb.degree_text})", location)
        if _CERT_RE.search(sentence) and not _HEADING_RE.fullmatch(sentence.strip()):
            low = sentence.lower()
            if any(k and k in low for k in kb.cert_keywords):
                continue
            if "soc 2" in low or "soc2" in low:
                issues.warning(
                    "SOC 2 certifies an organisation's controls, not a person; check the knowledge base wording: "
                    f"'{_excerpt(sentence)}'", location)
                continue
            if _REQUIREMENT_CONTEXT_RE.search(sentence) and not _FIRST_PERSON_RE.search(sentence):
                continue
            issues.error(f"Certification claim not in your knowledge base: '{_excerpt(sentence)}'", location)


def _check_experience_years(issues: Issues, text: str, kb: KBView, location: str) -> None:
    if not kb.experience_years:
        return
    for sentence in _sentences(text):
        for m in _YEARS_EXP_RE.finditer(sentence):
            if _REQUIREMENT_CONTEXT_RE.search(sentence) and not _FIRST_PERSON_RE.search(sentence):
                continue
            n = float(m.group("n"))
            if n <= kb.experience_years:
                continue
            if n <= kb.experience_years_soft:
                issues.warning(
                    f"'{m.group().strip()}' — your CV states {kb.experience_years:g}+ years; keep it consistent",
                    location)
            else:
                issues.error(
                    f"Experience claim '{m.group().strip()}' exceeds your knowledge base "
                    f"({kb.experience_years:g}+ years)", location)


def _check_unresolved(issues: Issues, text: str, kb: KBView, location: str) -> None:
    for term, question in kb.blocked_terms:
        if re.search(rf"\b{re.escape(term)}\b", text, re.I):
            issues.error(
                f"Uses '{term}', which depends on an unresolved confirmation (\"{_excerpt(question, 80)}\")",
                location)
    for term, question in kb.soft_terms:
        if re.search(rf"\b{re.escape(term)}\b", text, re.I):
            issues.warning(f"'{term}' is awaiting your confirmation (\"{_excerpt(question, 80)}\")", location)
    if not kb.work_auth_known:
        for m in _WORK_AUTH_CLAIM_RE.finditer(text):
            issues.error(
                f"Work-authorisation/citizenship statement '{_excerpt(m.group(), 60)}' — your citizenship and "
                "work rights are not confirmed in the knowledge base", location)
    if not kb.availability_known:
        for m in _AVAILABILITY_RE.finditer(text):
            issues.error(
                f"Availability/notice-period statement '{_excerpt(m.group(), 60)}' — not in your knowledge base "
                "(pending your confirmation)", location)
    if not kb.salary_known:
        for m in _SALARY_RE.finditer(text):
            issues.error(
                f"Salary figure '{_excerpt(m.group(), 60)}' — you haven't approved salary expectations yet",
                location)


def _check_contact_details(
    issues: Issues,
    text: str,
    kb: KBView,
    location: str,
    *,
    allowed_emails: set[str],
    allowed_linkedin: set[str],
    known_urls: set[str],
) -> None:
    for m in _EMAIL_RE.finditer(text):
        addr = m.group().lower().rstrip(".")
        if addr == kb.email or addr in allowed_emails:
            continue
        issues.error(f"Email address '{addr}' doesn't match your profile ({kb.email})", location)
    for m in _PHONE_RE.finditer(_URL_RE.sub(" ", text)):
        digits = _digits(m.group())
        if len(digits) < 9 or re.fullmatch(r"(?:19|20)\d{6,}", digits):
            continue
        if kb.phone_digits and digits[-9:] == kb.phone_digits[-9:]:
            continue
        issues.error(f"Phone number '{m.group().strip()}' doesn't match your profile", location)
    for m in _URL_RE.finditer(text):
        nu = _norm_url(m.group())
        if nu.startswith("linkedin.com/in/"):
            handle = nu[len("linkedin.com/in/"):].split("/")[0].lower()
            if handle == kb.handles.get("linkedin") or nu in allowed_linkedin:
                continue
            issues.error(f"LinkedIn URL '{m.group()}' isn't your profile link", location)
        elif nu.startswith("github.com/"):
            handle = nu[len("github.com/"):].split("/")[0].lower()
            if handle == kb.handles.get("github") or nu in known_urls or nu in kb.link_urls:
                continue
            issues.warning(f"GitHub URL '{m.group()}' isn't your profile and isn't from the research", location)


def _check_tech_mentions(issues: Issues, text: str, kb: KBView, location: str, *, mode: str) -> None:
    for sentence in _sentences(text):
        candidate_voice = mode == "cv" or bool(_FIRST_PERSON_RE.search(sentence))
        if not candidate_voice:
            continue
        if mode != "cv" and re.search(r"\byour\b|\byou(?:'re|’re| are| use)\b", sentence, re.I):
            continue  # talking about the company's stack
        for tech in _CURATED_TECH:
            if re.search(rf"(?<![\w.]){re.escape(tech)}(?![\w+#])", sentence) and not _skill_known(tech, kb):
                msg = f"'{tech}' is not a skill in your knowledge base: '{_excerpt(sentence, 70)}'"
                (issues.error if mode == "cv" else issues.warning)(msg, location)


def _check_style(issues: Issues, text: str, location: str, *, mode: str) -> list[str]:
    found: list[str] = []
    for rx, label in _SLOP_RES:
        if rx.search(text):
            found.append(label)
    for label in found:
        if mode == "outreach" and label in _GENERIC_OPENER_LABELS:
            issues.error(f"Generic template phrase: '{label}'", location)
        else:
            issues.warning(f"AI-slop / cliché phrase: '{label}'", location)
    if len(found) >= 3:
        issues.error(f"Reads like generic AI text ({len(found)} cliché phrases: {', '.join(found[:5])})", location)
    words = _word_count(text)
    em = text.count("—") + text.count(" -- ")
    em_limit = 1 if mode == "outreach" else max(2, words // 120)
    if em > em_limit:
        issues.warning(f"Too many em dashes ({em})", location)
    excl = text.count("!")
    if excl > (1 if mode == "outreach" else 2):
        issues.warning(f"Too many exclamation marks ({excl})", location)
    for m in re.finditer(r"\b(\w{3,})\s+\1\b", text, re.I):
        if m.group(1).lower() not in {"that", "had", "very"}:
            issues.warning(f"Repeated word: '{m.group()}'", location)
    return found


def _repeated_phrases(text: str, threshold: int, n: int = 4, ignore: set[str] | None = None) -> list[tuple[str, int]]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    grams = Counter(tuple(words[i : i + n]) for i in range(len(words) - n + 1))
    out: list[tuple[str, int]] = []
    used: set[str] = set()
    for gram, c in grams.most_common():
        if c < threshold:
            break
        content = [w for w in gram if w not in _STOPWORDS]
        if len(content) < 2 or (ignore and set(gram) & ignore):
            continue
        if any(w in used for w in content):
            continue
        used.update(content)
        out.append((" ".join(gram), c))
        if len(out) >= 3:
            break
    return out


def _check_repetition(issues: Issues, text: str, kb: KBView, location: str, *, threshold: int) -> None:
    name_words = set(re.findall(r"[a-z]+", kb.profile.cv.basics.name.lower()))
    for phrase, c in _repeated_phrases(text, threshold, ignore=name_words | {"linkedin", "github", "com"}):
        issues.warning(f"Repeated phrase: '{phrase}' (×{c})", location)


def check_text(
    issues: Issues,
    text: str,
    kb: KBView,
    *,
    location: str,
    mode: str,
    context_text: str = "",
    extra_orgs: set[str] | None = None,
    allowed_emails: set[str] | None = None,
    allowed_linkedin: set[str] | None = None,
    known_urls: set[str] | None = None,
) -> None:
    """Shared candidate-claim and style checks. ``mode``: cv | letter | outreach | answer."""
    if not text or not text.strip():
        return
    _check_placeholders(issues, text, location, strict_brackets=mode in ("outreach", "letter", "answer"))
    _check_numbers(issues, text, kb, location, mode=mode, context_numbers=_number_tokens(context_text))
    _check_years(issues, text, kb, location, mode=mode, context_text=context_text)
    _check_orgs_and_titles(issues, text, kb, location, {_norm_org(o) for o in (extra_orgs or set()) if o})
    _check_degrees_certs(issues, text, kb, location)
    _check_experience_years(issues, text, kb, location)
    _check_unresolved(issues, text, kb, location)
    _check_contact_details(
        issues, text, kb, location,
        allowed_emails={e.lower() for e in (allowed_emails or set()) if e},
        allowed_linkedin={_norm_url(u) for u in (allowed_linkedin or set()) if u},
        known_urls=known_urls or set(),
    )
    _check_tech_mentions(issues, text, kb, location, mode=mode)
    if mode != "cv":
        _check_style(issues, text, location, mode=mode)
    else:
        for rx, label in _SLOP_RES:
            if rx.search(text):
                issues.warning(f"AI-slop / cliché phrase: '{label}'", location)
    _check_repetition(issues, text, kb, location, threshold=2 if mode == "outreach" else 3)


# ---------------------------------------------------------------------------------------------------
# Optional Claude fact-check
# ---------------------------------------------------------------------------------------------------


class UnsupportedClaim(BaseModel):
    claim: str
    reason: str


class FactCheckResult(BaseModel):
    unsupported_claims: list[UnsupportedClaim]


def fact_check_claims(llm: Any, text: str, *, kind: str) -> list[str] | None:
    """Claude's unsupported-claim findings for ``text`` as QA error messages ([] = every claim supported), or
    None when the check could not run (no Claude, budget reached, refusal)."""
    issues = Issues()
    if not fact_check(llm, text, kind=kind, issues=issues):
        return None
    return [i["message"] for i in issues.sorted() if i["severity"] == "error"]


def fact_check(llm: Any, text: str, *, kind: str, issues: Issues, location: str = "fact_check") -> bool:
    """Claude claim-by-claim verification against the KB; unsupported claims become errors.
    Returns True when the check ran. Never raises (budget/config problems become an info issue)."""
    if llm is None or not (text or "").strip():
        return False
    try:
        result = llm.structured(
            purpose=f"qa.fact_check:{kind}",
            instructions=FACT_CHECK_INSTRUCTIONS,
            user=f"Text type: {kind}\n\n{wrap(text, f'generated-{kind}', max_chars=30000)}",
            schema=FactCheckResult,
        )
    except Exception as exc:  # noqa: BLE001 - incl. BudgetExceeded / LLMNotConfigured / refusals
        issues.info(f"Claude fact-check skipped: {type(exc).__name__}: {_excerpt(str(exc), 120)}", location)
        return False
    for c in result.unsupported_claims[:15]:
        claim = _excerpt(c.claim, 200)
        if claim:
            issues.error(f"Unsupported claim (fact-check): \"{claim}\" — {_excerpt(c.reason, 240)}", location)
    return True


# ---------------------------------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------------------------------

CV_KINDS = {DocumentKind.TAILORED_CV.value, DocumentKind.MASTER_CV.value}
# kind → (min words warning, soft max warning, hard max error); None = no limit
DOC_WORD_LIMITS: dict[str, tuple[int | None, int | None, int | None]] = {
    DocumentKind.TAILORED_CV.value: (150, 1100, 1600),
    DocumentKind.MASTER_CV.value: (150, 1500, 2400),
    DocumentKind.COVER_LETTER.value: (120, 420, 600),
    DocumentKind.MOTIVATION_LETTER.value: (150, 650, 900),
    DocumentKind.TECHNICAL_INTRO.value: (40, 260, 400),
    DocumentKind.BIO.value: (30, 220, 350),
    DocumentKind.SALARY_RESPONSE.value: (20, 160, 260),
}


def _flatten(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in ("id", "source", "section_order", "relates_to"):
                continue
            out.extend(_flatten(v))
    elif isinstance(value, list):
        for v in value:
            out.extend(_flatten(v))
    return out


def _cv_data(content: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(content, dict):
        return None
    data = content.get("cv") if isinstance(content.get("cv"), dict) else content
    if any(k in data for k in ("experience", "education", "skills", "basics", "certifications")):
        return data
    return None


def _check_cv_content(issues: Issues, data: dict[str, Any], kb: KBView) -> None:
    profile = kb.profile
    basics = data.get("basics") or {}
    pb = profile.cv.basics
    if isinstance(basics, dict):
        if basics.get("name") and _norm_text(basics["name"]) != _norm_text(pb.name):
            issues.error(f"Name '{basics['name']}' doesn't match your profile ('{pb.name}')", "basics.name")
        if basics.get("email") and str(basics["email"]).lower() != kb.email:
            issues.error(f"Email '{basics['email']}' doesn't match your profile ({pb.email})", "basics.email")
        if basics.get("phone") and _digits(basics["phone"])[-9:] != kb.phone_digits[-9:]:
            issues.error(f"Phone '{basics['phone']}' doesn't match your profile ({pb.phone})", "basics.phone")
        for i, link in enumerate(basics.get("links") or []):
            url = link.get("url") if isinstance(link, dict) else str(link)
            if url and _norm_url(url) not in kb.link_urls:
                issues.error(f"Link '{url}' is not one of your profile links", f"basics.links[{i}]")
        headline = basics.get("headline")
        if headline:
            words = set(re.findall(r"[a-z]+", headline.lower()))
            kb_words = set(re.findall(r"[a-z]+", " ".join(kb.titles).lower()))
            if (words & _SENIORITY_WORDS) - kb_words:
                issues.error(f"Headline '{headline}' implies a seniority not in your knowledge base",
                             "basics.headline")
            elif not any(fuzz.token_set_ratio(_norm_text(headline), _norm_text(t)) >= 70 for t in kb.titles):
                # A headline tailored to the job is fine when it passes the same guard the CV writer uses.
                problems = headline_problems(headline, allowed_terms=profile_headline_terms(profile),
                                             kb_titles=kb_titles(profile.cv))
                if problems:
                    issues.warning(f"Headline '{headline}' differs from your knowledge-base titles "
                                   f"({'; '.join(problems)})", "basics.headline")

    for i, e in enumerate(data.get("experience") or []):
        if not isinstance(e, dict):
            continue
        loc = f"experience[{i}]"
        company = str(e.get("company") or "")
        exp = kb.employers.get(_norm_org(company))
        if exp is None:
            for key, cand in kb.employers.items():
                if fuzz.ratio(_norm_org(company), key) >= 90:
                    exp = cand
                    break
        if exp is None:
            issues.error(f"Employer '{company}' is not in your knowledge base", f"{loc}.company")
            continue
        if _norm_org(company) not in kb.canonical_employers:
            for term, _q in kb.soft_terms:
                if term.lower() == company.lower():
                    issues.warning(f"Employer name '{company}' is awaiting confirmation; the CV uses "
                                   f"'{exp.company}'", f"{loc}.company")
        title = str(e.get("title") or "")
        if title:
            t, k = _norm_text(title), _norm_text(exp.title)
            extra = (set(re.findall(r"[a-z]+", t)) & _SENIORITY_WORDS) - set(re.findall(r"[a-z]+", k))
            if extra or fuzz.ratio(t, k) < 85:
                issues.error(f"Title '{title}' at {exp.company} doesn't match your knowledge base ('{exp.title}')",
                             f"{loc}.title")
        if "start" in e and _norm_month(e.get("start")) != _norm_month(exp.start):
            issues.error(f"Start date '{e.get('start')}' at {exp.company} doesn't match your knowledge base "
                         f"({exp.start})", f"{loc}.start")
        if "end" in e and _norm_month(e.get("end")) != _norm_month(exp.end):
            issues.error(f"End date '{e.get('end')}' at {exp.company} doesn't match your knowledge base "
                         f"({exp.end or 'present'})", f"{loc}.end")
        for skill in e.get("tech") or []:
            if isinstance(skill, str) and not _skill_known(skill, kb):
                issues.error(f"Technology '{skill}' at {exp.company} is not in your knowledge base", f"{loc}.tech")

    kb_edu = profile.cv.education
    for i, ed in enumerate(data.get("education") or []):
        if not isinstance(ed, dict):
            continue
        loc = f"education[{i}]"
        inst = str(ed.get("institution") or "")
        match = None
        for k in kb_edu:
            if fuzz.token_set_ratio(_norm_org(inst), _norm_org(k.institution)) >= 85 or _org_known(inst, kb, set()):
                match = k
                break
        if match is None:
            issues.error(f"Institution '{inst}' is not in your knowledge base", f"{loc}.institution")
            continue
        degree = str(ed.get("degree") or "")
        if degree and fuzz.token_set_ratio(_norm_text(degree), _norm_text(match.degree)) < 85:
            issues.error(f"Degree '{degree}' doesn't match your knowledge base ('{match.degree}')", f"{loc}.degree")
        gpa = ed.get("gpa")
        if gpa and match.gpa and re.sub(r"\s", "", str(gpa)) != re.sub(r"\s", "", match.gpa):
            issues.error(f"GPA '{gpa}' doesn't match your knowledge base ({match.gpa})", f"{loc}.gpa")
        for key in ("start", "end"):
            if ed.get(key) and _norm_month(ed.get(key)) != _norm_month(getattr(match, key) or None):
                issues.error(f"Education {key} date '{ed.get(key)}' doesn't match your knowledge base "
                             f"({getattr(match, key)})", f"{loc}.{key}")
        for h in ed.get("honors") or []:
            if isinstance(h, str) and not any(fuzz.token_set_ratio(_norm_text(h), _norm_text(x)) >= 80
                                              for x in [*match.honors, *(f.text for f in profile.facts)]):
                issues.error(f"Honour '{h}' is not in your knowledge base", f"{loc}.honors")

    kb_projects = profile.cv.projects
    for i, p in enumerate(data.get("projects") or []):
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "")
        if name and not any(fuzz.token_set_ratio(_norm_text(name), _norm_text(k.name)) >= 75
                            or fuzz.partial_ratio(_norm_text(name), _norm_text(k.name)) >= 85 for k in kb_projects):
            issues.error(f"Project '{name}' is not in your knowledge base", f"projects[{i}].name")
        for skill in p.get("tech") or []:
            if isinstance(skill, str) and not _skill_known(skill, kb):
                issues.error(f"Technology '{skill}' in project '{name}' is not in your knowledge base",
                             f"projects[{i}].tech")

    for i, c in enumerate(data.get("certifications") or []):
        name = c.get("name") if isinstance(c, dict) else str(c)
        if not name:
            continue
        if not any(fuzz.token_set_ratio(_norm_text(name), _norm_text(k)) >= 85 for k in kb.cert_names):
            issues.error(f"Certification '{name}' is not in your knowledge base", f"certifications[{i}]")

    for gi, g in enumerate(data.get("skills") or []):
        skills = g.get("skills") if isinstance(g, dict) else (g if isinstance(g, list) else [g])
        for skill in skills or []:
            if isinstance(skill, str) and skill.strip() and not _skill_known(skill, kb):
                issues.error(f"Skill '{skill}' is not in your knowledge base (skills, facts or tags)",
                             f"skills[{gi}]")


def qa_document(db: Session, document: Document, profile: ProfileData, *, llm: Any = None,
                fact_claims: list[str] | None = None) -> dict[str, Any]:
    """QA a generated document (tailored CV, cover letter, ...). Sets document.qa_status/qa_report.
    ``fact_claims``: the result of a Claude fact-check the caller already ran on this exact text (each an
    error message; [] = clean), used instead of calling Claude again."""
    kb = kb_view(profile)
    issues = Issues()
    kind = document.kind or DocumentKind.OTHER.value
    job = db.get(Job, document.job_id) if document.job_id else None
    company_id = document.company_id or (job.company_id if job else None)
    company = db.get(Company, company_id) if company_id else None
    content = document.content if isinstance(document.content, dict) else {}
    text = document.text or ""
    flattened = "\n".join(_flatten(content)) if content else ""
    body = text if text.strip() else flattened
    mode = "cv" if kind in CV_KINDS else "letter"
    context_text = "\n".join(
        x for x in [job.description_text if job else "", job.title if job else "",
                    company.description if company else ""] if x
    )
    extra_orgs = {x for x in [job.company_name if job else None, company.name if company else None] if x}

    if not body.strip():
        issues.error("Document is empty", "text")
    else:
        check_text(issues, body, kb, location="text", mode=mode, context_text=context_text, extra_orgs=extra_orgs)
        if text.strip() and flattened:
            _check_placeholders(issues, flattened, "content", strict_brackets=False)
        limits = DOC_WORD_LIMITS.get(kind)
        if limits:
            lo, soft, hard = limits
            words = _word_count(body)
            if hard and words > hard:
                issues.error(f"Too long for a {kind.replace('_', ' ')}: {words} words (max {hard})", "text")
            elif soft and words > soft:
                issues.warning(f"Long for a {kind.replace('_', ' ')}: {words} words (aim for ≤ {soft})", "text")
            elif lo and words < lo:
                issues.warning(f"Very short for a {kind.replace('_', ' ')}: {words} words", "text")
        if kind in (DocumentKind.COVER_LETTER.value, DocumentKind.MOTIVATION_LETTER.value) and extra_orgs:
            if not any(re.search(rf"\b{re.escape(o)}\b", body, re.I) for o in extra_orgs):
                issues.warning("The letter never names the company — it may read as generic", "text")
    data = _cv_data(content) if kind in CV_KINDS else None
    if data:
        _check_cv_content(issues, data, kb)
    if document.status in (DocumentStatus.SUPERSEDED.value, DocumentStatus.REJECTED.value):
        issues.info(f"Document status is {document.status}", "status")
    if fact_claims is not None:
        for claim in fact_claims:
            issues.error(claim, "fact_check")
        checked = True
    else:
        checked = fact_check(llm, body, kind=kind, issues=issues) if body.strip() else False
    report = build_report(issues, target={"type": "document", "id": document.id, "kind": kind},
                          fact_check=checked)
    _persist(db, document, report)
    return report


# ---------------------------------------------------------------------------------------------------
# Outreach
# ---------------------------------------------------------------------------------------------------

FIRST_TOUCH_KINDS = {OutreachKind.INITIAL.value, OutreachKind.REFERRAL_REQUEST.value}
# (channel, kind) → (soft max, hard max) in words (email) or characters (linkedin)
OUTREACH_LIMITS: dict[tuple[str, str], tuple[int, int]] = {
    ("email", OutreachKind.INITIAL.value): (170, 220),
    ("email", OutreachKind.REFERRAL_REQUEST.value): (160, 210),
    ("email", OutreachKind.FOLLOW_UP.value): (110, 150),
    ("email", OutreachKind.APPLICATION_FOLLOW_UP.value): (130, 170),
    ("linkedin", OutreachKind.INITIAL.value): (300, 300),
    ("linkedin", OutreachKind.REFERRAL_REQUEST.value): (300, 300),
    ("linkedin", OutreachKind.FOLLOW_UP.value): (700, 1500),
    ("linkedin", OutreachKind.APPLICATION_FOLLOW_UP.value): (700, 1500),
}
_SUBJECT_CLICHES = {
    "opportunity", "job opportunity", "exciting opportunity", "career opportunity", "quick question",
    "question", "hello", "hi", "hey", "introduction", "intro", "job inquiry", "inquiry", "enquiry",
    "job application", "application", "following up", "follow up", "follow-up", "touching base",
    "let's connect", "lets connect", "connecting", "networking", "looking for opportunities", "resume", "cv",
}
_ATTACHMENT_RE = re.compile(r"\battach(?:ed|ment|ments|ing)?\b|\bplease find (?:my|the) (?:cv|resume|résumé)\b", re.I)
_SHORTENER_RE = re.compile(r"\b(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|ow\.ly|is\.gd|buff\.ly|rebrand\.ly)/", re.I)
_SPAM_RE = re.compile(
    r"\b(?:act now|urgent(?:ly)?|guarantee[d]?|risk[- ]free|100% free|click here|limited time|winner|"
    r"free money|no obligation|once in a lifetime|exclusive deal|don't miss|dont miss)\b|\${2,}|!{2,}",
    re.I,
)
_HTML_RE = re.compile(r"<\s*/?\s*(?:p|br|div|span|a|b|i|strong|em|ul|ol|li|html|body|table|h[1-6])\b[^>]*>", re.I)
_MARKDOWN_RE = re.compile(r"\*\*[^*\n]+\*\*|^\s*#{1,6}\s|^\s*[-*•]\s+\S|\[[^\]\n]+\]\([^)\s]+\)", re.M)
_PRODUCT_USE_RE = re.compile(
    r"\b(?:I(?:'ve|’ve| have| had)?|we(?:'ve| have)?)\s+(?:been\s+|recently\s+|already\s+)?"
    r"(?:using|used|use|tried|trying|tested|testing|played\s+(?:around\s+)?with|playing\s+with|"
    r"experimented\s+with|signed\s+up\s+for|subscribed\s+to|rely\s+on|relied\s+on|love\s+using|"
    r"enjoy(?:ed)?\s+using|deployed|integrated)\b",
    re.I,
)
_CUSTOMER_RE = re.compile(
    r"\b(?:as|being)\s+an?\s+(?:happy\s+|long[- ]?time\s+|loyal\s+|paying\s+|daily\s+|avid\s+)?"
    r"(?:user|customer|subscriber)\s+of\b"
    r"|\bI(?:'m|’m| am)\s+an?\s+(?:happy\s+|long[- ]?time\s+|loyal\s+|paying\s+|daily\s+|avid\s+)?"
    r"(?:user|customer|subscriber)\b",
    re.I,
)
_CRITICISM_RE = re.compile(
    r"\b(?:broken|buggy|clunky|outdated|out of date|confusing|sluggish|laggy|unreliable|inconsistent|lacking|"
    r"lacks|poorly|flawed|frustrating|painful|messy|terrible|awful|inefficient|fails?\s+to|failing\s+to|"
    r"struggl(?:e|es|ing)\s+(?:with|to)|behind\s+(?:competitors|the\s+curve)|hard\s+to\s+use|"
    r"difficult\s+to\s+use|not\s+(?:intuitive|scalable|reliable)|is\s+slow|are\s+slow|too\s+slow|weak\s+spot)\b",
    re.I,
)
_YOU_ACTION_RE = re.compile(
    r"\byou(?:'ve|’ve| have| recently| just)?\s+(?:recently\s+|just\s+)?(?:launched|released|announced|shipped|"
    r"raised|built|introduced|published|wrote|open[- ]sourced|acquired|moved|migrated|rolled\s+out|started|"
    r"expanded|added|described|mentioned|switched|adopted)\b",
    re.I,
)
_CLAIM_INDICATOR_RE = re.compile(
    r"\b(?:launch(?:ed|es)?|releas(?:e|ed|es)|announc(?:e|ed|ement)|shipp(?:ed|ing)|raised|series\s+[a-e]\b|"
    r"funding|acquir(?:ed|ition)|built|uses|using|migrat(?:e|ed|ing)|moved|rolled\s+out|introduc(?:e|ed|ing)|"
    r"open[- ]sourc(?:e|ed)|blog|post|article|talk|paper|changelog|docs|documentation|roadmap|architecture|"
    r"stack|pipeline|feature|api|sdk|customers?|partnership|partnered|expan(?:d|ded|sion)|hiring|"
    r"recently|new)\b",
    re.I,
)
_GENERIC_CLAIM_WORDS = {
    "your", "team", "company", "product", "platform", "engineering", "recent", "recently", "new", "launch",
    "launched", "release", "released", "announced", "work", "blog", "post", "article", "about", "with",
    "that", "this", "their", "from", "into", "which", "where", "while", "would", "could", "should",
    "using", "based", "built", "users", "customers",
}


def _known_sources(
    company: Company | None, research_rows: list[CompanyResearch], job: Job | None, contact: Contact | None
) -> tuple[set[str], str]:
    """Normalised URLs we actually have for this company/job/contact + the supporting text corpus."""
    urls: set[str] = set()
    texts: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            if re.match(r"^https?://", value.strip(), re.I):
                urls.add(_norm_url(value))
            else:
                texts.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for r in research_rows:
        walk(r.dossier or {})
        walk(r.sources or [])
        texts.append(r.summary or "")
    if company is not None:
        for u in (company.website, company.careers_url, company.linkedin_url):
            if u:
                urls.add(_norm_url(u))
        if company.domain:
            urls.add(_norm_url(company.domain))
        texts.append(company.description or "")
        walk(company.relocation_evidence or [])
    if job is not None:
        for u in (job.source_url, job.apply_url):
            if u:
                urls.add(_norm_url(u))
        walk(job.also_seen_on or [])
        texts += [job.title or "", job.description_text or ""]
        walk(job.visa_evidence or [])
        walk(job.relocation_evidence or [])
    if contact is not None:
        for u in (contact.linkedin_url, contact.profile_url, contact.email_source):
            if u and re.match(r"^https?://", u, re.I):
                urls.add(_norm_url(u))
        walk(contact.sources or [])
        texts += [contact.relevance or "", contact.title or ""]
    return {u for u in urls if u}, "\n".join(t for t in texts if t)


def _company_terms(company: Company | None, job: Job | None) -> list[str]:
    terms: list[str] = []
    for name in (company.name if company else None, job.company_name if job else None):
        if name and len(name) >= 3:
            terms.append(name)
    if company is not None and company.domain:
        root = _norm_url(company.domain).split("/")[0].split(".")[0]
        if len(root) >= 4:
            terms.append(root)
    return list(dict.fromkeys(terms))


def _mentions(sentence: str, terms: list[str]) -> bool:
    return any(re.search(rf"\b{re.escape(t)}\b", sentence, re.I) for t in terms)


def _key_terms(text: str, exclude: set[str]) -> set[str]:
    words = {w.lower().strip(".,;:!?\"'()") for w in re.findall(r"[A-Za-z0-9][\w.+-]*", text)}
    return {w for w in words if len(w) >= 4 and w not in _STOPWORDS and w not in _GENERIC_CLAIM_WORDS
            and w not in exclude}


def _evidence_list(msg: OutreachMessage) -> list[dict[str, Any]]:
    ev = msg.personalization_evidence or []
    return [e for e in ev if isinstance(e, dict)]


def qa_outreach(db: Session, msg: OutreachMessage, profile: ProfileData, *, llm: Any = None) -> dict[str, Any]:
    """QA an outreach draft. Sets msg.qa_status/qa_report (works on transient rows too)."""
    kb = kb_view(profile)
    issues = Issues()
    contact = db.get(Contact, msg.contact_id) if msg.contact_id else None
    company_id = msg.company_id or (contact.company_id if contact else None)
    company = db.get(Company, company_id) if company_id else None
    job = db.get(Job, msg.job_id) if msg.job_id else None
    research_rows: list[CompanyResearch] = []
    if company_id:
        research_rows = list(db.scalars(
            select(CompanyResearch).where(CompanyResearch.company_id == company_id)
            .order_by(CompanyResearch.created_at.desc()).limit(3)
        ).all())
    known_urls, material = _known_sources(company, research_rows, job, contact)
    channel = msg.channel or Channel.EMAIL.value
    kind = msg.kind or OutreachKind.INITIAL.value
    body = msg.body or ""
    subject = msg.subject or ""
    terms = _company_terms(company, job)

    # -- recipient ---------------------------------------------------------------------------------
    if contact is None:
        issues.error("Outreach is not linked to a contact", "contact")
    else:
        if contact.do_not_contact or contact.crm_stage == CRMStage.DO_NOT_CONTACT.value:
            issues.error(f"{contact.name} is marked do-not-contact", "contact")
        if channel == Channel.EMAIL.value:
            if not msg.to_address:
                issues.error("No recipient email address", "to_address")
            elif not contact.email:
                issues.error(f"{contact.name} has no email address on record", "to_address")
            elif msg.to_address.strip().lower() != contact.email.strip().lower():
                issues.error(f"Recipient '{msg.to_address}' doesn't match {contact.name}'s email ({contact.email})",
                             "to_address")
            if contact.contact_status != ContactStatus.VERIFIED_EMAIL.value:
                issues.error(
                    f"{contact.name}'s email is '{contact.contact_status}' (not verified) — email outreach needs a "
                    "verified address; use LinkedIn or verify the address first", "to_address")
        elif channel == Channel.LINKEDIN.value:
            li = contact.linkedin_url or (contact.profile_url if contact.profile_url and "linkedin.com"
                                          in contact.profile_url.lower() else None)
            if not li:
                issues.error(f"{contact.name} has no LinkedIn profile on record", "to_address")
            elif msg.to_address and _norm_url(msg.to_address) != _norm_url(li):
                issues.warning(f"Recipient '{msg.to_address}' doesn't match {contact.name}'s LinkedIn profile",
                               "to_address")

    # -- body / length ---------------------------------------------------------------------------------
    if not body.strip():
        issues.error("Message body is empty", "body")
    limits = OUTREACH_LIMITS.get((channel, kind))
    if limits and body.strip():
        soft, hard = limits
        if channel == Channel.LINKEDIN.value:
            n = len(body.strip())
            if n > hard:
                issues.error(f"LinkedIn {'connection note' if kind in FIRST_TOUCH_KINDS else 'message'} is "
                             f"{n} characters (limit {hard})", "body")
            elif n > soft:
                issues.warning(f"LinkedIn message is long ({n} characters)", "body")
        else:
            n = _word_count(body)
            if n > hard:
                issues.error(f"Email body is {n} words (max {hard}; aim for ≤ {soft})", "body")
            elif n > soft:
                issues.warning(f"Email body is {n} words (aim for ≤ {soft})", "body")

    # -- subject -----------------------------------------------------------------------------------------
    if channel == Channel.EMAIL.value:
        s = subject.strip()
        if not s:
            issues.error("Email subject is empty", "subject")
        else:
            core = re.sub(r"[^a-z' -]", "", s.lower()).strip()
            if core in _SUBJECT_CLICHES:
                issues.error(f"Generic subject line '{s}' — make it specific", "subject")
            elif any(re.search(rf"\b{re.escape(c)}\b", s.lower()) for c in ("opportunity", "quick question",
                                                                              "touching base", "job inquiry")):
                issues.warning(f"Subject '{s}' uses a cliché", "subject")
            if len(s) > 78:
                issues.warning(f"Subject is long ({len(s)} characters)", "subject")
            letters = re.sub(r"[^A-Za-z]", "", s)
            if len(letters) >= 6 and letters.isupper():
                issues.error("Subject is in ALL CAPS", "subject")
            if re.match(r"^\s*(?:re|fwd?|fw)\s*:", s, re.I) and kind in FIRST_TOUCH_KINDS:
                issues.error("First message uses a fake 'Re:/Fwd:' prefix", "subject")
            if "!" in s:
                issues.warning("Exclamation mark in subject", "subject")
            _check_placeholders(issues, s, "subject", strict_brackets=True)

    # -- shared candidate-claim + style checks -------------------------------------------------------------
    full_text = f"{subject}\n{body}" if subject else body
    check_text(
        issues, full_text, kb, location="body", mode="outreach", context_text=material,
        extra_orgs=set(terms),
        allowed_emails={contact.email} if contact and contact.email else set(),
        allowed_linkedin={contact.linkedin_url} if contact and contact.linkedin_url else set(),
        known_urls=known_urls,
    )

    # -- personalization evidence ----------------------------------------------------------------------------
    evidence = _evidence_list(msg)
    if kind in FIRST_TOUCH_KINDS and not evidence:
        issues.error("No personalization evidence — reference a specific, sourced fact about the company or "
                     "person", "personalization_evidence")
    material_norm = _norm_text(material)
    for i, ev in enumerate(evidence):
        loc = f"personalization_evidence[{i}]"
        claim = str(ev.get("claim") or "").strip()
        url = str(ev.get("source_url") or "").strip()
        quote = str(ev.get("quote") or "").strip()
        if not claim:
            issues.error("Evidence item without a claim", loc)
        if not url or not re.match(r"^https?://", url, re.I):
            issues.error(f"Evidence for '{_excerpt(claim, 60)}' has no source URL", loc)
        else:
            nu = _norm_url(url)
            if nu not in known_urls:
                host = nu.split("/")[0]
                company_hosts = {u.split("/")[0] for u in known_urls}
                if known_urls and host not in company_hosts:
                    issues.error(f"Evidence URL '{url}' is not among the research/job sources (possible invented "
                                 "URL)", loc)
                else:
                    issues.warning(f"Evidence URL '{url}' could not be matched to a stored source", loc)
        if not quote:
            issues.warning(f"Evidence for '{_excerpt(claim, 60)}' has no supporting quote", loc)
        elif material_norm:
            q = _norm_text(quote)
            if q not in material_norm and fuzz.partial_ratio(q, material_norm) < 85:
                issues.warning(f"Quote '{_excerpt(quote, 60)}' was not found in the stored research/job text", loc)

    # -- company claims, product use, criticism ---------------------------------------------------------------
    company_words = {w.lower() for t in terms for w in re.findall(r"\w+", t)}
    ev_terms = set()
    for ev in evidence:
        ev_terms |= _key_terms(f"{ev.get('claim', '')} {ev.get('quote', '')}", company_words)
    kb_tools = {s for s in kb.skills if len(s) >= 3}
    for sentence in _sentences(body):
        refs_company = _mentions(sentence, terms) or bool(re.search(r"\byour\b", sentence, re.I)) \
            or bool(_YOU_ACTION_RE.search(sentence))
        if not refs_company:
            continue
        low = sentence.lower()
        if _PRODUCT_USE_RE.search(sentence) or _CUSTOMER_RE.search(sentence):
            uses_kb_tool = any(re.search(rf"\b{re.escape(t)}\b", low) for t in kb_tools) and not (
                _mentions(sentence, terms) and not any(_skill_known(t, kb) for t in terms))
            if _CUSTOMER_RE.search(sentence) or not uses_kb_tool:
                issues.error(f"Claims or implies you used their product: '{_excerpt(sentence)}'", "body")
        if _CRITICISM_RE.search(sentence):
            backed = bool(_key_terms(sentence, company_words) & ev_terms)
            if backed:
                issues.warning(f"Critical remark (backed by evidence) — keep it a neutral question: "
                               f"'{_excerpt(sentence)}'", "body")
            else:
                issues.error(f"Possible unsupported criticism of the company: '{_excerpt(sentence)}'", "body")
        if _CLAIM_INDICATOR_RE.search(sentence) and not sentence.rstrip().endswith("?"):
            if evidence and not (_key_terms(sentence, company_words) & ev_terms):
                issues.warning(f"Company-specific statement without matching evidence: '{_excerpt(sentence)}'",
                               "body")
            elif not evidence and kind not in FIRST_TOUCH_KINDS:
                issues.error(f"Company-specific statement without any evidence: '{_excerpt(sentence)}'", "body")

    # -- spam heuristics + format -------------------------------------------------------------------------------
    if _HTML_RE.search(body):
        issues.error("Body contains HTML — outreach is plain text", "body")
    if _MARKDOWN_RE.search(body):
        issues.warning("Body contains markdown formatting — outreach is plain text", "body")
    if _ATTACHMENT_RE.search(body):
        issues.error("Mentions an attachment, but outreach is sent without attachments — offer to share the CV "
                     "instead", "body")
    links = _URL_RE.findall(body)
    if _SHORTENER_RE.search(body):
        issues.error("Uses a URL shortener (spam signal)", "body")
    if channel == Channel.EMAIL.value and len(links) > 3:
        issues.error(f"Too many links ({len(links)}) — spam filters penalise this", "body")
    elif channel == Channel.EMAIL.value and len(links) > 2:
        issues.warning(f"{len(links)} links in the email — keep it to your LinkedIn/GitHub and one source", "body")
    if channel == Channel.LINKEDIN.value and kind in FIRST_TOUCH_KINDS and links:
        issues.warning("Links in a LinkedIn connection note look spammy", "body")
    for m in _SPAM_RE.finditer(full_text):
        issues.warning(f"Spam-trigger wording: '{m.group()}'", "body")
    caps = [w for w in re.findall(r"\b[A-Z]{4,}\b", body)
            if not _skill_known(w, kb) and w.lower() not in kb.corpus and w not in {"HTTP", "JSON"}]
    if len(caps) >= 3:
        issues.warning(f"Shouting (ALL CAPS words: {', '.join(caps[:5])})", "body")

    # -- greeting + sign-off -------------------------------------------------------------------------------------
    if contact is not None and body.strip():
        first = (contact.name or "").split()[0] if contact.name else ""
        head = body.strip()[:120]
        if re.search(r"\bdear\s+(?:hiring\s+manager|recruiter|team|sir|madam)\b", head, re.I):
            issues.error(f"Generic greeting although we know the recipient ({contact.name})", "body")
        elif first and len(first) > 1 and first.lower() not in head.lower():
            issues.warning(f"Greeting doesn't address {first} by name", "body")
    if channel == Channel.EMAIL.value and body.strip():
        tail = body.strip()[-300:].lower()
        name_ok = kb.profile.cv.basics.name.lower() in tail or kb.profile.cv.basics.name.split()[0].lower() in tail
        link_ok = any(h and h in tail for h in kb.handles.values())
        if not (name_ok and link_ok):
            issues.warning("Sign-off should include your name and LinkedIn/GitHub link", "body")

    checked = fact_check(llm, full_text, kind=f"outreach_{kind}", issues=issues) if body.strip() else False
    report = build_report(issues, target={"type": "outreach", "id": msg.id, "kind": kind, "channel": channel},
                          fact_check=checked)
    _persist(db, msg, report)
    return report


# ---------------------------------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------------------------------

SENSITIVE_STANDARD_KEYS = {
    "work_authorization", "requires_sponsorship", "salary_expectation", "gender", "race_ethnicity",
    "veteran_status", "disability_status", "privacy_consent", "pronouns",
}
ALLOWED_SENSITIVE_SOURCES = {"profile", "answer_bank", "user", "default"}
_SENSITIVE_LABEL_RE = re.compile(
    r"authori[sz](?:ed|ation)\s+to\s+work|right\s+to\s+work|work\s+(?:permit|authori[sz]ation|eligibility)|"
    r"eligib(?:le|ility)\s+to\s+work|legally\s+(?:able|allowed|authori[sz]ed)|\bvisa\b|sponsor|citizenship|"
    r"\bcitizen\b|nationality|salary|compensation|pay\s+expectation|desired\s+pay|\brate\b|gender|\bsex\b|"
    r"\brace\b|ethnic|veteran|disabilit|criminal|convict|felony|background\s+check|security\s+clearance|"
    r"\bclearance\b|sexual\s+orientation|pronoun|declar|certify|attest|affirm|acknowledge|consent|privacy|"
    r"terms\s+(?:and|&)\s+conditions|\bagree\b",
    re.I,
)
_WORK_AUTH_LABEL_RE = re.compile(
    r"authori[sz](?:ed|ation)\s+to\s+work|right\s+to\s+work|work\s+(?:permit|authori[sz]ation|eligibility)|"
    r"eligib(?:le|ility)\s+to\s+work|legally\s+(?:able|allowed|authori[sz]ed)|citizenship|\bcitizen\b",
    re.I,
)
_SPONSOR_LABEL_RE = re.compile(r"sponsor|\bvisa\b", re.I)
_SALARY_LABEL_RE = re.compile(r"salary|compensation|pay\s+expectation|desired\s+pay|\brate\b", re.I)
_EEO_LABEL_RE = re.compile(r"gender|\bsex\b|\brace\b|ethnic|veteran|disabilit|sexual\s+orientation|pronoun", re.I)
_DECLINE_RE = re.compile(r"decline|prefer not|don'?t wish|do not wish|not to (?:say|disclose|answer)|"
                         r"choose not|rather not|i don'?t want", re.I)
APPLIED_STATUSES = {
    ApplicationStatus.APPROVED.value, ApplicationStatus.SUBMITTING.value, ApplicationStatus.NEEDS_HUMAN.value,
    ApplicationStatus.SUBMITTED.value, ApplicationStatus.FOLLOW_UP_DUE.value,
    ApplicationStatus.RECRUITER_RESPONSE.value, ApplicationStatus.INTERVIEW.value,
    ApplicationStatus.TECHNICAL_ASSESSMENT.value, ApplicationStatus.FINAL_INTERVIEW.value,
    ApplicationStatus.OFFER.value, ApplicationStatus.REJECTED.value,
}
JOB_VERIFY_MAX_AGE = timedelta(days=3)
DUPLICATE_WINDOW = timedelta(days=90)


def _is_sensitive(q: dict[str, Any]) -> bool:
    if q.get("sensitive"):
        return True
    if q.get("standard_key") in SENSITIVE_STANDARD_KEYS:
        return True
    if q.get("kind") in ("eeo", "consent"):
        return True
    return bool(_SENSITIVE_LABEL_RE.search(f"{q.get('label') or ''} {q.get('description') or ''}"))


def _answer_text(answer: Any) -> str:
    if answer is None:
        return ""
    if isinstance(answer, list):
        return ", ".join(str(a) for a in answer if a is not None)
    return str(answer)


def _check_sensitive_answer(issues: Issues, q: dict[str, Any], kb: KBView, loc: str) -> None:
    label = str(q.get("label") or q.get("id") or "question")
    answer = _answer_text(q.get("answer")).strip()
    source = q.get("answer_source")
    key = q.get("standard_key") or ""
    if not answer:
        return
    if source not in ALLOWED_SENSITIVE_SOURCES:
        issues.error(
            f"Sensitive answer to '{_excerpt(label, 70)}' was generated ({source or 'unknown source'}) — it must "
            "come from your profile defaults, answer bank or you", loc)
        return
    if source == "user":
        return
    defaults = kb.profile.application_defaults
    text = f"{label} {q.get('description') or ''}"
    provenance = str(q.get("provenance") or "")
    if source == "answer_bank":
        bank_keys = {a.key for a in kb.profile.answer_bank}
        ref = provenance.split(":", 1)[1] if provenance.startswith("answer_bank:") else (q.get("answer_key") or "")
        if bank_keys and ref and ref not in bank_keys and not any(ref.startswith(k) for k in bank_keys):
            issues.warning(f"Answer to '{_excerpt(label, 70)}' cites answer-bank entry '{ref}' which doesn't exist",
                           loc)
        if not bank_keys:
            issues.error(f"Answer to '{_excerpt(label, 70)}' claims an answer-bank source, but your answer bank is "
                         "empty", loc)
        return
    if key == "work_authorization" or _WORK_AUTH_LABEL_RE.search(text):
        if not (defaults.work_authorizations or defaults.citizenships):
            issues.error(f"'{_excerpt(label, 70)}' answered from the profile, but your citizenship/work "
                         "authorisation is not confirmed", loc)
    elif key == "requires_sponsorship" or _SPONSOR_LABEL_RE.search(text):
        if defaults.requires_sponsorship_outside_pakistan is None:
            issues.error(f"'{_excerpt(label, 70)}' answered from the profile, but your sponsorship need is not "
                         "confirmed (pending citizenship confirmation)", loc)
    elif key == "salary_expectation" or _SALARY_LABEL_RE.search(text):
        if not defaults.salary_expectation_notes:
            issues.error(f"'{_excerpt(label, 70)}' answered from the profile, but you haven't approved salary "
                         "expectations", loc)
    elif q.get("kind") == "eeo" or key in {"gender", "race_ethnicity", "veteran_status", "disability_status"} \
            or _EEO_LABEL_RE.search(text):
        if not (_DECLINE_RE.search(answer) or answer.strip().lower() == defaults.eeo_default.lower()):
            issues.error(f"EEO answer '{_excerpt(answer, 40)}' to '{_excerpt(label, 60)}' isn't your default "
                         f"('{defaults.eeo_default}') — only you can change it", loc)


def _check_doc_ref(
    issues: Issues, db: Session, doc_id: int | None, app: Application, kb_profile: ProfileData, label: str,
    *, required: bool,
) -> None:
    if not doc_id:
        if required:
            issues.error(f"No {label} attached to the application", label.replace(" ", "_"))
        return
    doc = db.get(Document, doc_id)
    loc = label.replace(" ", "_")
    if doc is None:
        issues.error(f"{label.capitalize()} document #{doc_id} not found", loc)
        return
    if doc.status in (DocumentStatus.SUPERSEDED.value, DocumentStatus.REJECTED.value):
        issues.error(f"{label.capitalize()} '{doc.title}' is {doc.status} — attach the current version", loc)
    if doc.application_id and doc.application_id != app.id:
        issues.warning(f"{label.capitalize()} '{doc.title}' belongs to another application", loc)
    elif doc.job_id and doc.job_id != app.job_id:
        issues.warning(f"{label.capitalize()} '{doc.title}' was generated for a different job", loc)
    status = doc.qa_status
    report = doc.qa_report or {}
    if status in (None, "", QAStatus.PENDING.value):
        report = qa_document(db, doc, kb_profile)
        status = report["status"]
    counts = report.get("counts") or {}
    if status == QAStatus.FAILED.value:
        issues.error(f"{label.capitalize()} '{doc.title}' failed QA ({counts.get('error', '?')} errors) — see the "
                     "document's QA report", loc)
    elif status == QAStatus.WARNINGS.value:
        issues.warning(f"{label.capitalize()} '{doc.title}' passed QA with {counts.get('warning', '?')} warnings",
                       loc)


def _norm_title(t: str | None) -> str:
    t = (t or "").lower()
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)
    t = re.sub(r"[^a-z0-9+ ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _check_duplicates(issues: Issues, db: Session, app: Application, job: Job | None, now: datetime) -> None:
    if job is None:
        return
    related_ids = {job.id}
    if job.duplicate_of_id:
        related_ids.add(job.duplicate_of_id)
    related_ids.update(db.scalars(select(Job.id).where(Job.duplicate_of_id == job.id)).all())
    if job.duplicate_of_id:
        related_ids.update(db.scalars(select(Job.id).where(Job.duplicate_of_id == job.duplicate_of_id)).all())
    if job.fingerprint:
        related_ids.update(db.scalars(select(Job.id).where(Job.fingerprint == job.fingerprint)).all())
    related_ids.discard(job.id)
    if related_ids:
        dup = db.scalar(select(Application).where(
            Application.job_id.in_(related_ids), Application.id != app.id,
            Application.status != ApplicationStatus.DISCARDED.value))
        if dup is not None:
            issues.error(f"Duplicate: the same job (canonical posting) already has application #{dup.id} "
                         f"({dup.status})", "duplicate")
    conds = []
    if app.company_id or job.company_id:
        conds.append(Application.company_id == (app.company_id or job.company_id))
    q = select(Application, Job).join(Job, Job.id == Application.job_id).where(Application.id != app.id)
    if conds:
        q = q.where(or_(*conds, Job.company_name == job.company_name))
    else:
        q = q.where(Job.company_name == job.company_name)
    this_title = _norm_title(job.title)
    for other, other_job in db.execute(q).all():
        if other_job.id in related_ids:
            continue
        similarity = fuzz.token_set_ratio(this_title, _norm_title(other_job.title))
        if similarity < 85:
            continue
        when = other.submitted_at or other.updated_at or other.created_at
        if other.status in APPLIED_STATUSES and when and when >= now - DUPLICATE_WINDOW:
            issues.warning(
                f"Possible duplicate: you applied to '{other_job.title}' at {other_job.company_name} "
                f"(application #{other.id}, {other.status}) within the last 90 days", "duplicate")
        elif other.status == ApplicationStatus.NEEDS_REVIEW.value:
            issues.warning(f"A similar application ('{other_job.title}', #{other.id}) is also awaiting review",
                           "duplicate")


def qa_application(db: Session, app: Application, profile: ProfileData, *, llm: Any = None) -> dict[str, Any]:
    """QA a prepared application (answers, documents, duplicates, freshness). Sets app.qa_status/qa_report.
    ``llm`` is accepted for signature symmetry; application answers are checked deterministically."""
    kb = kb_view(profile)
    issues = Issues()
    now = datetime.now(UTC)
    job = db.get(Job, app.job_id) if app.job_id else None
    company = db.get(Company, app.company_id) if app.company_id else (
        db.get(Company, job.company_id) if job and job.company_id else None)
    context_text = "\n".join(x for x in [job.description_text if job else "", job.title if job else ""] if x)
    extra_orgs = {x for x in [job.company_name if job else None, company.name if company else None] if x}

    # -- job freshness ----------------------------------------------------------------------------------
    if job is None:
        issues.error("Application has no job", "job")
    else:
        if not job.is_active or job.closed_at is not None:
            issues.error("The job posting is no longer active", "job")
        if job.last_verified_at is None:
            issues.warning("The job has never been verified as still open", "job")
        elif now - job.last_verified_at > JOB_VERIFY_MAX_AGE:
            days = (now - job.last_verified_at).days
            issues.warning(f"The job was last verified as open {days} days ago — re-verify before submitting", "job")
        if job.deadline and job.deadline < now:
            issues.error(f"The application deadline passed on {job.deadline:%Y-%m-%d}", "job")

    # -- questions ----------------------------------------------------------------------------------------
    questions = [q for q in (app.questions or []) if isinstance(q, dict)]
    unresolved = 0
    needs_cover_letter = False
    for q in questions:
        qid = str(q.get("id") or q.get("label") or "?")
        loc = f"question:{qid}"
        label = str(q.get("label") or qid)
        answer = q.get("answer")
        answer_text = _answer_text(answer).strip()
        qtype = q.get("type") or "text"
        if q.get("needs_user_input"):
            unresolved += 1
            issues.warning(f"Awaiting your answer: '{_excerpt(label, 80)}'", loc)
            continue
        if qtype == "file" or q.get("kind") == "document":
            key = q.get("standard_key")
            if key == "cover_letter" and q.get("required"):
                needs_cover_letter = True
            if key == "resume" and q.get("required") and not app.cv_document_id:
                issues.error("Résumé upload is required but no CV document is attached", loc)
            continue
        if qtype == "hidden":  # set by the page's own scripts (e.g. latitude from a location picker), never typed
            continue
        if q.get("required") and not answer_text:
            issues.error(f"Required question unanswered and not flagged for you: '{_excerpt(label, 80)}'", loc)
            continue
        if not answer_text:
            continue
        options = [str(o).strip().lower() for o in (q.get("options") or []) if str(o).strip()]
        if options and qtype in ("select", "radio", "multiselect", "checkbox"):
            chosen = answer if isinstance(answer, list) else [answer]
            for c in chosen:
                if str(c).strip().lower() not in options:
                    issues.error(f"Answer '{_excerpt(str(c), 40)}' is not one of the allowed options for "
                                 f"'{_excerpt(label, 60)}'", loc)
        if _is_sensitive(q):
            _check_sensitive_answer(issues, q, kb, loc)
            continue
        key = q.get("standard_key")
        if key == "email" and answer_text.lower() != kb.email:
            issues.error(f"Email answer '{answer_text}' doesn't match your profile", loc)
        elif key == "phone" and _digits(answer_text)[-9:] != kb.phone_digits[-9:]:
            issues.error(f"Phone answer '{answer_text}' doesn't match your profile", loc)
        elif key in ("first_name", "last_name", "full_name"):
            if _norm_text(answer_text) not in _norm_text(kb.profile.cv.basics.name):
                issues.error(f"Name answer '{answer_text}' doesn't match your profile", loc)
        elif key in ("linkedin", "github", "website", "portfolio"):
            if _norm_url(answer_text) not in kb.link_urls:
                issues.error(f"Link answer '{answer_text}' is not one of your profile links", loc)
        elif q.get("answer_source") in ("llm", None) or qtype in ("textarea", "text"):
            if qtype == "textarea" or _word_count(answer_text) > 12:
                check_text(issues, answer_text, kb, location=loc, mode="answer", context_text=context_text,
                           extra_orgs=extra_orgs)
                if _word_count(answer_text) > 400:
                    issues.warning(f"Answer to '{_excerpt(label, 60)}' is {_word_count(answer_text)} words", loc)
    if unresolved != (app.unresolved_count or 0):
        issues.info(f"unresolved_count is {app.unresolved_count} but {unresolved} question(s) need your input",
                    "questions")

    # -- documents ------------------------------------------------------------------------------------------
    _check_doc_ref(issues, db, app.cv_document_id, app, profile, "CV", required=True)
    _check_doc_ref(issues, db, app.cover_letter_document_id, app, profile, "cover letter",
                   required=needs_cover_letter)

    # -- duplicates -------------------------------------------------------------------------------------------
    _check_duplicates(issues, db, app, job, now)

    report = build_report(issues, target={"type": "application", "id": app.id}, unresolved_questions=unresolved)
    _persist(db, app, report)
    return report


# ---------------------------------------------------------------------------------------------------
# Task handlers
# ---------------------------------------------------------------------------------------------------


def _fact_check_llm(ctx: TaskContext) -> Any:
    try:
        llm = ctx.llm
        return llm if llm.available() else None
    except Exception:  # noqa: BLE001
        return None


def _summary(report: dict[str, Any]) -> str:
    c = report.get("counts") or {}
    return f"{report['status']} ({c.get('error', 0)} errors, {c.get('warning', 0)} warnings)"


def _level(report: dict[str, Any]) -> str:
    return {"passed": "success", "warnings": "info", "failed": "warn"}.get(report["status"], "info")


@task(kinds.QA_DOCUMENT, agent="qa", concurrency=3, timeout_s=300)
def qa_document_task(ctx: TaskContext, payload: dict) -> dict:
    """Quality-check a generated document (fabrication, contact details, slop, length)."""
    document_id = int(payload.get("document_id") or 0)
    llm = _fact_check_llm(ctx)
    with ctx.session() as s:
        doc = s.get(Document, document_id)
        if doc is None:
            raise PermanentError(f"document {document_id} not found")
        report = qa_document(s, doc, get_profile(s), llm=llm)
        title = doc.title
    ctx.log(f"QA {_summary(report)}: {title}", level=_level(report), entity_type="document",
            entity_id=document_id)
    return {"document_id": document_id, "status": report["status"], "counts": report["counts"]}


@task(kinds.QA_OUTREACH, agent="qa", concurrency=3, timeout_s=300)
def qa_outreach_task(ctx: TaskContext, payload: dict) -> dict:
    """Quality-check an outreach draft (evidence, recipient, claims, spam heuristics)."""
    outreach_id = int(payload.get("outreach_id") or 0)
    llm = _fact_check_llm(ctx)
    with ctx.session() as s:
        msg = s.get(OutreachMessage, outreach_id)
        if msg is None:
            raise PermanentError(f"outreach {outreach_id} not found")
        report = qa_outreach(s, msg, get_profile(s), llm=llm)
    ctx.log(f"QA {_summary(report)}: outreach #{outreach_id}", level=_level(report), entity_type="outreach",
            entity_id=outreach_id)
    return {"outreach_id": outreach_id, "status": report["status"], "counts": report["counts"]}


@task(kinds.QA_APPLICATION, agent="qa", concurrency=3, timeout_s=300)
def qa_application_task(ctx: TaskContext, payload: dict) -> dict:
    """Quality-check a prepared application (answers provenance, documents, duplicates, freshness)."""
    application_id = int(payload.get("application_id") or 0)
    with ctx.session() as s:
        app = s.get(Application, application_id)
        if app is None:
            raise PermanentError(f"application {application_id} not found")
        report = qa_application(s, app, get_profile(s))
        label = f"{app.job.title} at {app.job.company_name}" if app.job else f"application #{application_id}"
    ctx.log(f"QA {_summary(report)}: {label}", level=_level(report), entity_type="application",
            entity_id=application_id)
    return {"application_id": application_id, "status": report["status"], "counts": report["counts"]}


__all__ = [
    "FactCheckResult",
    "Issues",
    "build_report",
    "check_text",
    "error_messages",
    "fact_check",
    "kb_view",
    "qa_application",
    "qa_document",
    "qa_outreach",
]
