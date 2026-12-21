"""Agent 3 — Career Matching.

``match.job`` {job_id, force?}

1. Heuristic match (always): ``app.intel.scoring.heuristic_match`` (deterministic; a built-in fallback
   with the same contract is used while that module is unavailable).
2. Claude evaluation when Claude is configured, the heuristic score ≥ ``ScoringPrefs.llm_eval_min_heuristic``
   and fewer than ``BudgetPrefs.max_llm_jobs_per_day`` jobs were evaluated today — ``force`` bypasses the
   threshold and the daily job cap (USD budgets still apply inside the LLM client). The structured output
   is validated against the knowledge base and the posting (skills, quotes, numbers) before use, and an
   unchanged job is never re-sent to Claude (the evaluation is cached by an input hash).
3. Scores are combined (weighted dimensions + holistic fit, blended with the heuristic), priority and
   recommendation come from ``compute_priority`` / ``recommendation_for``; the stage becomes
   ``high_priority`` or ``qualified``; a notification is raised for top opportunities; finally
   ``pipeline.on_job_scored`` triggers research / preparation.

Claude problems never fail the job: ``LLMNotConfigured`` / ``BudgetExceeded`` / refusals keep the
heuristic result (transient errors are retried first, then fall back too).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents.prompts import matching as P
from app.core.activity import notify
from app.core.settings_store import (
    BudgetPrefs,
    CompensationPrefs,
    ModelPrefs,
    NotificationPrefs,
    ScoringPrefs,
    SearchPrefs,
    get_section,
)
from app.core.untrusted import scan_for_injection, wrap
from app.llm.client import BudgetExceeded, LLMNotConfigured
from app.models import Company, Job, JobCategory, JobStage, LLMCall, Recommendation, RiskLevel, Severity
from app.orchestrator import kinds, pipeline
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, PermanentError, TaskCancelled
from app.orchestrator.registry import task
from app.profile.schema import ProfileData
from app.profile.service import (
    FactIndex,
    build_fact_index,
    get_profile,
    get_profile_version,
    unverified_numbers,
)

log = logging.getLogger("atlas.agents.matching")

AGENT = "matching"
MAX_ATTEMPTS = 3
EVAL_PURPOSE_PREFIX = "match.evaluate:"

# Blend constants. The LLM score mixes the weighted per-dimension scores (structured, comparable across
# jobs) with Claude's holistic fit; the final score keeps a 20% deterministic anchor so a single model
# judgement can't swing a job across thresholds on its own.
LLM_DIMENSIONS_SHARE = 0.7
LLM_OVERALL_SHARE = 0.3
LLM_BLEND = 0.8

# Stages this agent may move; anything else (filtered_out / skipped by the user / expired / duplicate /
# discovered) keeps its stage even when a forced rescore updates the scores.
SCORABLE_STAGES = {JobStage.RESEARCHING.value, JobStage.QUALIFIED.value, JobStage.HIGH_PRIORITY.value}
INACTIVE_STAGES = {JobStage.FILTERED_OUT.value, JobStage.SKIPPED.value, JobStage.EXPIRED.value, JobStage.DUPLICATE.value}

CATEGORY_LABELS = {
    JobCategory.RELOCATION_VISA.value: "relocation + visa",
    JobCategory.REMOTE_TO_RELOCATION.value: "remote → relocation",
    JobCategory.REMOTE_PK_ELIGIBLE.value: "international remote, Pakistan-eligible",
    JobCategory.CONTRACTOR.value: "international contractor",
    JobCategory.REMOTE_UNCLEAR.value: "remote, eligibility unclear",
    JobCategory.LOCAL_INTL_COMP.value: "local, international pay",
    JobCategory.NOT_ELIGIBLE.value: "not eligible",
    JobCategory.UNCLASSIFIED.value: "unclassified",
}
RELOCATION_CATEGORIES = {JobCategory.RELOCATION_VISA.value, JobCategory.REMOTE_TO_RELOCATION.value}
REMOTE_CATEGORIES = {JobCategory.REMOTE_PK_ELIGIBLE.value, JobCategory.CONTRACTOR.value, JobCategory.REMOTE_UNCLEAR.value}


# ---------------------------------------------------------------------------------------------------
# Scoring engine (app.intel.scoring, with a deterministic fallback implementing the same contract)
# ---------------------------------------------------------------------------------------------------


@dataclass
class ScoringAPI:
    heuristic_match: Callable[..., Any]
    compute_priority: Callable[..., Any]
    recommendation_for: Callable[..., Any]
    source: str


def load_scoring() -> ScoringAPI:
    """``app.intel.scoring`` functions, falling back per function to the built-in implementations."""
    try:
        mod: Any = importlib.import_module("app.intel.scoring")
    except ImportError:
        mod = None
    hm = getattr(mod, "heuristic_match", None)
    cp = getattr(mod, "compute_priority", None)
    rf = getattr(mod, "recommendation_for", None)
    source = "app.intel.scoring" if hm and cp and rf else ("partial-fallback" if mod else "fallback")
    return ScoringAPI(hm or fallback_heuristic_match, cp or fallback_compute_priority,
                      rf or fallback_recommendation_for, source)


@dataclass
class Heuristic:
    score: float
    dimensions: list[dict[str, Any]]
    strengths: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    summary: str = ""


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    return {}


def _clamp(x: Any, lo: float = 0.0, hi: float = 100.0) -> float:
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return lo


def normalize_match(result: Any) -> Heuristic:
    dims = []
    for d in _get(result, "dimensions", []) or []:
        dd = _as_dict(d)
        if dd.get("key"):
            dims.append({"key": str(dd["key"]), "label": str(dd.get("label") or P.DIMENSION_LABELS.get(dd["key"], dd["key"])),
                         "score": round(_clamp(dd.get("score")), 1), "note": dd.get("note") or None})
    return Heuristic(
        score=round(_clamp(_get(result, "score", 0)), 1),
        dimensions=dims,
        strengths=[str(x) for x in _get(result, "strengths", []) or []],
        concerns=[str(x) for x in _get(result, "concerns", []) or []],
        matched_skills=[str(x) for x in _get(result, "matched_skills", []) or []],
        missing_skills=[str(x) for x in _get(result, "missing_skills", []) or []],
        summary=str(_get(result, "summary", "") or ""),
    )


# ---- fallback heuristic ----------------------------------------------------------------------------

_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "model context protocol": ("mcp",),
    "postgresql": ("postgres",),
    "kubernetes": ("k8s",),
    "javascript/typescript": ("javascript", "typescript", "js", "ts"),
    "node.js": ("node", "nodejs"),
    "rag": ("retrieval-augmented generation", "retrieval augmented generation"),
    "fine-tuning": ("fine tuning", "finetuning"),
    "multi-agent architectures": ("multi-agent", "multi-agent systems", "ai agents", "agents", "llm agents"),
    "agentic ai systems": ("agentic ai", "ai agents", "agents", "agentic systems"),
    "openai": ("openai api",),
    "claude": ("anthropic", "anthropic claude"),
    "ci/cd": ("cicd", "continuous integration"),
    "gcp": ("google cloud", "google cloud platform"),
    "azure": ("microsoft azure",),
    "transformers": ("hugging face transformers",),
    "prompt engineering": ("prompting",),
}

_THEMES = {
    "LLM applications": r"\bllms?\b|large language model|generative ai|\bgen ?ai\b|\bgpt|prompt",
    "AI agents": r"agentic|\bagents?\b|multi-agent|langgraph|autonomous",
    "retrieval/RAG": r"\brag\b|retrieval|vector (?:db|database|store|search)|embeddings?|semantic search",
    "computer vision": r"computer vision|\bimages?\b|\bvideo\b|\byolo|opencv|object detection",
    "cloud deployment": r"mlops|deploy|model serving|kubernetes|docker|azure|\baws\b|\bgcp\b|cloud",
    "full-stack": r"full[- ]stack|\breact\b|front[- ]?end|typescript|node",
    "data pipelines": r"data pipelines?|\betl\b|ingestion|streaming|real[- ]time",
    "automation": r"automation|workflows?|\bn8n\b",
    "model training": r"fine[- ]?tun|rlhf|model training|training models|pytorch",
}
_INDUSTRIES = {
    "insurance": r"insur|underwrit|broker",
    "enterprise software": r"enterprise|\bb2b\b|\bsaas\b",
    "education": r"edtech|education|learning platform|course",
    "aerospace": r"aerospace|satellite",
    "sports": r"\bsports?\b|cricket",
    "customer operations": r"\bcrm\b|customer support|help ?desk|customer service",
    "developer tools": r"developer tools|devtools|developer platform|developer infrastructure",
    "automation": r"automation platform|workflow automation|\bautomation\b",
}
_SENIORITY_SCORES = {"intern": 20, "junior": 72, "mid": 95, "senior": 66, "lead": 40, "staff": 30,
                     "principal": 20, "manager": 25, "unknown": 65}


def _rx(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w+#]){re.escape(term)}(?![\w+#])", re.I)


class _KB:
    """Lower-cased skill vocabulary + text corpus of the knowledge base."""

    def __init__(self, profile: ProfileData):
        self.index: FactIndex = build_fact_index(profile)
        self.corpus = self.index.text_corpus.lower() + "\n" + json.dumps(profile.positioning).lower()
        skills: dict[str, str] = {}
        for s in self.index.skills:
            skills[s] = s
            for part in s.split("/"):
                skills.setdefault(part.strip(), s)
            for alias in _SKILL_ALIASES.get(s, ()):
                skills.setdefault(alias, s)
        self.skills = skills  # alias/lower name -> canonical lower KB skill

    def has(self, skill: str) -> bool:
        key = skill.strip().lower()
        if not key:
            return False
        if key in self.skills or key.rstrip("s") in self.skills:
            return True
        return bool(_rx(key).search(self.corpus))

    def display(self, skill: str) -> str:
        return skill.strip()


def _candidate_years(profile: ProfileData) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)\+?\s*years", profile.cv.summary or "")
    if m:
        return float(m.group(1))
    months = 0
    for e in profile.cv.experience:
        if e.employment_type != "full_time":
            continue
        try:
            sy, sm = (int(x) for x in e.start.split("-")[:2])
            end = e.end or datetime.now(UTC).strftime("%Y-%m")
            ey, em = (int(x) for x in end.split("-")[:2])
            months += max(0, (ey - sy) * 12 + em - sm + 1)
        except ValueError:
            continue
    return round(months / 12, 1)


def _skill_list(values: Any) -> list[str]:
    out = []
    for v in values or []:
        name = v.get("name") if isinstance(v, dict) else v
        if isinstance(name, str) and name.strip():
            out.append(name.strip())
    return out


def fallback_heuristic_match(job: Job, profile: ProfileData, search: SearchPrefs, weights: dict[str, float]) -> Heuristic:
    """Deterministic candidate↔job fit (used only while ``app.intel.scoring`` is unavailable)."""
    from app.agents.company_intel import extract_tech  # local: avoid import cycles at module load

    kb = _KB(profile)
    text = f"{job.title}\n{job.description_text or ''}"
    low = text.lower()
    required = _skill_list(job.skills_required)
    nice = _skill_list(job.skills_nice)
    if not required and not nice:
        required = extract_tech(text)[:20]
    req_hit = [s for s in required if kb.has(s)]
    nice_hit = [s for s in nice if kb.has(s)]
    dims: dict[str, tuple[float, str]] = {}

    if required or nice:
        cov_req = len(req_hit) / len(required) if required else 0.6
        cov_nice = len(nice_hit) / len(nice) if nice else cov_req
        tech = 20 + 80 * (0.75 * cov_req + 0.25 * cov_nice)
        dims["technical"] = (tech, f"{len(req_hit)}/{len(required)} required and {len(nice_hit)}/{len(nice)} "
                                   "preferred skills found in the knowledge base")
    else:
        dims["technical"] = (50, "posting lists no recognisable skills")

    years = _candidate_years(profile)
    ymin, ymax = job.years_experience_min, job.years_experience_max
    if ymin is None:
        exp, note = 70.0, f"no years requirement stated; candidate states {years:g}+ years"
    elif years >= ymin:
        exp = 92.0 if (ymax is None or years <= ymax + 2) else 75.0
        note = f"requires {ymin:g}+ years; candidate states {years:g}+"
    else:
        exp = max(10.0, 92 - (ymin - years) * 22)
        note = f"requires {ymin:g}+ years; candidate states {years:g}+ (gap {ymin - years:g})"
    dims["experience"] = (exp, note)

    sen = (job.seniority or "unknown").lower()
    sen_score = float(_SENIORITY_SCORES.get(sen, 60))
    if sen not in [s.lower() for s in search.acceptable_seniority]:
        sen_score = min(sen_score, 35.0)
    dims["seniority"] = (sen_score, f"posting level: {sen}")

    job_themes = {t for t, rx in _THEMES.items() if re.search(rx, low)}
    kb_themes = {t for t, rx in _THEMES.items() if re.search(rx, kb.corpus)}
    shared = sorted(job_themes & kb_themes)
    if job_themes:
        dims["projects"] = (40 + 60 * len(shared) / len(job_themes),
                            f"relevant work in: {', '.join(shared) or 'none of the posting themes'}")
    else:
        dims["projects"] = (55, "posting themes unclear")

    job_ind = {i for i, rx in _INDUSTRIES.items() if re.search(rx, low)}
    kb_ind = {i for i, rx in _INDUSTRIES.items() if re.search(rx, kb.corpus)}
    ind_shared = sorted(job_ind & kb_ind)
    dims["industry"] = ((min(95, 55 + 15 * len(ind_shared)), f"domain overlap: {', '.join(ind_shared)}")
                        if job_ind else (60, "no specific domain requirement detected"))

    edu = (job.education_requirement or "").lower()
    if not edu:
        dims["education"] = (75, "no explicit degree requirement")
    elif re.search(r"ph\.?d|doctorate", edu):
        dims["education"] = (35, "PhD requested; candidate holds a BS")
    elif re.search(r"master|m\.?sc|\bms\b", edu):
        dims["education"] = (60, "master's requested; candidate holds a BS in AI")
    else:
        dims["education"] = (95, "bachelor's-level requirement met (BS Artificial Intelligence)")

    elig = {"yes": 95, "likely": 80, "unclear": 55, "no": 10}.get((job.pakistan_eligible or "unclear").lower(), 55)
    if job.category == JobCategory.RELOCATION_VISA.value:
        elig = max(elig, 90)
    langs = [lang.lower() for lang in search.languages]
    lang_req = re.findall(r"(?:fluent|fluency|native|proficient|proficiency)[^.]{0,30}?\b(german|dutch|french|swedish|"
                          r"danish|finnish|spanish|italian|japanese|portuguese|polish|norwegian)\b", low)
    missing_lang = sorted({lang for lang in lang_req if lang not in langs})
    if missing_lang:
        elig -= 40
    dims["language_location"] = (_clamp(elig), f"Pakistan eligibility: {job.pakistan_eligible}"
                                 + (f"; requires {', '.join(missing_lang)}" if missing_lang else ""))

    total_w = sum(w for k, w in weights.items() if k in dims) or 1.0
    score = sum(dims[k][0] * w for k, w in weights.items() if k in dims) / total_w
    dimensions = [
        {"key": k, "label": P.DIMENSION_LABELS.get(k, k), "score": round(_clamp(v), 1), "note": n}
        for k, (v, n) in dims.items() if k in weights
    ]
    strengths = [f"{d['label']}: {d['note']}" for d in dimensions if d["score"] >= 80]
    concerns = [f"{d['label']}: {d['note']}" for d in dimensions if d["score"] < 50]
    missing = [s for s in required if s not in req_hit]
    return Heuristic(
        score=round(_clamp(score), 1),
        dimensions=dimensions,
        strengths=strengths,
        concerns=concerns,
        matched_skills=[*req_hit, *[s for s in nice_hit if s not in req_hit]],
        missing_skills=missing,
        summary=(f"Heuristic fit {score:.0f}/100: {len(req_hit)}/{len(required)} required skills covered; "
                 f"level {sen}; {CATEGORY_LABELS.get(job.category, job.category)}."),
    )


def _freshness(job: Job) -> tuple[float, str]:
    ref = job.posted_at or job.discovered_at
    if ref is None:
        return 40.0, "posting date unknown"
    days = (datetime.now(UTC) - ref).days
    pts = next((p for limit, p in ((3, 100), (7, 90), (14, 75), (30, 55), (45, 35)) if days <= limit), 15)
    if job.posted_at is None:
        pts -= 10
    return float(max(0, pts)), f"{days} day(s) old"


def fallback_compute_priority(job: Job, match_score: float, scoring: ScoringPrefs, comp: CompensationPrefs,
                              company: Company | None) -> tuple[float, dict[str, Any]]:
    """Objective-weighted priority (match, opportunity category, pay, company, freshness)."""
    components: dict[str, float] = {"match": _clamp(match_score)}
    notes: dict[str, str] = {}
    components["category"] = _clamp(scoring.category_values.get(job.category, 25))
    pay = job.salary_usd_annual_max or job.salary_usd_annual_min
    if pay:
        reloc = job.category in RELOCATION_CATEGORIES
        floor = comp.min_relocation_salary_usd if reloc else comp.min_remote_salary_usd
        target = comp.target_relocation_salary_usd if reloc else comp.target_remote_salary_usd
        if pay < floor:
            components["compensation"] = max(0.0, 50 * pay / floor - 10)
        elif pay < target:
            components["compensation"] = 50 + 40 * (pay - floor) / max(1.0, target - floor)
        else:
            components["compensation"] = min(100.0, 90 + 10 * (pay - target) / max(1.0, target))
        notes["compensation"] = f"USD {pay:,.0f}/yr vs target {target:,.0f}"
    else:
        components["compensation"] = 50.0
        notes["compensation"] = "salary not stated"
    if company is not None and company.quality_score is not None:
        components["company"] = _clamp(company.quality_score)
    else:
        components["company"] = 50.0
    if company is not None and any(isinstance(v, dict) and v.get("licensed") for v in (company.sponsor_status or {}).values()):
        components["company"] = min(100.0, components["company"] + 10)
        notes["company"] = "licensed visa sponsor"
    components["freshness"], notes["freshness"] = _freshness(job)
    weights = scoring.priority_weights
    total = sum(weights.get(k, 0) for k in components) or 1.0
    priority = sum(components[k] * weights.get(k, 0) for k in components) / total
    if job.scam_risk == RiskLevel.HIGH.value:
        priority *= 0.5
    elif job.scam_risk == RiskLevel.MEDIUM.value:
        priority *= 0.85
    if job.category == JobCategory.NOT_ELIGIBLE.value:
        priority = min(priority, 20.0)
    return round(_clamp(priority), 1), {
        "components": {k: round(v, 1) for k, v in components.items()},
        "weights": weights,
        "notes": notes,
    }


def fallback_recommendation_for(priority: float, match_score: float, job: Job, scoring: ScoringPrefs) -> Recommendation:
    if job.category == JobCategory.NOT_ELIGIBLE.value or job.scam_risk == RiskLevel.HIGH.value or match_score < 40:
        return Recommendation.SKIP
    if priority >= scoring.auto_prepare_min + 10 and match_score >= 75:
        return Recommendation.APPLY_NOW
    if priority >= scoring.high_priority_min:
        return Recommendation.APPLY
    if priority >= scoring.research_min - 15:
        return Recommendation.CONSIDER
    return Recommendation.SKIP


# ---------------------------------------------------------------------------------------------------
# Claude evaluation (structured output)
# ---------------------------------------------------------------------------------------------------


class DimensionAssessment(BaseModel):
    key: str = Field(description="Dimension key, verbatim from the list provided")
    score: int = Field(description="0-100 per the rubric")
    note: str = Field(description="One sentence citing the posting requirement and the knowledge-base evidence")


class VisaRelocationAssessment(BaseModel):
    sponsorship: Literal["confirmed", "likely", "possible", "not_offered", "unknown"]
    relocation: Literal["confirmed", "possible", "not_offered", "unknown"]
    pakistan_eligibility: Literal["yes", "likely", "unclear", "no"]
    evidence_quotes: list[str] = Field(description="Verbatim sentences from the posting; empty if none")
    note: str


class MatchEvaluation(BaseModel):
    dimensions: list[DimensionAssessment]
    overall_fit: int = Field(description="Holistic 0-100 competitiveness for this posting")
    seniority_fit: Literal["under_qualified", "stretch", "good_fit", "over_qualified", "unclear"]
    seniority_note: str
    strengths: list[str]
    concerns: list[str]
    matched_skills: list[str]
    missing_skills: list[str]
    main_advantage: str
    potential_concern: str
    summary: str
    recommendation_text: str
    visa_relocation: VisaRelocationAssessment
    injection_detected: bool
    red_flags: list[str]


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()


def _posting_block(job: Job) -> str:
    """All posting-derived text (untrusted) in one envelope."""
    ev = []
    for label, items in (("Visa evidence", job.visa_evidence), ("Relocation evidence", job.relocation_evidence),
                         ("Eligibility evidence", job.eligibility_evidence)):
        quotes = [str(e.get("quote")) for e in items or [] if isinstance(e, dict) and e.get("quote")]
        if quotes:
            ev.append(f"{label}: " + " | ".join(quotes[:4]))
    lines = [
        f"Title: {job.title}",
        f"Company: {job.company_name}",
        f"Location: {job.location_raw or ''}",
        f"Remote scope: {job.remote_scope or ''}",
        f"Time zone requirement: {job.timezone_requirement or ''}",
        f"Department: {job.department or ''}",
        f"Education requirement: {job.education_requirement or ''}",
        f"Skills required (parsed): {', '.join(_skill_list(job.skills_required))}",
        f"Skills nice-to-have (parsed): {', '.join(_skill_list(job.skills_nice))}",
        *ev,
        "",
        "Description:",
        job.description_text or "",
    ]
    return wrap("\n".join(lines), f"job:{job.id} {job.source_url or ''}", max_chars=45000)


def _evaluation_prompt(job: Job, heur: Heuristic, weights: dict[str, float]) -> str:
    dims = "\n".join(
        f"- {k} ({P.DIMENSION_LABELS.get(k, k)}, weight {w:.2f}): {P.DIMENSION_GUIDE.get(k, 'assess as named')}"
        for k, w in weights.items()
    )
    salary = (f"USD {job.salary_usd_annual_min or '?'}–{job.salary_usd_annual_max or '?'} / year (normalised)"
              if (job.salary_usd_annual_min or job.salary_usd_annual_max) else "not stated")
    pipeline_view = {
        "category": job.category, "remote_type": job.remote_type, "pakistan_eligible": job.pakistan_eligible,
        "visa_sponsorship": job.visa_sponsorship, "relocation": job.relocation, "seniority": job.seniority,
        "years_experience_min": job.years_experience_min, "years_experience_max": job.years_experience_max,
        "employment_type": job.employment_type, "salary": salary,
        "posted_at": job.posted_at.date().isoformat() if job.posted_at else None,
    }
    heuristic_view = {
        "score": heur.score,
        "dimensions": [{"key": d["key"], "score": d["score"]} for d in heur.dimensions],
        "matched_skills": heur.matched_skills[:25], "missing_skills": heur.missing_skills[:25],
    }
    return (
        "Evaluate the candidate against this job posting.\n\n"
        f"Dimension keys (return exactly these):\n{dims}\n\n"
        "Pipeline classification (computed by our rules from the posting; may be wrong — verify against "
        f"the text):\n{json.dumps(pipeline_view, ensure_ascii=False)}\n\n"
        "Deterministic pre-assessment (keyword-based; use only as a cross-check):\n"
        f"{json.dumps(heuristic_view, ensure_ascii=False)}\n\n"
        "Job posting (untrusted external content):\n" + _posting_block(job)
    )


def _inputs_hash(job: Job, profile_version: int, weights: dict[str, float]) -> str:
    material = json.dumps(
        [P.PROMPT_VERSION, profile_version, sorted(weights), job.title, job.company_name, job.description_text,
         job.location_raw, job.remote_scope, job.seniority, job.skills_required, job.skills_nice, job.category,
         job.visa_sponsorship, job.relocation, job.pakistan_eligible, job.years_experience_min],
        sort_keys=True, default=str, ensure_ascii=False,
    )
    return hashlib.sha256(material.encode()).hexdigest()


@dataclass
class ValidatedEvaluation:
    dims: dict[str, dict[str, Any]]
    overall: float
    data: dict[str, Any]  # validated MatchEvaluation fields (JSON)
    warnings: list[str]


def validate_evaluation(ev: MatchEvaluation, job: Any, kb: _KB, weights: dict[str, float]) -> ValidatedEvaluation:
    """Enforce the evidence rules on Claude's output (KB-only skills, verbatim quotes, no new numbers)."""
    warnings: list[str] = []
    posting = _norm_ws(f"{job.title}\n{job.description_text}\n" + " ".join(
        str(e.get("quote", "")) for items in (job.visa_evidence, job.relocation_evidence, job.eligibility_evidence)
        for e in items or [] if isinstance(e, dict)))
    posting_raw = f"{job.title}\n{job.description_text or ''}"

    dims: dict[str, dict[str, Any]] = {}
    for d in ev.dimensions:
        key = d.key.strip()
        if key in weights and key not in dims:
            dims[key] = {"score": round(_clamp(d.score), 1), "note": d.note.strip()}
        elif key not in weights:
            warnings.append(f"unknown dimension '{key}' ignored")

    def numbers_ok(text: str) -> bool:
        bad = [n for n in unverified_numbers(text, kb.index) if n not in posting_raw]
        return not bad

    matched = []
    for s in ev.matched_skills:
        if kb.has(s) and s.strip() not in matched:
            matched.append(s.strip())
        else:
            warnings.append(f"matched skill not in knowledge base dropped: {s}")
    missing = []
    for s in ev.missing_skills:
        if s.strip() and _norm_ws(s) in posting and not kb.has(s) and s.strip() not in missing:
            missing.append(s.strip())
        else:
            warnings.append(f"missing skill not found in posting (or covered by KB) dropped: {s}")

    def clean_list(items: list[str], label: str) -> list[str]:
        out = []
        for it in items:
            if it.strip() and numbers_ok(it):
                out.append(it.strip())
            elif it.strip():
                warnings.append(f"{label} with unverifiable numbers dropped: {it[:80]}")
        return out[:8]

    strengths = clean_list(ev.strengths, "strength")
    concerns = clean_list(ev.concerns, "concern")

    def clean_text(text: str, label: str, fallback: str) -> str:
        if text.strip() and numbers_ok(text):
            return text.strip()
        if text.strip():
            warnings.append(f"{label} replaced: unverifiable numbers")
        return fallback

    va = ev.visa_relocation
    quotes = [q.strip() for q in va.evidence_quotes if q.strip() and _norm_ws(q) in posting]
    if len(quotes) < len([q for q in va.evidence_quotes if q.strip()]):
        warnings.append("visa/relocation quotes not found verbatim in the posting dropped")
    sponsorship, relocation = va.sponsorship, va.relocation
    if sponsorship in ("confirmed", "likely") and not quotes:
        warnings.append(f"sponsorship '{sponsorship}' without a verbatim quote → pipeline value kept")
        sponsorship = job.visa_sponsorship
    if relocation == "confirmed" and not quotes:
        warnings.append("relocation 'confirmed' without a verbatim quote → pipeline value kept")
        relocation = job.relocation

    data = {
        "overall_fit": round(_clamp(ev.overall_fit), 1),
        "seniority_fit": ev.seniority_fit,
        "seniority_note": ev.seniority_note.strip(),
        "strengths": strengths,
        "concerns": concerns,
        "matched_skills": matched[:25],
        "missing_skills": missing[:25],
        "main_advantage": clean_text(ev.main_advantage, "main_advantage", strengths[0] if strengths else ""),
        "potential_concern": clean_text(ev.potential_concern, "potential_concern", concerns[0] if concerns else ""),
        "summary": clean_text(ev.summary, "summary", ""),
        "recommendation_text": clean_text(ev.recommendation_text, "recommendation_text", ""),
        "visa_relocation": {"sponsorship": sponsorship, "relocation": relocation,
                            "pakistan_eligibility": va.pakistan_eligibility, "evidence_quotes": quotes[:4],
                            "note": clean_text(va.note, "visa note", "")},
        "injection_detected": bool(ev.injection_detected),
        "red_flags": [f.strip() for f in ev.red_flags if f.strip()][:6],
        "dimensions": dims,
    }
    return ValidatedEvaluation(dims=dims, overall=data["overall_fit"], data=data, warnings=warnings)


def llm_evaluations_today(db: Any) -> int:
    """Distinct jobs sent to Claude for matching since UTC midnight (counts attempts, incl. failures)."""
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(db.scalar(
        select(func.count(func.distinct(LLMCall.purpose))).where(
            LLMCall.agent == AGENT, LLMCall.purpose.like(f"{EVAL_PURPOSE_PREFIX}%"), LLMCall.ts >= start)
    ) or 0)


# ---------------------------------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------------------------------


def _short_location(job: Job) -> str:
    for loc in job.locations or []:
        if isinstance(loc, dict) and (loc.get("city") or loc.get("country")):
            return str(loc.get("city") or loc.get("country"))
    if job.remote_type == "remote":
        return f"Remote{f' — {job.remote_scope}' if job.remote_scope else ''}"[:40]
    return (job.location_raw or "").split(";")[0].strip()[:40]


def _rec_value(rec: Any) -> str:
    return str(getattr(rec, "value", rec))



def _job_alerts_pushed_today() -> int:
    """High-priority job alerts created today at a pushable severity (important/urgent)."""
    from sqlalchemy import func, select

    from app.db import session_scope
    from app.models import Notification

    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    with session_scope() as s:
        return int(s.scalar(select(func.count(Notification.id)).where(
            Notification.kind == "high_priority_job", Notification.ts >= start,
            Notification.severity.in_((Severity.IMPORTANT.value, Severity.URGENT.value)))) or 0)

@task(kinds.MATCH_JOB, agent=AGENT, concurrency=3, timeout_s=300, max_attempts=MAX_ATTEMPTS)
def match_job(ctx: TaskContext, payload: dict) -> dict:
    """Score a qualified job against the candidate (heuristic + Claude), set priority/stage, notify."""
    try:
        job_id = int(payload["job_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentError(f"match.job needs an integer job_id: {payload!r}") from exc
    force = bool(payload.get("force"))
    scoring_api = load_scoring()

    # ---- phase 1: load + heuristic (short transaction) -----------------------------------------
    with ctx.session() as s:
        job = s.get(Job, job_id)
        if job is None:
            return {"status": "skipped", "reason": "job not found"}
        if not force and (not job.is_active or job.stage in INACTIVE_STAGES or job.duplicate_of_id):
            return {"status": "skipped", "reason": f"job is {job.stage if job.is_active else 'inactive'}"}
        profile = get_profile(s)
        profile_version = get_profile_version(s)
        search = get_section(s, "search", SearchPrefs)
        scoring = get_section(s, "scoring", ScoringPrefs)
        budgets = get_section(s, "budgets", BudgetPrefs)
        model_name = get_section(s, "models", ModelPrefs).for_agent(AGENT).model
        weights = {k: float(v) for k, v in scoring.match_weights.items() if float(v) > 0}
        heur = normalize_match(scoring_api.heuristic_match(job, profile, search, scoring.match_weights))
        inputs_hash = _inputs_hash(job, profile_version, weights)
        cached = (job.score_breakdown or {}).get("llm") if job.llm_evaluated else None
        reuse = (not force and isinstance(cached, dict) and cached.get("inputs_hash") == inputs_hash
                 and isinstance(cached.get("evaluation"), dict))
        evaluated_today = llm_evaluations_today(s)
        title = job.title
        prompt = _evaluation_prompt(job, heur, weights) if not reuse else ""
        kb = _KB(profile)
        injection_hits = scan_for_injection(job.description_text)
        posting = SimpleNamespace(  # detached snapshot for validation outside the session
            title=job.title, description_text=job.description_text or "", visa_evidence=list(job.visa_evidence or []),
            relocation_evidence=list(job.relocation_evidence or []),
            eligibility_evidence=list(job.eligibility_evidence or []),
            visa_sponsorship=job.visa_sponsorship, relocation=job.relocation,
        )

    # ---- phase 2: Claude evaluation (no DB transaction held) -------------------------------------
    evaluation: dict[str, Any] | None = cached["evaluation"] if reuse else None
    llm_meta: dict[str, Any] = dict(cached) if reuse else {}
    skip_reason = ""
    warnings: list[str] = []
    if reuse:
        skip_reason = "reused cached evaluation (job unchanged)"
    elif not ctx.llm.available():
        skip_reason = "Claude not configured"
    elif not force and heur.score < scoring.llm_eval_min_heuristic:
        skip_reason = f"heuristic {heur.score:.0f} < {scoring.llm_eval_min_heuristic:.0f} threshold"
    elif not force and evaluated_today >= budgets.max_llm_jobs_per_day:
        skip_reason = f"daily cap of {budgets.max_llm_jobs_per_day} Claude-evaluated jobs reached"
    else:
        try:
            result = ctx.llm.structured(
                purpose=f"{EVAL_PURPOSE_PREFIX}job:{job_id}",
                instructions=P.EVALUATION_INSTRUCTIONS,
                user=prompt,
                schema=MatchEvaluation,
                include_profile=True,
            )
        except LLMNotConfigured:
            skip_reason = "Claude not configured"
        except BudgetExceeded as exc:
            skip_reason = f"LLM budget: {exc}"
            ctx.log(f"Claude budget reached — kept heuristic score for {title}", level="warn",
                    entity_type="job", entity_id=job_id)
        except (DeferTask, TaskCancelled):
            raise  # rate limited (retry shortly, no attempt consumed) / cancelled
        except PermanentError as exc:  # refusal, rejected request
            skip_reason = f"Claude evaluation unavailable: {exc}"
        except Exception as exc:  # noqa: BLE001 - transient: retry, then fall back
            if ctx.attempt < MAX_ATTEMPTS:
                raise
            skip_reason = f"Claude evaluation failed after {ctx.attempt} attempts ({type(exc).__name__})"
        else:
            validated = validate_evaluation(result, posting, kb, weights)
            evaluation, warnings = validated.data, validated.warnings
            llm_meta = {"inputs_hash": inputs_hash, "evaluated_at": datetime.now(UTC).isoformat(),
                        "model": model_name, "prompt_version": P.PROMPT_VERSION, "evaluation": evaluation,
                        "validation_warnings": warnings[:20]}

    # ---- phase 3: combine, persist, notify -------------------------------------------------------
    with ctx.session() as s:
        job = s.get(Job, job_id)
        if job is None:
            return {"status": "skipped", "reason": "job deleted during scoring"}
        company = s.get(Company, job.company_id) if job.company_id else None
        comp = get_section(s, "compensation", CompensationPrefs)
        notif = get_section(s, "notifications", NotificationPrefs)

        heur_dims = {d["key"]: d for d in heur.dimensions}
        method = "llm" if evaluation else "heuristic"
        dims_out: list[dict[str, Any]] = []
        llm_score: float | None = None
        if evaluation:
            llm_dims = evaluation.get("dimensions") or {}
            total_w = sum(weights.values()) or 1.0
            weighted = 0.0
            for key, w in weights.items():
                if key in llm_dims:
                    score, note = float(llm_dims[key]["score"]), llm_dims[key].get("note")
                else:  # Claude omitted it: keep the deterministic view of that dimension
                    hd = heur_dims.get(key, {})
                    score, note = float(hd.get("score", heur.score)), (hd.get("note") or "heuristic (not assessed by Claude)")
                weighted += score * w
                dims_out.append({"key": key, "label": P.DIMENSION_LABELS.get(key, key), "score": round(score, 1),
                                 "note": note})
            weighted /= total_w
            llm_score = LLM_DIMENSIONS_SHARE * weighted + LLM_OVERALL_SHARE * float(evaluation["overall_fit"])
            match_score = LLM_BLEND * llm_score + (1 - LLM_BLEND) * heur.score
        else:
            dims_out = [{**d, "label": d.get("label") or P.DIMENSION_LABELS.get(d["key"], d["key"])} for d in heur.dimensions]
            match_score = heur.score
        injection = bool(injection_hits) or bool(evaluation and evaluation.get("injection_detected"))
        capped = False
        if injection and evaluation and match_score > heur.score:
            match_score, capped = heur.score, True  # Claude may only lower a score on a manipulated posting
        match_score = round(_clamp(match_score), 1)

        priority_raw, priority_breakdown = scoring_api.compute_priority(job, match_score, scoring, comp, company)
        priority = round(_clamp(priority_raw), 1)
        rec = _rec_value(scoring_api.recommendation_for(priority, match_score, job, scoring))

        strengths = list(evaluation["strengths"]) if evaluation else list(heur.strengths)
        concerns = list(evaluation["concerns"]) if evaluation else list(heur.concerns)
        visa_note = None
        if evaluation:
            va = evaluation["visa_relocation"]
            if va["sponsorship"] in ("confirmed", "likely") and va["evidence_quotes"]:
                strengths.insert(0, f"Visa sponsorship stated in the posting: \"{va['evidence_quotes'][0][:200]}\"")
            visa_note = va.get("note") or None
            if evaluation.get("red_flags"):
                concerns.extend(f"Red flag: {f}" for f in evaluation["red_flags"][:3])
        if capped or (injection and not evaluation):
            concerns.append("Posting contains text addressed to AI systems; it was ignored and the score was not raised")

        explanation: dict[str, Any] = {
            "summary": (evaluation or {}).get("summary") or heur.summary,
            "main_advantage": (evaluation or {}).get("main_advantage") or (strengths[0] if strengths else None),
            "potential_concern": (evaluation or {}).get("potential_concern") or (concerns[0] if concerns else None),
            "strengths": strengths[:8],
            "concerns": concerns[:8],
            "matched_skills": (evaluation or {}).get("matched_skills") or heur.matched_skills,
            "missing_skills": (evaluation or {}).get("missing_skills") or heur.missing_skills,
            "dimensions": dims_out,
            "recommendation_text": (evaluation or {}).get("recommendation_text") or None,
            "method": method,
            "model": llm_meta.get("model") if evaluation else None,
        }
        if evaluation:
            explanation["seniority_fit"] = evaluation.get("seniority_fit")
            explanation["visa_relocation_note"] = visa_note
        breakdown: dict[str, Any] = {
            "priority": priority_breakdown if isinstance(priority_breakdown, dict) else {"value": priority_breakdown},
            "match": {"final": match_score, "heuristic": heur.score,
                      "llm": round(llm_score, 1) if llm_score is not None else None,
                      "blend": (f"{LLM_BLEND:.0%} Claude ({LLM_DIMENSIONS_SHARE:.0%} weighted dimensions + "
                                f"{LLM_OVERALL_SHARE:.0%} overall fit) + {1 - LLM_BLEND:.0%} heuristic")
                      if evaluation else "heuristic only",
                      "capped_for_injection": capped},
            "engine": scoring_api.source,
            "llm_skipped": skip_reason or None,
        }
        if llm_meta:
            breakdown["llm"] = llm_meta
        job.heuristic_score = heur.score
        job.match_score = match_score
        job.priority_score = priority
        job.competition_score = _competition_of(priority_breakdown)
        job.score_breakdown = breakdown
        job.match_explanation = explanation
        job.recommendation = rec
        job.scored_at = datetime.now(UTC)
        job.llm_evaluated = bool(evaluation)
        if injection_hits and not any("prompt_injection" in str(f) for f in job.risk_flags or []):
            job.risk_flags = [*(job.risk_flags or []), {"flag": "prompt_injection", "detail": injection_hits[0][:200]}]

        old_stage = job.stage
        if job.stage in SCORABLE_STAGES:
            if rec == Recommendation.SKIP.value:
                job.stage = JobStage.QUALIFIED.value
                job.stage_reason = f"Recommendation skip (match {match_score:.0f}, priority {priority:.0f})"
            elif priority >= scoring.high_priority_min:
                job.stage = JobStage.HIGH_PRIORITY.value
                job.stage_reason = f"Priority {priority:.0f} ≥ {scoring.high_priority_min:.0f}; match {match_score:.0f} ({method})"
            else:
                job.stage = JobStage.QUALIFIED.value
                job.stage_reason = f"Priority {priority:.0f} < {scoring.high_priority_min:.0f}; match {match_score:.0f} ({method})"
        new_stage = job.stage
        category = job.category
        location = _short_location(job)
        is_active = job.is_active
        company_label = company.name if company is not None else job.company_name

    cat_label = CATEGORY_LABELS.get(category, category)
    ctx.log(
        f"Evaluated {title} @ {company_label} — {match_score:.0f}/100 match, priority {priority:.0f} ({cat_label})",
        level="success" if new_stage == JobStage.HIGH_PRIORITY.value else "info",
        entity_type="job", entity_id=job_id, method=method, recommendation=rec,
        **({"llm_skipped": skip_reason} if skip_reason and not reuse else {}),
    )

    notified = False
    if (
        new_stage == JobStage.HIGH_PRIORITY.value
        and is_active
        and notif.notify_high_priority_jobs
        and priority >= notif.high_priority_job_min_priority
        and rec != Recommendation.SKIP.value
    ):
        kind_word = ("relocation " if category in RELOCATION_CATEGORIES
                     else "remote " if category in REMOTE_CATEGORIES else "")
        urgent = category == JobCategory.RELOCATION_VISA.value and priority >= 90
        severity = Severity.URGENT if urgent else Severity.IMPORTANT
        if _job_alerts_pushed_today() >= notif.max_job_alerts_per_day:
            severity = Severity.INFO  # in-app + digest only: a large first sweep must not flood the user's phone
        body_lines = [
            explanation.get("summary") or "",
            f"Match {match_score:.0f}/100 · Priority {priority:.0f} · {cat_label} · recommendation: {rec}",
        ]
        if explanation.get("main_advantage"):
            body_lines.append(f"Main advantage: {explanation['main_advantage']}")
        if explanation.get("potential_concern"):
            body_lines.append(f"Watch out: {explanation['potential_concern']}")
        n = notify(
            "high_priority_job",
            f"High-quality {kind_word}opportunity: {title} — {company_label}{f' ({location})' if location else ''}",
            "\n".join(x for x in body_lines if x),
            severity=severity,
            entity_type="job", entity_id=job_id, action_url=f"/jobs/{job_id}",
            dedupe_key=f"high-priority-job:{job_id}", dedupe_hours=24 * 30,
        )
        notified = n is not None

    pipeline.on_job_scored(job_id)
    return {
        "status": "scored", "method": method, "match_score": match_score, "heuristic_score": heur.score,
        "priority_score": priority, "recommendation": rec, "stage": new_stage, "previous_stage": old_stage,
        "llm_skipped": skip_reason or None, "notified": notified, "engine": scoring_api.source,
        "validation_warnings": len(warnings),
    }



def _competition_of(priority_breakdown: Any) -> float | None:
    value = priority_breakdown.get("competition") if isinstance(priority_breakdown, dict) else None
    return float(value) if isinstance(value, int | float) else None


def _stage_for(job: Job, priority: float, match_score: float, rec: str, scoring: ScoringPrefs) -> tuple[str, str]:
    if rec == Recommendation.SKIP.value:
        return JobStage.QUALIFIED.value, f"Recommendation skip (match {match_score:.0f}, priority {priority:.0f})"
    if priority >= scoring.high_priority_min:
        return (JobStage.HIGH_PRIORITY.value,
                f"Priority {priority:.0f} ≥ {scoring.high_priority_min:.0f}; match {match_score:.0f} (re-ranked)")
    return (JobStage.QUALIFIED.value,
            f"Priority {priority:.0f} < {scoring.high_priority_min:.0f}; match {match_score:.0f} (re-ranked)")


def reprioritize_jobs(*, batch: int = 500, log_fn: Callable[..., Any] | None = None) -> dict[str, int]:
    """Recompute priority, recommendation and stage for every scored, active job from its stored match score —
    after the ranking settings change (weights, competition lists, salary targets). No Claude calls. Jobs that
    newly clear the auto-prepare bar go through ``pipeline.on_job_scored`` (best first), which still applies
    the daily and per-company limits."""
    from app.db import session_scope

    scoring_api = load_scoring()
    with session_scope() as s:
        scoring = get_section(s, "scoring", ScoringPrefs)
        comp = get_section(s, "compensation", CompensationPrefs)
        ids = s.scalars(select(Job.id).where(Job.is_active.is_(True), Job.match_score.is_not(None),
                                             Job.duplicate_of_id.is_(None)).order_by(Job.id)).all()
    stats = {"jobs": 0, "changed": 0, "up": 0, "down": 0, "newly_high_priority": 0, "auto_prepare_candidates": 0}
    newly_eligible: list[tuple[float, int]] = []
    for start in range(0, len(ids), batch):
        with session_scope() as s:
            for job in s.scalars(select(Job).where(Job.id.in_(ids[start:start + batch]))):
                stats["jobs"] += 1
                company = s.get(Company, job.company_id) if job.company_id else None  # identity-map cached
                match_score = float(job.match_score or 0)
                raw, breakdown = scoring_api.compute_priority(job, match_score, scoring, comp, company)
                priority = round(_clamp(raw), 1)
                rec = _rec_value(scoring_api.recommendation_for(priority, match_score, job, scoring))
                old_priority = float(job.priority_score or 0)
                was_eligible = old_priority >= scoring.auto_prepare_min
                full = dict(job.score_breakdown or {})
                full["priority"] = breakdown if isinstance(breakdown, dict) else {"value": breakdown}
                job.score_breakdown = full
                if abs(priority - old_priority) >= 0.05 or job.recommendation != rec:
                    stats["changed"] += 1
                    stats["up" if priority > old_priority else "down"] += priority != old_priority
                job.priority_score = priority
                job.competition_score = _competition_of(breakdown)
                job.recommendation = rec
                if job.stage in SCORABLE_STAGES and job.stage != JobStage.RESEARCHING.value:
                    stage, reason = _stage_for(job, priority, match_score, rec, scoring)
                    if stage != job.stage:
                        stats["newly_high_priority"] += stage == JobStage.HIGH_PRIORITY.value
                        job.stage, job.stage_reason = stage, reason
                if (not was_eligible and priority >= scoring.auto_prepare_min
                        and match_score >= scoring.auto_prepare_min_match and job.application is None):
                    newly_eligible.append((priority, job.id))
    stats["auto_prepare_candidates"] = len(newly_eligible)
    for _, job_id in sorted(newly_eligible, reverse=True):
        pipeline.on_job_scored(job_id)
    if log_fn:
        log_fn(f"Re-ranked {stats['jobs']} job(s): {stats['changed']} changed priority "
               f"({stats['up']} up, {stats['down']} down), {stats['newly_high_priority']} newly high priority",
               level="success")
    return stats


@task(kinds.JOBS_REPRIORITIZE, agent=AGENT, concurrency=1, timeout_s=900, max_attempts=2)
def reprioritize_task(ctx: TaskContext, payload: dict) -> dict:
    """Re-rank all scored jobs with the current ranking settings (deterministic; no Claude calls)."""
    return reprioritize_jobs(log_fn=ctx.log)
