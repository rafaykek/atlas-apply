"""Deterministic candidate↔job fit (``heuristic_match``), objective-weighted priority (``compute_priority``) and
the recommendation (``recommendation_for``). Interface consumed by the matching agent — keep signatures stable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from app.core.settings_store import CompensationPrefs, ScoringPrefs, SearchPrefs
from app.intel.competition import LEVEL_LABELS, estimate_competition
from app.intel.seniority import extract_education, extract_years_experience
from app.intel.skills import candidate_skills, extract_skills, find_skills, skill_credit
from app.intel.text import posting_text
from app.models import Company, Job
from app.models.enums import JobCategory, Recommendation, RiskLevel, Seniority
from app.profile.schema import ProfileData

DIMENSION_LABELS = {
    "technical": "Technical skills",
    "experience": "Experience",
    "seniority": "Seniority",
    "projects": "Project relevance",
    "industry": "Industry",
    "education": "Education",
    "language_location": "Language & location",
    "role_fit": "Role fit",
}
RELOCATION_CATEGORIES = {JobCategory.RELOCATION_VISA.value, JobCategory.REMOTE_TO_RELOCATION.value}
CORE_AI_SKILLS = {"LLM", "RAG", "AI Agents", "Multi-Agent Systems", "LangGraph", "LangChain", "MCP", "Prompt Engineering",
                  "Fine-Tuning", "LLM Evaluation", "Embeddings", "Vector Databases"}


@dataclass
class MatchResult:
    score: float  # 0-100
    dimensions: list[dict]  # [{"key","label","score","note"}], keys = ScoringPrefs.match_weights keys
    strengths: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    summary: str = ""


# --------------------------------------------------------------------------------------------------
# candidate facts (cached per profile)
# --------------------------------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _candidate(profile_json: str) -> tuple[frozenset[str], float, frozenset[str]]:
    profile = ProfileData.model_validate_json(profile_json)
    skills = frozenset(candidate_skills(profile))
    years = extract_years_experience(profile.cv.summary).min
    if years is None:
        years = _years_from_dates(profile)
    texts = [profile.cv.summary]
    for e in profile.cv.experience:
        texts += [e.context, *(h.text for h in e.highlights)]
    for p in profile.cv.projects:
        texts += [p.name, *(h.text for h in p.highlights)]
    texts += [f.text for f in profile.facts]
    themes = frozenset(_themes(" ".join(texts)))
    return skills, float(years), themes


def _years_from_dates(profile: ProfileData) -> float:
    months: set[tuple[int, int]] = set()
    now = datetime.now(UTC)
    for e in profile.cv.experience:
        try:
            y, m = (int(x) for x in e.start.split("-")[:2])
            ey, em = (int(x) for x in (e.end or f"{now.year}-{now.month}").split("-")[:2])
        except ValueError:
            continue
        while (y, m) <= (ey, em):
            months.add((y, m))
            m += 1
            if m > 12:
                y, m = y + 1, 1
    return round(len(months) / 12, 1)


def candidate_profile_facts(profile: ProfileData) -> tuple[set[str], float]:
    skills, years, _ = _candidate(profile.model_dump_json())
    return set(skills), years


_THEMES = {
    "agents": r"\b(?:agent|agents|agentic|multi[- ]agent|autonomous|tool[- ]calling|orchestration)\b",
    "llm_apps": r"\b(?:llm|llms|gpt|large\s+language|generative|genai|rag|retrieval|prompt|chatbot|copilot|assistant)\b",
    "document_ai": r"\b(?:document|documents|pdf|pdfs|ocr|extraction|spreadsheets?|emails?|unstructured)\b",
    "automation": r"\b(?:automation|automate|automating|workflow|workflows)\b",
    "search": r"\b(?:search|retrieval|ranking|embeddings?|semantic)\b",
    "computer_vision": r"\b(?:computer\s+vision|image|video|yolo|opencv|detection|tracking)\b",
    "data_pipelines": r"\b(?:pipeline|pipelines|ingestion|etl|streaming|real[- ]time|data\s+processing)\b",
    "fine_tuning": r"\b(?:fine[- ]?tun\w*|rlhf|training\s+models?|model\s+training|lora)\b",
    "cloud_infra": r"\b(?:azure|aws|gcp|kubernetes|infrastructure|deployment|multi[- ]tenan\w*|soc\s*2)\b",
    "fullstack_product": r"\b(?:full[- ]stack|frontend|react|product|mvp|end[- ]to[- ]end)\b",
}


def _themes(text: str) -> set[str]:
    out = set()
    for name, rx in _THEMES.items():
        if len(re.findall(rx, text, re.I)) >= 1:
            out.add(name)
    return out


# --------------------------------------------------------------------------------------------------
# heuristic_match
# --------------------------------------------------------------------------------------------------

_INDUSTRY_TOP = re.compile(r"\b(?:ai[- ]native|ai\s+(?:company|startup|lab|platform|products?)|llm|generative\s+ai|"
                           r"genai|agents?|agentic|foundation\s+models?|machine\s+learning\s+platform)\b", re.I)
_INDUSTRY_GOOD = re.compile(r"\b(?:developer\s+tools?|devtools|developer\s+platform|automation|workflow|saas|b2b|"
                            r"enterprise|insurtech|insurance|fintech|payments|api[- ]first|infrastructure|"
                            r"open[- ]source|data\s+platform)\b", re.I)
_INDUSTRY_WEAK = re.compile(r"\b(?:gambling|casino|betting|adult|tobacco|weapons|defen[cs]e\s+contractor|mlm|"
                            r"crypto\s+trading|forex)\b", re.I)
_LANG_NAMES = ("German", "Dutch", "French", "Spanish", "Italian", "Portuguese", "Polish", "Swedish", "Danish",
               "Norwegian", "Finnish", "Japanese", "Korean", "Mandarin", "Chinese", "Arabic", "Hebrew", "Turkish",
               "Czech", "Russian", "Hindi")
_LANG_REQ = re.compile(
    r"\b(?:(?:fluent|fluency|native|business[- ]fluent|proficien\w+|excellent|strong|professional|very\s+good|"
    r"working\s+(?:knowledge|proficiency))\s+(?:(?:written\s+and\s+(?:spoken|verbal)|spoken\s+and\s+written|verbal\s+and\s+"
    r"written|command|level|skills|knowledge)\s+)?(?:(?:in|of)\s+)?(?:the\s+)?(?P<lang1>" + "|".join(_LANG_NAMES) + r")"
    r"|(?P<lang2>" + "|".join(_LANG_NAMES) + r")\s*(?:\((?:C1|C2|B2|native|fluent)\)|(?:at\s+)?(?:C1|C2|B2)(?:\s+level)?|"
    r"(?:language\s+)?(?:skills\s+)?(?:is\s+|are\s+)?(?:required|mandatory|a\s+must|essential|on\s+a\s+(?:C1|C2|B2|native)))"
    r")", re.I)
_LANG_OPTIONAL = re.compile(r"\b(?:plus|bonus|nice\s+to\s+have|advantage|preferred|helpful|beneficial|desirable|"
                            r"not\s+required|is\s+a\s+plus|ideally)\b", re.I)
_GERMAN_POSTING = re.compile(r"\b(?:wir\s+suchen|deine\s+aufgaben|dein\s+profil|ihre\s+aufgaben|was\s+wir\s+bieten|"
                             r"anforderungen|kenntnisse|erfahrung\s+mit|unser\s+angebot)\b", re.I)
_DUTCH_POSTING = re.compile(r"\b(?:wij\s+zoeken|jouw\s+profiel|wat\s+ga\s+je\s+doen|wat\s+bieden\s+wij|functie-eisen|"
                            r"ervaring\s+met)\b", re.I)


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _dim(key: str, score: float, note: str) -> dict[str, Any]:
    return {"key": key, "label": DIMENSION_LABELS.get(key, key), "score": round(_clamp(score), 1), "note": note}


# Role fit: how close the role itself (not just the keywords in its text) is to the candidate's AI-engineering
# track. Titles such as "Value Engineer", "GTM Engineer" or "Design Engineer" pass the broad title filter but
# must not reach high priority on keyword overlap alone.
ROLE_FIT_DEFAULT_WEIGHT = 0.20
COMPETITION_DEFAULT_WEIGHT = 0.18
WEAK_FIT_GATE = 56.0
WEAK_ROLE_CAP = 55.0
_TITLE_AI = re.compile(r"\b(?:ai|a\.i\.|artificial\s+intelligence|genai|gen\s*ai|generative|llms?|agentic|agents?|"
                       r"ml|machine\s+learning|nlp|context\s+engineer|rag)\b", re.I)
_TITLE_SWE = re.compile(r"\b(?:software|swe|sde|member\s+of\s+(?:the\s+)?technical\s+staff|mts|founding\s+engineer|"
                        r"developer|programmer)\b", re.I)
_TITLE_OFF_TRACK = re.compile(
    r"\b(?:value|gtm|go[- ]to[- ]market|growth|sales|presales|pre-sales|support|helpdesk|help\s+desk|it\s+operations|"
    r"it\s+support|design|designer|salesforce|sap|servicenow|dynamics|hil|rocket|rocketry|propulsion|avionics|"
    r"robotics|flight\s+software|gnc|guidance|lander|spacecraft|satellite|aerospace|"
    r"mechanical|electrical|hardware|embedded|firmware|fpga|asic|rf|test|qa|quality|validation|verification|"
    r"manufacturing|field\s+service|network|security\s+operations|soc\s+analyst)\b", re.I)
_FAMILY_FIT = {
    "ai_engineer": (100.0, "AI engineering role"), "llm_engineer": (100.0, "LLM / generative-AI role"),
    "applied_ai": (100.0, "applied AI role"), "ml_engineer": (90.0, "machine-learning engineering role"),
    "forward_deployed": (85.0, "forward-deployed engineering"), "research": (72.0, "research / scientist role"),
    "backend": (78.0, "backend engineering"), "fullstack": (78.0, "full-stack engineering"),
    "product_engineer": (78.0, "product engineering"), "platform": (72.0, "platform engineering"),
    "solutions_engineer": (62.0, "solutions / customer engineering"), "data_engineer": (62.0, "data engineering"),
    "frontend": (40.0, "frontend-focused role"), "devops": (42.0, "DevOps / infrastructure operations"),
}


def role_fit(title: str) -> tuple[float, str]:
    """0-100 fit of the role family (from the title) with the candidate's AI-engineering track."""
    from app.intel.roles import role_family

    t = title or ""
    family = role_family(t)
    score, note = _FAMILY_FIT.get(family, (0.0, ""))
    ai = bool(_TITLE_AI.search(t))
    off = _TITLE_OFF_TRACK.search(t)
    if family == "other":
        if ai:
            score, note = 85.0, "AI-related engineering title"
        elif _TITLE_SWE.search(t) and not off:
            score, note = 70.0, "general software engineering"
        else:
            score, note = 25.0, "engineering title outside the AI/software track"
    elif ai and score < 90:
        score, note = max(score, 85.0), f"{note} with an AI focus"
    if off and not ai:
        score, note = min(score, 30.0), f"off-track specialisation ('{off.group(0)}')"
    return score, note


def heuristic_match(job: Job, profile: ProfileData, search: SearchPrefs, weights: dict[str, float]) -> MatchResult:
    text = posting_text(job.description_text, job.description_html)
    cand_skills, cand_years, cand_themes = _candidate(profile.model_dump_json())
    required = list(job.skills_required or [])
    nice = list(job.skills_nice or [])
    if not required and not nice:
        required, nice = extract_skills(text)
        if not required and not nice:
            required = find_skills(job.title)
    strengths: list[str] = []
    concerns: list[str] = []
    dims: dict[str, dict[str, Any]] = {}

    # technical -----------------------------------------------------------------------------------
    req_credit = {s: skill_credit(s, set(cand_skills)) for s in required}
    nice_credit = {s: skill_credit(s, set(cand_skills)) for s in nice}
    matched = [s for s, c in {**req_credit, **nice_credit}.items() if c >= 1.0]
    missing = [s for s, c in req_credit.items() if c == 0]
    if required or nice:
        req_cov = sum(req_credit.values()) / len(required) if required else None
        nice_cov = sum(nice_credit.values()) / len(nice) if nice else None
        if req_cov is not None and nice_cov is not None:
            raw = 100 * (0.8 * req_cov + 0.2 * nice_cov)
        else:
            raw = 100 * (req_cov if req_cov is not None else nice_cov or 0)
        core_overlap = CORE_AI_SKILLS & set(required + nice) & set(cand_skills)
        if core_overlap:
            raw = min(100.0, raw + 4 * len(core_overlap))
        evidence_weight = min(1.0, (len(required) + 0.5 * len(nice)) / 4)
        technical = 55 * (1 - evidence_weight) + raw * evidence_weight
        note = f"{len([s for s in required if req_credit[s] >= 1])}/{len(required)} required skills" + (
            f", {len([s for s in nice if nice_credit[s] >= 1])}/{len(nice)} nice-to-have" if nice else "")
        if missing:
            note += f"; missing {', '.join(missing[:4])}"
    else:
        technical, note = 55.0, "no specific skills listed"
    dims["technical"] = _dim("technical", technical, note)
    if matched:
        strengths.append(f"Skills match: {', '.join(matched[:6])}")
    if missing:
        concerns.append(f"Missing required skills: {', '.join(missing[:5])}")

    # experience ----------------------------------------------------------------------------------
    ymin = job.years_experience_min
    if ymin is None:
        exp, note = 80.0, "no years requirement stated"
    elif ymin <= cand_years:
        exp, note = 100.0, f"asks {ymin:g}+ years; candidate has ~{cand_years:g}"
    elif ymin <= 4:
        exp, note = 92.0, f"asks {ymin:g}+ years; candidate has ~{cand_years:g} (3–4)"
    elif ymin <= 5:
        exp, note = 68.0, f"asks {ymin:g}+ years — a stretch from ~{cand_years:g}"
    elif ymin < 8:
        exp, note = 38.0, f"asks {ymin:g}+ years — well above ~{cand_years:g}"
    else:
        exp, note = 12.0, f"asks {ymin:g}+ years — far above ~{cand_years:g}"
    if job.years_experience_max is not None and job.years_experience_max < cand_years - 1:
        exp, note = min(exp, 78.0), note + "; candidate may be over-qualified"
    dims["experience"] = _dim("experience", exp, note)
    if ymin is not None and ymin > 5:
        concerns.append(f"Requires {ymin:g}+ years of experience")
    elif ymin is not None and ymin <= cand_years:
        strengths.append(f"Experience requirement ({ymin:g}+ yrs) met")

    # seniority -----------------------------------------------------------------------------------
    sen = getattr(job.seniority, "value", job.seniority) or Seniority.UNKNOWN.value
    sen_scores = {"intern": 25, "junior": 80, "mid": 100, "senior": 86, "unknown": 82, "staff": 45, "lead": 38,
                  "principal": 10, "manager": 10}
    dims["seniority"] = _dim("seniority", sen_scores.get(sen, 70), f"{sen} level")
    if sen in ("staff", "lead", "principal", "manager"):
        concerns.append(f"{sen.capitalize()}-level role (above the candidate's current level)")

    # projects --------------------------------------------------------------------------------------
    job_themes = _themes(f"{job.title}\n{text}")
    if job_themes:
        overlap = job_themes & cand_themes
        projects = 35 + 65 * len(overlap) / len(job_themes)
        note = f"relevant themes: {', '.join(sorted(overlap)) or 'none'}"
        if {"agents", "llm_apps"} & overlap:
            strengths.append("Production agentic/LLM work matches the role's focus")
    else:
        projects, note = 50.0, "no clear project themes in the posting"
    dims["projects"] = _dim("projects", projects, note)

    # industry ----------------------------------------------------------------------------------------
    company = job.company
    ctx = " ".join([job.title, text[:6000], " ".join((company.industries or []) if company else []),
                    " ".join((company.tags or []) if company else []), (company.description or "") if company else ""])
    if _INDUSTRY_WEAK.search(ctx):
        industry, note = 35.0, "industry outside stated interests"
    elif _INDUSTRY_TOP.search(ctx):
        industry, note = 92.0, "AI product / agents"
    elif _INDUSTRY_GOOD.search(ctx):
        industry, note = 78.0, "devtools / automation / enterprise SaaS / fintech-insurtech"
    else:
        industry, note = 58.0, "general software"
    dims["industry"] = _dim("industry", industry, note)

    # education ---------------------------------------------------------------------------------------
    edu = extract_education(text)
    if edu.level == "phd":
        education, note = (18.0, "PhD required") if edu.required else (72.0, "PhD preferred")
    elif edu.level == "masters":
        education, note = (58.0, "Master's required") if edu.required else (85.0, "Master's preferred")
    elif edu.level == "bachelors":
        education, note = 100.0, "Bachelor's — BS in Artificial Intelligence satisfies it"
    else:
        education, note = 92.0, "no degree requirement stated"
    dims["education"] = _dim("education", education, note)
    if edu.level == "phd" and edu.required:
        concerns.append("PhD required")

    # language & location -----------------------------------------------------------------------------
    spoken = {fold_lang(x) for x in search.languages}
    lang_score, lang_note = 100.0, "English"
    for m in _LANG_REQ.finditer(text):
        lang = (m.group("lang1") or m.group("lang2") or "").capitalize()
        if fold_lang(lang) in spoken:
            continue
        sentence = text[max(0, m.start() - 80): m.end() + 60]
        if _LANG_OPTIONAL.search(sentence):
            lang_score, lang_note = min(lang_score, 78.0), f"{lang} is a plus"
        else:
            lang_score, lang_note = min(lang_score, 15.0), f"requires {lang}"
            concerns.append(f"Requires fluent {lang}")
            break
    if lang_score > 30 and ("German" not in search.languages and _GERMAN_POSTING.search(text)):
        lang_score, lang_note = 20.0, "posting written in German"
        concerns.append("Posting is written in German")
    if lang_score > 30 and ("Dutch" not in search.languages and _DUTCH_POSTING.search(text)):
        lang_score, lang_note = 20.0, "posting written in Dutch"
    countries = list(job.countries or [])
    excluded = set(search.excluded_countries or [])
    if countries and excluded and all(c in excluded for c in countries):
        lang_score, lang_note = 0.0, f"location excluded in settings ({', '.join(countries)})"
    elif countries and any(c in (search.priority_countries or []) for c in countries) and lang_score >= 90:
        lang_note += f"; priority country {', '.join(c for c in countries if c in search.priority_countries)}"
    dims["language_location"] = _dim("language_location", lang_score, lang_note)

    # role fit --------------------------------------------------------------------------------------------
    rf_score, rf_note = role_fit(job.title)
    dims["role_fit"] = _dim("role_fit", rf_score, rf_note)
    if rf_score >= 90:
        strengths.append(f"Role is on target ({rf_note})")
    elif rf_score < 40:
        concerns.append(f"Role is outside the target track ({rf_note})")

    # weighted total ------------------------------------------------------------------------------------
    weights = dict(weights)
    weights.setdefault("role_fit", ROLE_FIT_DEFAULT_WEIGHT)  # settings saved before role fit existed
    total_w = sum(w for k, w in weights.items() if k in dims) or 1.0
    score = sum(dims[k]["score"] * w for k, w in weights.items() if k in dims) / total_w
    if rf_score < 40:
        score = min(score, WEAK_ROLE_CAP)
    ordered = [dims[k] for k in weights if k in dims] + [d for k, d in dims.items() if k not in weights]
    top = sorted(ordered, key=lambda d: -d["score"])
    summary = (f"Heuristic fit {score:.0f}/100 — strongest: {top[0]['label'].lower()} ({top[0]['note']}); "
               f"weakest: {top[-1]['label'].lower()} ({top[-1]['note']}).")
    return MatchResult(
        score=round(_clamp(score), 1), dimensions=ordered, strengths=strengths[:5], concerns=concerns[:5],
        matched_skills=matched, missing_skills=missing,
        summary=summary,
    )


def fold_lang(s: str) -> str:
    return s.strip().lower()


# --------------------------------------------------------------------------------------------------
# compute_priority / recommendation_for
# --------------------------------------------------------------------------------------------------


def _salary_score(usd: float, floor: float, target: float) -> float:
    if usd <= 0:
        return 50.0
    if usd < floor:
        return _clamp(35 * usd / floor)
    if usd < target:
        return 35 + 50 * (usd - floor) / max(1.0, target - floor)
    return _clamp(85 + 15 * min(1.0, (usd - target) / max(1.0, 0.5 * target)))


def _search_prefs(search: SearchPrefs | None) -> SearchPrefs:
    if search is not None:
        return search
    try:
        from app.core.settings_store import get_section
        from app.db import session_scope

        with session_scope() as s:
            return get_section(s, "search", SearchPrefs)
    except Exception:  # noqa: BLE001 - scoring must work without a database
        return SearchPrefs()


def compute_priority(job: Job, match_score: float, scoring: ScoringPrefs, comp: CompensationPrefs,
                     company: Company | None, *, search: SearchPrefs | None = None,
                     now: datetime | None = None) -> tuple[float, dict]:
    """Objective-weighted priority 0-100 + breakdown {"match","category","competition","compensation","company",
    "freshness","weights","competition_level","competition_reasons","notes"}.

    ``search`` (for max_job_age_days) defaults to the stored Search settings.
    """
    notes: list[str] = []
    category = getattr(job.category, "value", job.category) or JobCategory.UNCLASSIFIED.value
    cat_score = float(scoring.category_values.get(category, scoring.category_values.get("unclassified", 25)))

    # compensation
    lo, hi = job.salary_usd_annual_min, job.salary_usd_annual_max
    usd = (lo + hi) / 2 if lo and hi else (hi or lo)
    relocation = category in RELOCATION_CATEGORIES
    floor = comp.min_relocation_salary_usd if relocation else comp.min_remote_salary_usd
    target = comp.target_relocation_salary_usd if relocation else comp.target_remote_salary_usd
    if usd:
        comp_score = _salary_score(usd, floor, target)
        notes.append(f"salary ~USD {usd:,.0f}/yr vs {'relocation' if relocation else 'remote'} "
                     f"floor {floor:,.0f} / target {target:,.0f}")
        if job.salary_currency and job.salary_currency.upper() in {c.upper() for c in comp.preferred_currencies}:
            comp_score = _clamp(comp_score + 3)
    else:
        comp_score = 50.0
        notes.append("salary unknown (neutral)")

    # company
    co_score = 50.0
    if company is not None:
        if company.quality_score is not None:
            co_score = 0.7 * float(company.quality_score) + 0.3 * 50
        status = company.sponsor_status or {}
        licensed = [c for c, v in status.items() if isinstance(v, dict) and v.get("licensed")]
        if licensed and any(c in (job.countries or []) for c in licensed):
            co_score += 15
            notes.append(f"licensed visa sponsor ({', '.join(licensed)})")
        elif licensed:
            co_score += 6
        tags = {t.lower() for t in (company.tags or [])}
        if "ai-native" in tags:
            co_score += 10
        if tags & {"relocation-known", "visa-sponsor", "sponsors-visas"}:
            co_score += 10
            notes.append("company known to relocate")
    co_score = _clamp(co_score)

    # competition (higher = fewer applicants per opening)
    competition = estimate_competition(job, company, famous=scoring.competition_famous_companies,
                                       well_known=scoring.competition_well_known_companies)
    if competition.level in ("high", "very_high"):
        notes.append(f"{LEVEL_LABELS[competition.level].lower()} competition: {competition.reasons[0]}")

    # freshness
    sp = _search_prefs(search)
    now = now or datetime.now(UTC)
    ref = job.posted_at or job.discovered_at
    if ref is None:
        fresh = 50.0
    else:
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=UTC)
        age = max(0.0, (now - ref).total_seconds() / 86400)
        max_age = max(1, sp.max_job_age_days)
        if age <= 3:
            fresh = 100.0
        elif age <= max_age:
            fresh = 100 - 80 * (age - 3) / max(1, max_age - 3)
        else:
            fresh = 5.0
        if job.posted_at is None:
            notes.append("posting date unknown (using discovery date)")

    w = dict(scoring.priority_weights)
    w.setdefault("competition", COMPETITION_DEFAULT_WEIGHT)  # settings saved before competition existed
    parts = {"match": float(match_score), "category": cat_score, "competition": competition.score,
             "compensation": comp_score, "company": co_score, "freshness": fresh}
    total_w = sum(w.get(k, 0) for k in parts) or 1.0
    priority = sum(parts[k] * w.get(k, 0) for k in parts) / total_w

    if match_score < WEAK_FIT_GATE:
        # A weak fit must not be lifted into "high priority" by category or salary alone.
        priority = min(priority, float(match_score) + 10.0)
        notes.append(f"weak fit (match {match_score:.0f} < {WEAK_FIT_GATE:.0f}) — capped")
    if category == JobCategory.NOT_ELIGIBLE.value:
        priority = min(priority, 15.0)
        notes.append("not eligible for a Pakistan-based candidate (capped)")
    risk = getattr(job.scam_risk, "value", job.scam_risk)
    if risk == RiskLevel.HIGH.value:
        priority = min(priority, 10.0)
        notes.append("high scam risk (capped)")
    elif risk == RiskLevel.MEDIUM.value:
        priority *= 0.85
        notes.append("medium risk flags (−15%)")
    if not job.is_active:
        priority = min(priority, 5.0)
        notes.append("job no longer active")
    breakdown = {k: round(v, 1) for k, v in parts.items()}
    breakdown["weights"] = dict(w)
    breakdown["competition_level"] = competition.level
    breakdown["competition_reasons"] = competition.reasons
    breakdown["notes"] = notes
    return round(_clamp(priority), 1), breakdown


def recommendation_for(priority: float, match_score: float, job: Job, scoring: ScoringPrefs) -> Recommendation:
    category = getattr(job.category, "value", job.category)
    risk = getattr(job.scam_risk, "value", job.scam_risk)
    if category == JobCategory.NOT_ELIGIBLE.value or risk == RiskLevel.HIGH.value or not job.is_active:
        return Recommendation.SKIP
    if priority >= scoring.high_priority_min + 8 and match_score >= 72:
        return Recommendation.APPLY_NOW
    if priority >= scoring.high_priority_min and match_score >= 60:
        return Recommendation.APPLY
    if priority >= scoring.high_priority_min - 20 or match_score >= 70:
        return Recommendation.CONSIDER
    return Recommendation.SKIP
