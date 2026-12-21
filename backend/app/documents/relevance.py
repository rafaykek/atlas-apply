"""Job ↔ CV relevance scoring used for deterministic tailoring (and as a hint for the LLM).

Text is mapped to *concepts* (synonym groups: "LLM" ~ "large language models" ~ "GenAI"; "k8s" ~
"Kubernetes") so a job that says "retrieval-augmented generation" ranks the candidate's "RAG" bullets first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

CONCEPTS: dict[str, list[str]] = {
    "python": [r"\bpython\b"],
    "typescript": [r"\btypescript\b", r"\bjavascript\b", r"javascript/typescript"],
    "node": [r"\bnode(?:\.js|js)?\b"],
    "react": [r"\breact\b"],
    "llm": [r"\bllms?\b", r"large language models?", r"\bgen(?:erative)? ?ai\b", r"\bgpt\b", r"foundation models?",
            r"\bopenai\b", r"\bclaude\b", r"\banthropic\b", r"\bgemini\b"],
    "agents": [r"\bagent(?:s|ic)?\b", r"multi-agent", r"\bagentic\b"],
    "rag": [r"\brag\b", r"retrieval[- ]augmented", r"\bretrieval\b", r"\bembeddings?\b", r"semantic search"],
    "vector_db": [r"\bfaiss\b", r"\bchromadb\b", r"\bpinecone\b", r"\bweaviate\b", r"\bqdrant\b", r"\bpgvector\b",
                  r"vector (?:database|store|db|search)s?"],
    "langchain": [r"\blangchain\b"],
    "langgraph": [r"\blanggraph\b"],
    "mcp": [r"\bmcp\b", r"model context protocol"],
    "prompting": [r"\bprompt(?:ing|s| engineering)?\b", r"context engineering"],
    "automation": [r"\bautomat(?:e|ed|es|ing|ion)\b", r"\bworkflows?\b", r"\bn8n\b", r"\bzapier\b"],
    "fine_tuning": [r"fine[- ]?tun(?:e|ed|ing)", r"\brlhf\b", r"\blora\b", r"\bpeft\b", r"post-training"],
    "evaluation": [r"\bevals?\b", r"\bevaluation\b", r"\bbenchmarks?\b"],
    "deep_learning": [r"deep learning", r"neural networks?", r"\btransformers?\b", r"\bcnns?\b", r"\bgans?\b",
                      r"\bvaes?\b", r"\bpytorch\b", r"\btensorflow\b", r"model development"],
    "computer_vision": [r"computer vision", r"\byolo\b", r"\bopencv\b", r"image processing", r"\bvision\b",
                        r"\bocr\b", r"\bvideo\b", r"\bimage\b"],
    "ml": [r"machine learning", r"\bml\b", r"\bmlops\b", r"\bdata science\b"],
    "azure": [r"\bazure\b"],
    "gcp": [r"\bgcp\b", r"google cloud"],
    "cloud": [r"\bcloud\b", r"\baws\b", r"\bazure\b", r"\bgcp\b", r"\bserverless\b"],
    "docker": [r"\bdocker\b", r"\bcontaineri[sz](?:ed|ation)\b", r"\bcontainers?\b"],
    "kubernetes": [r"\bkubernetes\b", r"\bk8s\b"],
    "cicd": [r"ci/cd", r"\bcicd\b", r"continuous (?:integration|delivery|deployment)", r"deployment automation",
             r"\bdevops\b"],
    "infrastructure": [r"\binfrastructure\b", r"multi-tenan", r"\bvnet\b", r"\bsoc ?2\b", r"\buptime\b",
                       r"\breliab", r"\bscalab", r"\bproduction\b"],
    "databases": [r"\bpostgres(?:ql)?\b", r"\bmysql\b", r"\bsql\b", r"\bdatabases?\b"],
    "performance": [r"\blatency\b", r"\bthroughput\b", r"\bperformance\b", r"\bparallel", r"\boptimi[sz]",
                    r"\bconcurren"],
    "fullstack": [r"full[- ]stack", r"\bfront[- ]?end\b", r"\bdashboards?\b", r"\bweb app"],
    "backend": [r"\bback[- ]?end\b", r"\bapis?\b", r"\bmicroservices?\b", r"\bfastapi\b", r"distributed systems?",
                r"system architecture", r"\barchitect"],
    "data_pipelines": [r"data (?:pipelines?|ingestion|processing)", r"\betl\b", r"\bingestion\b", r"\bpipelines?\b"],
    "realtime": [r"real[- ]time", r"\bwebsockets?\b", r"\bstreaming\b"],
    "search": [r"\bsearch\b", r"\branking\b", r"\brelevance\b"],
    "chatbots": [r"\bchatbots?\b", r"\bconversational\b", r"\bassistants?\b", r"\bcopilots?\b"],
    "documents": [r"document (?:processing|understanding|ai|extraction)", r"\bpdfs?\b", r"\bextraction\b",
                  r"\bunstructured\b", r"\bemails?\b", r"\bspreadsheets?\b"],
    "enterprise": [r"\benterprise\b", r"\bb2b\b", r"\bclients?\b", r"\bcustomers?\b", r"\bsaas\b"],
    "insurance": [r"\binsur(?:ance|tech)\b", r"\bunderwriting\b", r"\bbrokers?\b", r"\bfintech\b"],
    "teaching": [r"\bteach", r"\btraining\b", r"\bmentor", r"\bcourse\b", r"\binstructor\b", r"\bworkshops?\b"],
    "research": [r"\bresearch\b", r"\bpaper\b", r"\bpublications?\b"],
    "speech": [r"\btts\b", r"text-to-speech", r"\bspeech\b", r"\bvoice\b", r"\baudio\b"],
    "security": [r"\bsecurity\b", r"\bencrypt", r"\bsoc ?2\b", r"\bcompliance\b", r"\bvnet\b", r"managed identity"],
    "devtools": [r"developer (?:tools|tooling|experience|productivity|infrastructure)", r"\bdevtools?\b", r"\bcli\b",
                 r"\bsdks?\b", r"claude code", r"\bcursor\b", r"\bcopilot\b", r"\bharness\b"],
    "memory": [r"\bmemory\b", r"context (?:window|management|planner)"],
    "crm": [r"\bcrm\b", r"lead management", r"\btickets?\b", r"customer support"],
    "git": [r"\bgit\b", r"\bgithub\b"],
}
# Generic concepts carry less signal than specific technologies.
CONCEPT_WEIGHT = {"enterprise": 0.5, "automation": 0.7, "performance": 0.7, "infrastructure": 0.7, "cloud": 0.6,
                  "ml": 0.6, "backend": 0.8, "search": 0.6, "computer_vision": 0.9, "data_pipelines": 0.8}
ROLE_FAMILY_CONCEPTS: dict[str, list[str]] = {
    "ai_engineer": ["llm", "agents", "rag", "langgraph", "langchain", "mcp", "prompting", "evaluation"],
    "llm_engineer": ["llm", "agents", "rag", "fine_tuning", "evaluation", "prompting"],
    "applied_ai": ["llm", "agents", "rag", "evaluation", "enterprise"],
    "ml_engineer": ["ml", "deep_learning", "fine_tuning", "evaluation", "computer_vision", "python"],
    "data_scientist": ["ml", "deep_learning", "evaluation", "python", "research"],
    "backend": ["python", "backend", "databases", "infrastructure", "performance", "cloud"],
    "fullstack": ["fullstack", "react", "typescript", "node", "backend"],
    "platform": ["infrastructure", "cloud", "kubernetes", "docker", "cicd", "devtools"],
    "devops": ["infrastructure", "cloud", "kubernetes", "docker", "cicd"],
    "solutions": ["enterprise", "llm", "teaching", "automation"],
    "forward_deployed": ["enterprise", "llm", "agents", "automation", "teaching"],
}
_COMPILED = {k: [re.compile(p, re.I) for p in pats] for k, pats in CONCEPTS.items()}


def concepts(text: str) -> dict[str, int]:
    """concept -> number of matches in ``text``."""
    out: dict[str, int] = {}
    for key, pats in _COMPILED.items():
        n = sum(len(p.findall(text or "")) for p in pats)
        if n:
            out[key] = n
    return out


@dataclass
class JobProfile:
    weights: dict[str, float] = field(default_factory=dict)  # concept -> importance
    keywords: list[str] = field(default_factory=list)  # literal skills named by the job (lower-case)
    required: list[str] = field(default_factory=list)
    nice: list[str] = field(default_factory=list)

    def top(self, n: int = 12) -> list[str]:
        return [k for k, _ in sorted(self.weights.items(), key=lambda kv: -kv[1])[:n]]


def _skill_lists(job: Any) -> tuple[list[str], list[str]]:
    required = [str(s) for s in (getattr(job, "skills_required", None) or [])]
    nice = [str(s) for s in (getattr(job, "skills_nice", None) or [])]
    if not required and not nice:
        try:  # intel engineer's extractor, when available
            from app.intel.skills import extract_skills

            req, nic = extract_skills(f"{getattr(job, 'title', '')}\n{getattr(job, 'description_text', '')}")
            required, nice = [str(s) for s in req], [str(s) for s in nic]
        except Exception:  # noqa: BLE001 - ImportError or extractor failure: fall back to concepts only
            pass
    return required, nice


def job_profile(job: Any) -> JobProfile:
    title = getattr(job, "title", "") or ""
    desc = getattr(job, "description_text", "") or ""
    required, nice = _skill_lists(job)
    w: dict[str, float] = {}

    def add(text: str, factor: float, cap: int = 3) -> None:
        for key, n in concepts(text).items():
            w[key] = w.get(key, 0.0) + factor * (1 + 0.35 * (min(n, cap) - 1))

    add(title, 3.0, cap=1)
    for s in required:
        add(s, 3.0, cap=1)
    for s in nice:
        add(s, 1.8, cap=1)
    add(desc, 1.0)
    family = (getattr(job, "role_family", None) or "").lower()
    for key in ROLE_FAMILY_CONCEPTS.get(family, []):
        w[key] = w.get(key, 0.0) + 1.5
    keywords = [s.lower() for s in [*required, *nice] if s and len(s) <= 40]
    return JobProfile(weights=w, keywords=keywords, required=required, nice=nice)


def score_text(text: str, jp: JobProfile, extra_skills: list[str] | None = None) -> float:
    found = concepts(f"{text}\n{' '.join(extra_skills or [])}")
    score = sum(jp.weights.get(k, 0.0) * CONCEPT_WEIGHT.get(k, 1.0) for k in found)
    low = (text or "").lower() + " " + " ".join(s.lower() for s in extra_skills or [])
    for kw in jp.keywords:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low):
            score += 2.0
    return round(score, 3)


def matched_keywords(text: str, jp: JobProfile) -> list[str]:
    low = (text or "").lower()
    hits = [kw for kw in jp.keywords if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low)]
    hits += [k for k in concepts(text) if jp.weights.get(k, 0) >= 2.5 and k not in hits]
    return hits[:6]
