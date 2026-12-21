"""Agent 6 — CV Optimisation (+ supporting documents).

Tailoring never fabricates:
* ``tailor_deterministic`` only reorders (bullets within a role, skills, projects) and trims projects.
* ``tailor_with_llm`` lets Claude rephrase/select by *id*; the final CV is assembled from the master CV
  (companies, titles, dates, education, certifications copied verbatim) and every LLM-written line is
  validated (numbers, entities per role, buzzwords, blocked confirmations). Anything that fails is rolled
  back to the master wording and logged in ``changes``.

Tasks: ``cv.tailor`` {application_id, instructions?} and ``documents.generate``
{application_id? | job_id?, kind, instructions?}.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlalchemy import select

from app.agents.prompts.cv import CV_TAILOR_INSTRUCTIONS
from app.agents.prompts.documents import COMMON_RULES, KIND_INSTRUCTIONS, LENGTH_LIMITS
from app.core.settings_store import ModelPrefs, get_section
from app.core.untrusted import wrap
from app.db import session_scope
from app.documents.formatting import EMPLOYMENT_TYPE_LABELS, fmt_range, long_date, word_count
from app.documents.geo import country_name
from app.documents.relevance import job_profile, matched_keywords, score_text
from app.documents.render import DOC_TITLES, LetterContent, QAItem, cv_to_markdown
from app.documents.storage import document_dir, preferred_upload, write_cv_files, write_letter_files
from app.documents.tailoring import (
    droppable_role_ids,
    headline_from_job_title,
    headline_problems,
    kb_titles,
    keyword_coverage,
    keyword_support,
    profile_headline_terms,
    role_adds_value,
    unsupported_mentions,
)
from app.documents.validation import (
    TECH_VOCAB,
    KBContext,
    build_kb_context,
    check_text,
    contains_metric,
    find_blocked,
    find_buzzwords,
    numbers_in,
    split_sentences,
    unknown_entities,
)
from app.models import (
    Application,
    Company,
    CompanyResearch,
    Document,
    DocumentKind,
    DocumentStatus,
    Job,
)
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import DeferTask, PermanentError, RetryableError
from app.orchestrator.queue import enqueue
from app.orchestrator.registry import task
from app.profile.schema import CVData, Highlight, ProfileData, SkillGroup
from app.profile.service import current_master_cv, get_profile

log = logging.getLogger("atlas.cv_optimizer")

AGENT = "cv_optimizer"
LogFn = Callable[..., None]


# ============================================================================ job snapshot


@dataclass
class JobInfo:
    """Detached copy of the job fields the generators need (safe to use outside a DB session)."""

    id: int
    title: str
    company_name: str
    company_id: int | None = None
    description_text: str = ""
    skills_required: list[str] = field(default_factory=list)
    skills_nice: list[str] = field(default_factory=list)
    role_family: str | None = None
    location_raw: str | None = None
    countries: list[str] = field(default_factory=list)
    remote_type: str = "unknown"
    category: str = "unclassified"
    visa_sponsorship: str = "unknown"
    relocation: str = "unknown"
    salary_currency: str | None = None
    match_explanation: dict = field(default_factory=dict)
    apply_url: str | None = None
    source: str = ""
    source_url: str | None = None
    source_job_id: str = ""
    ats_type: str | None = None
    ats_slug: str | None = None
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_job(cls, job: Job, company_name: str | None = None, company: Company | None = None) -> JobInfo:
        return cls(
            id=job.id, title=job.title, company_name=company_name or job.company_name, company_id=job.company_id,
            description_text=job.description_text or "", skills_required=list(job.skills_required or []),
            skills_nice=list(job.skills_nice or []), role_family=job.role_family, location_raw=job.location_raw,
            countries=list(job.countries or []), remote_type=job.remote_type or "unknown",
            category=job.category or "unclassified", visa_sponsorship=job.visa_sponsorship or "unknown",
            relocation=job.relocation or "unknown", salary_currency=job.salary_currency,
            match_explanation=dict(job.match_explanation or {}), apply_url=job.apply_url, source=job.source or "",
            source_url=job.source_url, source_job_id=str(job.source_job_id or ""),
            ats_type=company.ats_type if company else None, ats_slug=company.ats_slug if company else None,
            raw=dict(job.raw or {}) if isinstance(job.raw, dict) else {},
        )


def latest_dossier(db, company_id: int | None) -> dict:
    if not company_id:
        return {}
    row = db.scalar(
        select(CompanyResearch).where(CompanyResearch.company_id == company_id)
        .order_by(CompanyResearch.created_at.desc()).limit(1)
    )
    if row is None:
        return {}
    return {"summary": row.summary or "", **(row.dossier or {})}


def _llm_available(llm: Any) -> bool:
    if llm is None:
        return False
    try:
        return bool(llm.available())
    except Exception:  # noqa: BLE001
        return False


def _model_name(db) -> str | None:
    try:
        return get_section(db, "models", ModelPrefs).for_agent(AGENT).model
    except Exception:  # noqa: BLE001
        return None


def _job_block(job: JobInfo) -> str:
    lines = [f"Title: {job.title}", f"Company: {job.company_name}"]
    loc = job.location_raw or ", ".join(job.countries)
    if loc:
        lines.append(f"Location: {loc}")
    lines.append(f"Work model: {job.remote_type}; opportunity category: {job.category}")
    if job.skills_required:
        lines.append("Required skills (from the posting): " + ", ".join(map(str, job.skills_required[:30])))
    if job.skills_nice:
        lines.append("Nice-to-have skills: " + ", ".join(map(str, job.skills_nice[:30])))
    me = job.match_explanation or {}
    if me.get("matched_skills") or me.get("missing_skills"):
        lines.append(f"Internal match notes — matched: {', '.join(me.get('matched_skills') or [])}; "
                     f"missing (do NOT claim): {', '.join(me.get('missing_skills') or [])}")
    lines.append("Job description:\n" + wrap(job.description_text[:14000], f"job:{job.id}"))
    return "\n".join(lines)


def _dossier_block(dossier: dict, company_id: int | None) -> str:
    if not dossier:
        return "(no company research available)"
    keep = {k: dossier.get(k) for k in ("summary", "product", "problems_solved", "customers", "tech_stack",
                                        "engineering_direction", "recent_developments", "candidate_fit",
                                        "outreach_angles") if dossier.get(k)}
    return wrap(json.dumps(keep, ensure_ascii=False)[:9000], f"company-research:{company_id}")


def _dossier_text(dossier: dict) -> str:
    return json.dumps(dossier, ensure_ascii=False) if dossier else ""


# ============================================================================ shared tailoring helpers


def _reorder(items: list, keyfn: Callable[[Any], float]) -> list:
    scored = [(keyfn(x), i, x) for i, x in enumerate(items)]
    return [x for _, _, x in sorted(scored, key=lambda t: (-t[0], t[1]))]


def _kb_titles(cv: CVData) -> list[str]:
    return kb_titles(cv)


def _evidenced_skills(profile: ProfileData, cv: CVData) -> dict[str, tuple[str, str]]:
    """Skills evidenced anywhere in the KB: lower-case skill -> (spelling, evidencing id)."""
    ev: dict[str, tuple[str, str]] = {}
    for e in cv.experience:
        for t in [*e.tech, *(s for h in e.highlights for s in h.skills)]:
            ev.setdefault(t.lower(), (t, e.id))
    for p in cv.projects:
        for t in [*p.tech, *(s for h in p.highlights for s in h.skills)]:
            ev.setdefault(t.lower(), (t, p.id))
    for f in profile.facts:
        if f.usable_in_documents:
            for t in f.tags:
                if t.lower() in TECH_VOCAB or any(c.isupper() for c in t):
                    ev.setdefault(t.lower(), (t, f.id))
    return ev


def _skill_evidence(profile: ProfileData, cv: CVData) -> dict[str, str]:
    """Skills evidenced anywhere in the KB (lower-case skill -> evidencing id)."""
    return {k: v[1] for k, v in _evidenced_skills(profile, cv).items()}


def _headline_terms(profile: ProfileData, cv: CVData) -> set[str]:
    return profile_headline_terms(profile.model_copy(update={"cv": cv}))


def tailored_headline(job: Any, profile: ProfileData, cv: CVData, proposed: str | None = None
                      ) -> tuple[str, list[dict]]:
    """The CV headline for this job: Claude's proposal if it passes the guard, else the job title adapted
    deterministically, else the master headline."""
    allowed = _headline_terms(profile, cv)
    titles = _kb_titles(cv)
    company = getattr(job, "company_name", None)
    changes: list[dict] = []
    proposed = re.sub(r"\s+", " ", proposed or "").strip().strip(".")
    if proposed:
        problems = headline_problems(proposed, allowed_terms=allowed, company=company, kb_titles=titles)
        if not problems:
            return proposed, changes
        changes.append({"section": "headline", "item_id": None, "change": f"headline '{proposed}' not used",
                        "reason": "; ".join(problems)})
    adapted = headline_from_job_title(getattr(job, "title", "") or "", allowed_terms=allowed, company=company,
                                      kb_titles=titles)
    if adapted:
        return adapted, changes
    return cv.basics.headline, changes


def _dropped_roles(cv: CVData, job: Any, llm_include: dict[str, bool] | None = None) -> dict[str, str]:
    """Droppable roles left out for this job: id -> reason."""
    out: dict[str, str] = {}
    for e in cv.experience:
        if e.id not in droppable_role_ids(cv):
            continue
        if not role_adds_value(e, job):
            out[e.id] = (f"Part-time {e.title} role overlaps full-time work and adds little for this job; "
                         "left out to give the space to more relevant experience")
        elif llm_include is not None and llm_include.get(e.id) is False:
            out[e.id] = "Left out: less relevant to this job than the full-time experience"
    return out


_STEM_RE = re.compile(r"[a-z]{4,}")
_BULLET_VERB_RE = re.compile(r"^[A-Z][a-z]+(?:ed|es|s)\b")


def _bullet_worthy(text: str, metrics: list[str]) -> bool:
    """A fact reads as a CV bullet when it starts with a verb ("Developed …", "Handles …") or has a metric."""
    return bool(metrics) or bool(_BULLET_VERB_RE.match((text or "").strip()))


def _stems(text: str) -> set[str]:
    return {w[:6] for w in _STEM_RE.findall((text or "").lower())}


def _duplicates(text: str, existing: list[str]) -> bool:
    mine = _stems(text)
    for t in existing:
        if fuzz.token_set_ratio(text, t) >= 80:
            return True
        if mine and len(mine & _stems(t)) / len(mine) >= 0.35:
            return True
    return False


def _metric_distorted(text: str, metric: str) -> bool:
    """True when ``text`` uses a ranged or percentage metric's numbers without the metric's exact wording
    ("300 seconds to 50–70 seconds" → "from 300s to 50s"). Single plain numbers are covered by the number check."""
    if contains_metric(text, metric):
        return False
    nums = numbers_in(metric)
    have = {(n.value, n.percent) for n in numbers_in(text)}
    present = [n for n in nums if (n.value, n.percent) in have]
    if len(nums) >= 2:
        return len(present) >= 2
    return bool(nums) and nums[0].percent and bool(present)


def _end_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip().lstrip("•-–— ").strip()
    if text and text[-1] not in ".!?":
        text += "."
    return text[:1].upper() + text[1:] if text else text


# ============================================================================ deterministic tailoring


def tailor_deterministic(cv: CVData, job: Any, profile: ProfileData
                         ) -> tuple[CVData, list[dict], dict[str, int]]:
    """No-LLM tailoring from the knowledge base. Returns (cv, changes, bullet priorities).

    * headline: the job title adapted truthfully (seniority/level/company removed, KB-evidenced words only);
    * a part-time teaching role held alongside full-time work is left out unless the job values teaching;
    * bullets reordered within each role (never across roles); verified facts about a role, project or the
      degree are added verbatim as optional (priority 3) bullets — the layout fitter keeps them if they fit;
    * skill groups and skills reordered; projects ranked (the 2–3 most relevant kept).
    Employers, titles, dates, bullet wording and the summary are the master's."""
    jp = job_profile(job)
    out = cv.model_copy(deep=True)
    changes: list[dict] = []
    priorities: dict[str, int] = {}

    headline, hl_changes = tailored_headline(job, profile, cv)
    changes += hl_changes
    if headline != cv.basics.headline:
        out.basics.headline = headline
        changes.append({"section": "headline", "item_id": None, "change": f"headline: {headline}",
                        "reason": f"Matches the role applied for ({getattr(job, 'title', '')}) without claiming "
                                  "a level or skill the knowledge base doesn't show"})

    dropped = _dropped_roles(cv, job)
    for rid, reason in dropped.items():
        changes.append({"section": "experience", "item_id": rid, "change": "left out role", "reason": reason})
    out.experience = [e for e in out.experience if e.id not in dropped]

    facts_by_item: dict[str, list] = {}
    for f in profile.facts:
        if f.usable_in_documents and f.relates_to and "company" not in [t.lower() for t in f.tags]:
            facts_by_item.setdefault(f.relates_to, []).append(f)

    def with_facts(item_id: str, highlights: list[Highlight], current: bool = False) -> list[Highlight]:
        ordered = _reorder(highlights, lambda h: score_text(h.text, jp, h.skills))
        for i, h in enumerate(ordered):
            priorities[h.id] = 1 if i < (2 if current else 1) else 2
        extra = []
        for f in _reorder(facts_by_item.get(item_id, []), lambda f: score_text(f.text, jp, f.tags)):
            if not _bullet_worthy(f.text, f.metrics) or _duplicates(f.text, [h.text for h in ordered + extra]):
                continue
            hl = Highlight(id=f"{item_id}-{f.id}", text=_end_sentence(f.text), metrics=list(f.metrics), source=f.id)
            priorities[hl.id] = 3
            extra.append(hl)
        if extra:
            changes.append({"section": "experience" if item_id.startswith("exp") else "projects", "item_id": item_id,
                            "change": "added verified detail: " + ", ".join(h.source for h in extra),
                            "reason": "Facts from your knowledge base about this item; kept if they fit the page"})
        return ordered + extra

    for i, e in enumerate(out.experience):
        new = with_facts(e.id, e.highlights, current=i == 0)
        if [h.id for h in new[:len(e.highlights)]] != [h.id for h in e.highlights]:
            hits = matched_keywords(new[0].text + " " + " ".join(new[0].skills), jp)
            changes.append({
                "section": "experience", "item_id": e.id,
                "change": "reordered bullets: " + ", ".join(h.id for h in new[:len(e.highlights)]),
                "reason": "Most job-relevant achievement first" + (f" (matches {', '.join(hits)})" if hits else ""),
            })
        e.highlights = new

    def proj_score(p) -> float:
        return score_text(p.name + "\n" + "\n".join(h.text for h in p.highlights), jp, [*p.tech])

    ranked = sorted(((proj_score(p), i, p) for i, p in enumerate(out.projects)), key=lambda t: (-t[0], t[1]))
    if ranked:
        top = ranked[0][0]
        keep = [t for j, t in enumerate(ranked[:3]) if j < 2 or top <= 0 or t[0] >= 0.25 * top]
        for _, _, p in ranked:
            if all(p is not k[2] for k in keep):
                changes.append({"section": "projects", "item_id": p.id, "change": "removed project",
                                "reason": "Least relevant to this job; the 2–3 most relevant projects are kept"})
        new_projects = []
        for _, _, p in keep:
            p.highlights = with_facts(p.id, p.highlights)
            new_projects.append(p)
        if [p.id for p in new_projects] != [p.id for p in cv.projects if any(p.id == q.id for q in new_projects)]:
            changes.append({"section": "projects", "item_id": None,
                            "change": "reordered projects: " + ", ".join(p.id for p in new_projects),
                            "reason": "Most relevant project first"})
        out.projects = new_projects

    for ed in out.education:
        extra = []
        for f in facts_by_item.get(ed.id, []):
            if _bullet_worthy(f.text, f.metrics) and not _duplicates(f.text, [h.text for h in ed.highlights + extra]):
                hl = Highlight(id=f"{ed.id}-{f.id}", text=_end_sentence(f.text), metrics=list(f.metrics), source=f.id)
                priorities[hl.id] = 3
                extra.append(hl)
        if extra:
            ed.highlights = [*ed.highlights, *extra]
            changes.append({"section": "education", "item_id": ed.id,
                            "change": "added verified detail: " + ", ".join(h.source for h in extra),
                            "reason": "Facts from your knowledge base; kept if they fit the page"})

    new_groups = []
    for g in out.skills:
        skills = _reorder(g.skills, lambda s: score_text(s, jp))
        new_groups.append(SkillGroup(name=g.name, skills=skills))
    group_order = _reorder(new_groups, lambda g: sum(score_text(s, jp) for s in g.skills) / (len(g.skills) ** 0.5 or 1))
    if [g.name for g in group_order] != [g.name for g in out.skills] or any(
        a.skills != b.skills for a, b in zip(new_groups, out.skills, strict=False)
    ):
        changes.append({"section": "skills", "item_id": None, "change": "reordered skill groups and skills",
                        "reason": "Skills named in the job first: " + ", ".join(jp.top(6))})
    out.skills = group_order
    return out, changes, priorities


# ============================================================================ LLM tailoring


class DraftBullet(BaseModel):
    text: str
    sources: list[str] = Field(default_factory=list)
    priority: int = 2


class DraftItem(BaseModel):
    item_id: str
    include: bool = True
    bullets: list[DraftBullet] = Field(default_factory=list)


class DraftSkillGroup(BaseModel):
    name: str
    skills: list[str] = Field(default_factory=list)


class ChangeNote(BaseModel):
    section: str
    item_id: str = ""
    change: str
    reason: str


class CVDraft(BaseModel):
    headline: str
    headline_reason: str = ""
    summary: str
    summary_sources: list[str] = Field(default_factory=list)
    experience: list[DraftItem] = Field(default_factory=list)
    projects: list[DraftItem] = Field(default_factory=list)
    education: list[DraftBullet] = Field(default_factory=list)
    skills: list[DraftSkillGroup] = Field(default_factory=list)
    keywords_used: list[str] = Field(default_factory=list)
    changes: list[ChangeNote] = Field(default_factory=list)


def _knowledge_block(cv: CVData, profile: ProfileData, job: Any, kb: KBContext) -> str:
    facts_by_item: dict[str | None, list] = {}
    for f in profile.facts:
        if f.usable_in_documents:
            facts_by_item.setdefault(f.relates_to, []).append(f)
    droppable = droppable_role_ids(cv)
    lines = ["EXPERIENCE (in CV order)"]
    for i, e in enumerate(cv.experience):
        tags = [EMPLOYMENT_TYPE_LABELS.get(e.employment_type or "", e.employment_type or "")]
        if i == 0 and not e.end:
            tags.append("CURRENT ROLE")
        head = f"{e.id} | {e.title} @ {e.company} | {fmt_range(e.start, e.end)} | {', '.join(t for t in tags if t)}"
        if e.id in droppable:
            valued = role_adds_value(e, job)
            head += (" | DROPPABLE (side role overlapping full-time work) — this job "
                     + ("values teaching/enablement/customer-facing work: include it with 1–2 bullets"
                        if valued else "does not value this kind of work: include=false"))
        lines.append(head)
        if e.context:
            lines.append(f"  context: {e.context}")
        if e.tech:
            lines.append(f"  tech: {', '.join(e.tech)}")
        lines += [f"  {h.id}: {h.text}" for h in e.highlights]
        lines += [f"  {f.id} (fact): {f.text}" for f in facts_by_item.get(e.id, [])]
    lines.append("\nPROJECTS")
    for p in cv.projects:
        lines.append(f"{p.id} | {p.name}" + (f" | {p.context}" if p.context else ""))
        if p.tech:
            lines.append(f"  tech: {', '.join(p.tech)}")
        lines += [f"  {h.id}: {h.text}" for h in p.highlights]
        lines += [f"  {f.id} (fact): {f.text}" for f in facts_by_item.get(p.id, [])]
    lines.append("\nEDUCATION (degree, dates, GPA and honours are shown by the system)")
    for ed in cv.education:
        lines.append(f"{ed.id} | {ed.degree} @ {ed.institution} | {ed.start[:4]}–{ed.end[:4]} | GPA {ed.gpa or '-'} | "
                     f"honours: {'; '.join(ed.honors) or '-'}")
        lines += [f"  {f.id} (fact): {f.text}" for f in facts_by_item.get(ed.id, [])]
    general = facts_by_item.get(None, [])
    if general:
        lines.append("\nGENERAL FACTS (summary only)")
        lines += [f"  {f.id}: {f.text}" for f in general]
    lines.append("\nCV SKILL GROUPS (existing names)")
    lines += [f"  {g.name}: {', '.join(g.skills)}" for g in cv.skills]
    listed = {s.lower() for g in cv.skills for s in g.skills}
    extra = [f"{spelling} ({src})" for low, (spelling, src) in _evidenced_skills(profile, cv).items()
             if low not in listed]
    if extra:
        lines.append("\nSKILLS EVIDENCED ELSEWHERE (may be added to a group): " + ", ".join(extra))
    if kb.blocked_terms:
        lines.append("\nUNRESOLVED (never mention): " + ", ".join(sorted(kb.blocked_terms)))
    return "\n".join(lines)


def _source_texts(item_id: str, sources: list[str], kb: KBContext, facts: dict) -> tuple[list[str], list[str], list[str]]:
    """(valid source ids, their texts, metrics of cited highlights/facts) for sources that belong to ``item_id``."""
    ok, texts, metrics = [], [], []
    for sid in dict.fromkeys(s.strip() for s in sources):
        if kb.highlight_parent.get(sid) == item_id:
            ok.append(sid)
            texts.append(kb.highlight_text[sid])
        elif sid in facts and facts[sid].relates_to == item_id:
            ok.append(sid)
            texts.append(facts[sid].text)
            metrics += list(facts[sid].metrics)
    return ok, texts, metrics


def tailor_with_llm(
    cv: CVData, job: Any, profile: ProfileData, *, llm: Any, dossier: dict | None = None,
    instructions: str | None = None, fact_check_notes: list[str] | None = None,
) -> tuple[CVData, list[dict], dict[str, int]]:
    """Claude writes the CV for this job from cited knowledge-base sources; every line is validated here and
    the CV is assembled with master metadata. Returns (cv, changes, bullet priorities)."""
    profile = profile.model_copy(update={"cv": cv})
    kb = build_kb_context(profile)
    base, _det_changes, det_prio = tailor_deterministic(cv, job, profile)
    jp = job_profile(job)
    supported, unsupported = keyword_support(job, kb.corpus)
    suggestion = headline_from_job_title(getattr(job, "title", "") or "", allowed_terms=_headline_terms(profile, cv),
                                         company=getattr(job, "company_name", None), kb_titles=_kb_titles(cv))
    user = "\n\n".join([
        "JOB\n" + _job_block(job),
        "COMPANY DOSSIER (context only — company facts never go into the CV)\n"
        + _dossier_block(dossier or {}, getattr(job, "company_id", None)),
        "TARGET\n"
        f"- Job title: {getattr(job, 'title', '')}\n"
        f"- SYSTEM SUGGESTION for the headline: {suggestion or '(the title cannot be adapted truthfully — choose the closest truthful engineering title)'}\n"
        f"- Master CV headline: {cv.basics.headline}",
        "JOB KEYWORDS\n"
        f"- Supported by the knowledge base: {', '.join(supported) or '(none named)'}\n"
        f"- NOT supported — never write: {', '.join(unsupported) or '(none)'}\n"
        f"- Job concepts by weight: {', '.join(jp.top(12))}",
        "KNOWLEDGE BASE (cite these ids)\n" + _knowledge_block(cv, profile, job, kb),
        *([f"USER INSTRUCTIONS (from the candidate):\n{instructions.strip()}"] if instructions else []),
        *(["FACT-CHECK OF YOUR PREVIOUS DRAFT\nA claim-by-claim check against the knowledge base found these "
           "claims unsupported. Write the CV again so that none of them appears in any form; say only what "
           "the cited sources state.\n" + "\n".join(f"- {n}" for n in fact_check_notes)]
          if fact_check_notes else []),
    ])
    draft: CVDraft = llm.structured(purpose="cv.tailor", instructions=CV_TAILOR_INSTRUCTIONS, user=user, schema=CVDraft)

    changes: list[dict] = []
    priorities: dict[str, int] = {}
    facts = {f.id: f for f in profile.facts if f.usable_in_documents}
    item_section = ({e.id: "experience" for e in cv.experience} | {p.id: "projects" for p in cv.projects}
                    | {ed.id: "education" for ed in cv.education})

    def build_bullets(item_id: str, bullets: list[DraftBullet], master: list[Highlight], *, min_keep: int = 1,
                      max_keep: int = 8) -> list[Highlight]:
        section = item_section.get(item_id, "cv")
        accepted: list[Highlight] = []
        cited: set[str] = set()
        rejected_sources: list[tuple[list[str], int]] = []
        for i, b in enumerate(bullets):
            text = _end_sentence(b.text)
            prio = b.priority if b.priority in (1, 2, 3) else 2
            src_ids, src_texts, fact_metrics = _source_texts(item_id, b.sources, kb, facts)
            problems: list[str] = []
            if not src_ids:
                problems.append("no valid source for this item")
            else:
                problems += [str(x) for x in check_text(text, kb, number_sources=src_texts,
                                                        entity_corpus=kb.corpus_for(item_id), allow_first_person=False)]
                cited_metrics = [m for h in master if h.id in src_ids for m in h.metrics] + fact_metrics
                problems += [f"metric not kept verbatim: {m}" for m in cited_metrics if _metric_distorted(text, m)]
            bad_kw = unsupported_mentions(text, unsupported)
            if bad_kw:
                problems.append("claims unsupported job keywords: " + ", ".join(bad_kw))
            if not 20 <= len(text) <= 340:
                problems.append(f"length {len(text)} characters")
            if not problems and any(fuzz.token_set_ratio(text, h.text) >= 85 for h in accepted):
                problems.append("repeats another bullet")
            if problems:
                changes.append({"section": section, "item_id": f"{item_id}#{i + 1}", "change": "bullet dropped",
                                "reason": "; ".join(dict.fromkeys(problems))[:400] + f" — “{text[:90]}”"})
                rejected_sources.append(([s for s in src_ids if s in kb.highlight_text], prio))
                continue
            metrics = [m for h in master if h.id in src_ids for m in h.metrics if contains_metric(text, m)]
            metrics += [m for m in fact_metrics if contains_metric(text, m)]
            hl = Highlight(id=f"{item_id}-t{len(accepted) + 1}", text=text, metrics=metrics,
                           skills=[s for h in master if h.id in src_ids for s in h.skills],
                           source="tailored:" + ",".join(src_ids))
            accepted.append(hl)
            priorities[hl.id] = prio
            cited.update(src_ids)
        # A rejected bullet must not lose its content: restore the master wording of what it covered.
        by_id = {h.id: h for h in master}
        for src_ids, prio in rejected_sources:
            for sid in src_ids:
                if sid not in cited and sid in by_id and len(accepted) < max_keep:
                    h = by_id[sid].model_copy()
                    accepted.append(h)
                    priorities[h.id] = prio
                    cited.add(sid)
                    changes.append({"section": section, "item_id": sid, "change": "kept master wording",
                                    "reason": "The rewritten bullet failed validation"})
        if len(accepted) < min_keep:
            for h in master:
                if h.id not in cited and len(accepted) < min_keep:
                    accepted.append(h.model_copy())
                    priorities[h.id] = priorities.get(h.id, det_prio.get(h.id, 2))
                    cited.add(h.id)
        lost = [m for h in master if h.id in cited for m in h.metrics
                if not any(contains_metric(a.text, m) for a in accepted)]
        if lost:
            changes.append({"section": section, "item_id": item_id, "change": "metric not shown",
                            "reason": "Cited but not kept in any bullet: " + "; ".join(lost)})
        return accepted[:max_keep]

    # -- experience (master order and metadata) ------------------------------------------------------
    by_item = {d.item_id.strip(): d for d in draft.experience}
    dropped = _dropped_roles(cv, job, {k: v.include for k, v in by_item.items()})
    experience = []
    det_exp = {e.id: e for e in base.experience}
    for i, e in enumerate(cv.experience):
        if e.id in dropped:
            changes.append({"section": "experience", "item_id": e.id, "change": "left out role", "reason": dropped[e.id]})
            continue
        d = by_item.get(e.id)
        if d is not None and not d.include and e.id not in droppable_role_ids(cv):
            changes.append({"section": "experience", "item_id": e.id, "change": "kept role",
                            "reason": "Full-time roles are always shown (no gaps in the history)"})
        master_order = det_exp[e.id].highlights if e.id in det_exp else e.highlights
        master = [h for h in master_order if h.id in {x.id for x in e.highlights}]
        if d is None or not d.bullets:
            hl = [h.model_copy() for h in master]
            for j, h in enumerate(hl):
                priorities[h.id] = 1 if j < (2 if i == 0 else 1) else 2
            changes.append({"section": "experience", "item_id": e.id, "change": "kept master bullets",
                            "reason": "No tailored bullets proposed for this role"})
        else:
            hl = build_bullets(e.id, d.bullets, master, min_keep=min(2 if i == 0 else 1, len(master) or 1))
        experience.append(e.model_copy(update={"highlights": hl}))

    # -- projects ---------------------------------------------------------------------------------
    proj_by_id = {p.id: p for p in cv.projects}
    chosen: list[DraftItem] = []
    for d in draft.projects:
        pid = d.item_id.strip()
        if pid in proj_by_id and all(c.item_id.strip() != pid for c in chosen):
            chosen.append(d)
    chosen = chosen[:3]
    for p in base.projects:  # at least two projects, from the deterministic ranking
        if len(chosen) >= min(2, len(cv.projects)):
            break
        if all(c.item_id.strip() != p.id for c in chosen):
            chosen.append(DraftItem(item_id=p.id, bullets=[]))
    projects = []
    for d in chosen:
        p = proj_by_id[d.item_id.strip()]
        if d.bullets:
            hl = build_bullets(p.id, d.bullets, p.highlights, max_keep=4)
        else:
            hl = [h.model_copy() for h in p.highlights]
            for j, h in enumerate(hl):
                priorities[h.id] = 2 if j == 0 else 3
        projects.append(p.model_copy(update={"highlights": hl}))
    for p in cv.projects:
        if p.id not in {x.id for x in projects}:
            changes.append({"section": "projects", "item_id": p.id, "change": "removed project",
                            "reason": "Less relevant to this job than the projects kept"})

    # -- education bullets from education facts ---------------------------------------------------------
    education = [ed.model_copy(deep=True) for ed in cv.education]
    for ed in education:
        mine = [b for b in draft.education if any(facts.get(s.strip()) and facts[s.strip()].relates_to == ed.id
                                                   for s in b.sources)]
        if mine:
            extra = build_bullets(ed.id, mine[:3], [], min_keep=0, max_keep=3)
            for h in extra:
                priorities[h.id] = max(priorities.get(h.id, 3), 2)
            ed.highlights = [*ed.highlights, *extra]

    # -- skills --------------------------------------------------------------------------------------
    groups = _tailor_skills(draft.skills, base.skills, cv, profile, supported, unsupported, changes)

    # -- headline and summary --------------------------------------------------------------------------
    headline, hl_changes = tailored_headline(job, profile, cv, draft.headline)
    changes += hl_changes
    if headline != cv.basics.headline:
        changes.append({"section": "headline", "item_id": None, "change": f"headline: {headline}",
                        "reason": _clean_reason(draft.headline_reason) or f"Matches the role: {getattr(job, 'title', '')}"})
    summary = cv.summary
    proposed = re.sub(r"\s+", " ", draft.summary or "").strip()
    if proposed and proposed != cv.summary:
        problems = [str(i) for i in check_text(proposed, kb, number_sources=[kb.corpus], entity_corpus=kb.corpus,
                                               allow_first_person=False)]
        n_sent = len(split_sentences(proposed))
        if not 2 <= n_sent <= 5 or len(proposed) > 720:
            problems.append(f"{n_sent} sentences / {len(proposed)} chars (want 3–4 sentences)")
        bad_kw = unsupported_mentions(proposed, unsupported)
        if bad_kw:
            problems.append("claims unsupported job keywords: " + ", ".join(bad_kw))
        for rid in dropped:
            company = next(e.company for e in cv.experience if e.id == rid)
            if company.lower() in proposed.lower():
                problems.append(f"mentions {company}, which is left out of this CV")
        if problems:
            changes.append({"section": "summary", "item_id": None, "change": "summary rewrite rolled back to master",
                            "reason": "; ".join(problems)[:400]})
        else:
            summary = proposed
            changes.append({"section": "summary", "item_id": None, "change": "rewrote summary for this job",
                            "reason": "Built from " + (", ".join(draft.summary_sources[:10]) or "the knowledge base")})

    tailored = cv.model_copy(update={
        "summary": summary, "skills": groups, "experience": experience, "projects": projects,
        "basics": cv.basics.model_copy(update={"headline": headline}, deep=True), "education": education,
        "certifications": [c.model_copy(deep=True) for c in cv.certifications],
    })
    leaked = find_blocked(cv_to_markdown(tailored), kb.blocked_terms)
    if leaked:  # defence in depth — every path above already checks; never ship it
        raise ValueError(f"tailored CV mentions unresolved items: {leaked}")
    for note in draft.changes[:10]:
        changes.append({"section": note.section[:40] or "cv", "item_id": note.item_id or None,
                        "change": _clean_reason(note.change)[:200], "reason": _clean_reason(note.reason)})
    changes.append(keyword_change(tailored, supported, unsupported))
    return tailored, changes, priorities


def keyword_change(cv: CVData, supported: list[str], unsupported: list[str]) -> dict:
    present, missing = keyword_coverage(cv_to_markdown(cv), supported)
    parts = [f"reflected: {', '.join(present) or 'none'}"]
    if missing:
        parts.append(f"supported but not placed: {', '.join(missing)}")
    if unsupported:
        parts.append(f"not claimed (no evidence in your knowledge base): {', '.join(unsupported)}")
    return {"section": "keywords", "item_id": None,
            "change": f"job keywords covered {len(present)}/{len(supported)}", "reason": "; ".join(parts)}


MIN_SKILLS = 20  # a tailored skills section keeps at least this many of the CV's skills


def _tailor_skills(proposed: list[DraftSkillGroup], det_groups: list[SkillGroup], cv: CVData, profile: ProfileData,
                   supported: list[str], unsupported: list[str], changes: list[dict]) -> list[SkillGroup]:
    """Claude's grouping/selection of skills, restricted to existing group names and KB-evidenced skills."""
    canonical = {s.lower(): s for g in cv.skills for s in g.skills}
    home = {s.lower(): g.name for g in cv.skills for s in g.skills}
    evidenced = _evidenced_skills(profile, cv)
    names = {g.name.lower(): g.name for g in cv.skills}
    out: dict[str, list[str]] = {}
    used: set[str] = set()
    added: list[str] = []
    rejected: list[str] = []
    for g in proposed:
        name = names.get(g.name.strip().lower())
        if name is None:
            rejected += [f"group '{g.name}'"]
            continue
        for raw in g.skills:
            low = raw.strip().lower()
            if not low or low in used:
                continue
            if low in canonical:
                skill = canonical[low]
            elif low in evidenced and not unsupported_mentions(raw, unsupported) and len(added) < 6:
                skill = evidenced[low][0]
                added.append(f"{skill} ({evidenced[low][1]})")
            else:
                rejected.append(raw.strip())
                continue
            out.setdefault(name, []).append(skill)
            used.add(low)
    groups = [SkillGroup(name=n, skills=s) for n, s in out.items() if s]
    floor = min(MIN_SKILLS, len(canonical))
    def covered(skill: str) -> bool:  # "TypeScript" covers "JavaScript/TypeScript" and the reverse
        low = skill.lower()
        return low in used or any(part in used for part in low.split("/")) or any(
            low in u.split("/") for u in used)

    if len(groups) >= 4 and len(used) < floor:  # too thin for ATS keyword matching: top up round-robin
        depth = max((len(g.skills) for g in det_groups), default=0)
        for i in range(depth):
            for g in det_groups:
                if len(used) >= floor or i >= len(g.skills) or covered(g.skills[i]):
                    continue
                target = next((x for x in groups if x.name == g.name), None)
                if target is None:
                    target = SkillGroup(name=g.name, skills=[])
                    groups.append(target)
                target.skills.append(g.skills[i])
                used.add(g.skills[i].lower())
    if len(groups) < 4:
        changes.append({"section": "skills", "item_id": None, "change": "kept the full skill list, reordered",
                        "reason": f"Proposed selection had {len(groups)} group(s); at least 4 are kept"})
        return [g.model_copy(deep=True) for g in det_groups]
    # Never drop a listed skill the job asks for.
    for kw in supported:
        low = kw.lower()
        if low in canonical and not covered(canonical[low]):
            target = next((g for g in groups if g.name == home[low]), None)
            if target is None:
                target = SkillGroup(name=home[low], skills=[])
                groups.append(target)
            target.skills.append(canonical[low])
            used.add(low)
    dropped = [s for s in canonical.values() if s.lower() not in used]
    changes.append({"section": "skills", "item_id": None, "change": "selected and ordered skills for this job",
                    "reason": "; ".join(x for x in [
                        f"order: {', '.join(g.name for g in groups)}",
                        f"added from your knowledge base: {', '.join(added)}" if added else "",
                        f"left out as less relevant: {', '.join(dropped)}" if dropped else "",
                        f"rejected (not in your knowledge base): {', '.join(rejected)}" if rejected else "",
                    ] if x)[:600]})
    return groups


def _clean_reason(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:300]


# ============================================================================ storage + QA


def run_document_qa(document_id: int, *, fact_claims: list[str] | None = None) -> str | None:
    """QA via the QA agent (in-process) when importable, else enqueue ``qa.document``. ``fact_claims`` is a
    Claude fact-check already run on the document's text (see ``qa.fact_check_claims``)."""
    try:
        from app.agents.qa import qa_document
    except ImportError:
        enqueue(kinds.QA_DOCUMENT, {"document_id": document_id}, dedupe_key=f"qa-doc:{document_id}",
                entity_type="document", entity_id=document_id, title="Quality-checking a document")
        return None
    try:
        with session_scope() as s:
            doc = s.get(Document, document_id)
            if doc is None:
                return None
            qa_document(s, doc, get_profile(s), fact_claims=fact_claims)
            return doc.qa_status
    except Exception:  # noqa: BLE001 - QA problems must not lose the document
        log.exception("in-process QA failed for document %s; queueing qa.document", document_id)
        enqueue(kinds.QA_DOCUMENT, {"document_id": document_id}, dedupe_key=f"qa-doc:{document_id}",
                entity_type="document", entity_id=document_id)
        return None


def _previous(db, kind: str, application_id: int | None, job_id: int | None) -> Document | None:
    q = select(Document).where(Document.kind == kind, Document.status != DocumentStatus.SUPERSEDED.value)
    q = q.where(Document.application_id == application_id) if application_id else q.where(
        Document.job_id == job_id, Document.application_id.is_(None))
    return db.scalar(q.order_by(Document.version.desc(), Document.id.desc()).limit(1))


def _supersede_and_add(db, doc: Document, prev_id: int | None) -> None:
    if prev_id:
        prev = db.get(Document, prev_id)
        if prev is not None:
            prev.status = DocumentStatus.SUPERSEDED.value
            doc.parent_id = prev.id
    db.add(doc)
    db.flush()


def _claim_present(message: str, text: str) -> bool:
    """Whether the claim quoted in a fact-check message ('... "<claim>" — reason') is still in ``text``."""
    m = re.search(r'"(.+?)"\s+—', message)
    if not m:
        return True
    def norm(x: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[*_`#]", "", x)).strip().lower()
    claim = norm(m.group(1)).rstrip(".…")
    return not claim or claim in norm(text)


def _fact_checked(cv: CVData, changes: list[dict], priorities: dict[str, int], *, master_cv: CVData, job: JobInfo,
                  profile: ProfileData, llm: Any, dossier: dict, instructions: str | None, log_fn: LogFn | None,
                  application_id: int) -> tuple[CVData, list[dict], dict[str, int], list[str] | None]:
    """Claude checks the draft claim by claim against the knowledge base; flagged claims get one rewrite. The
    rewrite is kept only when its own check flags fewer claims. Returns the CV to use and its fact-check result
    (None when the check could not run; anything still flagged fails QA, so it is never sent unreviewed)."""
    from app.agents.qa import fact_check_claims

    kind = DocumentKind.TAILORED_CV.value
    claims = fact_check_claims(llm, cv_to_markdown(cv), kind=kind)
    if not claims:
        return cv, changes, priorities, claims
    if log_fn:
        log_fn(f"Fact-check flagged {len(claims)} claim(s) in the CV for {job.title} @ {job.company_name}; "
               "rewriting it", level="warn", entity_type="application", entity_id=application_id)
    try:
        cv2, changes2, prio2 = tailor_with_llm(master_cv, job, profile, llm=llm, dossier=dossier,
                                               instructions=instructions, fact_check_notes=claims)
    except (DeferTask, RetryableError):
        raise
    except Exception as exc:  # noqa: BLE001 - keep the first draft; QA reports its flagged claims
        log.warning("CV rewrite after fact-check failed: %s", exc)
        return cv, changes, priorities, claims
    claims2 = fact_check_claims(llm, cv_to_markdown(cv2), kind=kind)
    if claims2 is None or len(claims2) >= len(claims):
        return cv, changes, priorities, claims
    changes2.append({"section": "cv", "item_id": None,
                     "change": f"rewrote the CV after a fact-check flagged {len(claims)} claim(s)",
                     "reason": "; ".join(_clean_reason(c) for c in claims)[:900]})
    return cv2, changes2, prio2, claims2


def build_tailored_cv(application_id: int, *, llm: Any = None, instructions: str | None = None,
                      log_fn: LogFn | None = None) -> dict:
    """Generate, render, store and QA a tailored CV for an application. Manages its own short DB sessions
    (no write transaction is held during the LLM call or rendering). Returns a result dict."""
    with session_scope() as s:
        app = s.get(Application, application_id)
        if app is None:
            raise PermanentError(f"application {application_id} not found")
        job_row = s.get(Job, app.job_id)
        company = s.get(Company, job_row.company_id) if job_row.company_id else None
        job = JobInfo.from_job(job_row, company.name if company else None, company)
        profile = get_profile(s)
        master = current_master_cv(s)
        master_id = master.id if master else None
        dossier = latest_dossier(s, job.company_id)
        prev = _previous(s, DocumentKind.TAILORED_CV.value, application_id, job.id)
        prev_id, version = (prev.id, prev.version + 1) if prev else (None, 1)
        model_name = _model_name(s)
    if log_fn:
        log_fn(f"Preparing a tailored CV for {job.title} @ {job.company_name}", entity_type="application",
               entity_id=application_id)

    master_cv = profile.cv
    method, model, changes = "deterministic", None, []
    cv: CVData | None = None
    priorities: dict[str, int] = {}
    if _llm_available(llm):
        try:
            cv, changes, priorities = tailor_with_llm(master_cv, job, profile, llm=llm, dossier=dossier,
                                                      instructions=instructions)
            method, model = "llm", model_name
        except (DeferTask, RetryableError):
            raise
        except Exception as exc:  # noqa: BLE001 - refusal / not configured / validation: degrade
            log.warning("LLM tailoring failed, using deterministic tailoring: %s", exc)
            changes = [{"section": "cv", "item_id": None, "change": "deterministic tailoring used",
                        "reason": f"Claude tailoring unavailable: {type(exc).__name__}: {str(exc)[:200]}"}]
            cv = None
    fact_claims: list[str] | None = None
    if cv is not None and method == "llm":
        cv, changes, priorities, fact_claims = _fact_checked(
            cv, changes, priorities, master_cv=master_cv, job=job, profile=profile, llm=llm, dossier=dossier,
            instructions=instructions, log_fn=log_fn, application_id=application_id)
    if cv is None:
        cv, det, priorities = tailor_deterministic(master_cv, job, profile)
        changes += det
        kb = build_kb_context(profile)
        changes.append(keyword_change(cv, *keyword_support(job, kb.corpus)))

    directory = document_dir(application_id=application_id, company=job.company_name, kind="cv", version=version)
    files, info = write_cv_files(cv, directory, priorities=priorities)
    cv = info.get("cv", cv)
    cut = info.get("cut_ids") or []
    if cut:
        changes.append({"section": "layout", "item_id": None, "change": f"left out {len(cut)} optional line(s) to fit",
                        "reason": "Lowest-priority detail dropped so the CV ends on a full page: " + ", ".join(cut)})
    if info.get("pages"):
        changes.append({"section": "layout", "item_id": None,
                        "change": f"{info['pages']} page(s), {info.get('density')} spacing",
                        "reason": f"Last page {round(100 * info.get('last_page_fill', 0))}% full"})

    if fact_claims:  # a flagged line the layout left out is no longer on the CV
        final_text = cv_to_markdown(cv)
        fact_claims = [c for c in fact_claims if _claim_present(c, final_text)]
    with session_scope() as s:
        doc = Document(
            kind=DocumentKind.TAILORED_CV.value, title=f"Tailored CV — {job.title} @ {job.company_name}"[:300],
            status=DocumentStatus.DRAFT.value, version=version, application_id=application_id, job_id=job.id,
            company_id=job.company_id, master_cv_version_id=master_id, content=cv.model_dump(mode="json"),
            text=cv_to_markdown(cv), changes=changes, files=files, generated_by=AGENT, model=model,
        )
        _supersede_and_add(s, doc, prev_id)
        app = s.get(Application, application_id)
        app.cv_document_id = doc.id
        doc_id = doc.id
    qa_status = run_document_qa(doc_id, fact_claims=fact_claims)
    if log_fn:
        log_fn(f"Tailored CV ready for {job.title} @ {job.company_name} ({method}, {info.get('pages', '?')} page(s), "
               f"{len(changes)} change(s))", level="success", entity_type="document", entity_id=doc_id)
    return {"document_id": doc_id, "method": method, "pages": info.get("pages"), "changes": len(changes),
            "files": files, "render_errors": info.get("errors", []), "qa_status": qa_status}


@task(kinds.CV_TAILOR, agent=AGENT, concurrency=2, timeout_s=600)
def tailor_cv_task(ctx: TaskContext, payload: dict) -> dict:
    """Tailor the master CV to an application's job (Claude when available, deterministic otherwise)."""
    application_id = int(payload.get("application_id") or 0)
    if not application_id:
        raise PermanentError("cv.tailor needs application_id")
    result = build_tailored_cv(application_id, llm=ctx.llm, instructions=payload.get("instructions"), log_fn=ctx.log)
    try:  # keep the application's resume answer pointing at the newest CV
        from app.agents.application import refresh_document_answers

        with ctx.session() as s:
            app = s.get(Application, application_id)
            if app is not None:
                refresh_document_answers(s, app)
    except ImportError:  # pragma: no cover
        pass
    return result


# ============================================================================ letters & supporting documents

LETTER_KINDS = {"cover_letter", "motivation_letter", "technical_intro", "bio", "salary_response"}
SUPPORTED_KINDS = LETTER_KINDS | {"questionnaire"}


class LetterDraft(BaseModel):
    paragraphs: list[str]
    kb_ids_used: list[str] = Field(default_factory=list)
    dossier_points_used: list[str] = Field(default_factory=list)


class QuestionAnswer(BaseModel):
    question: str
    answer: str
    kb_ids_used: list[str] = Field(default_factory=list)
    needs_user_input: bool = False


class QuestionnaireDraft(BaseModel):
    items: list[QuestionAnswer]


_CLAIM_RE = re.compile(r"\b(I|I've|I'm|my|we)\b", re.I)


def logistics_block(profile: ProfileData, job: JobInfo) -> str:
    d = profile.application_defaults
    tz = " (Pakistan Standard Time, UTC+5)" if d.current_country == "Pakistan" else ""
    lines = [f"Candidate is based in {d.current_city}, {d.current_country}{tz}."]
    countries = [c for c in job.countries if c and c != "PK"]
    names = ", ".join(country_name(c) for c in countries) or "the job's location"
    relocation_role = job.category in ("relocation_visa", "remote_to_relocation") or (
        job.remote_type in ("onsite", "hybrid") and bool(countries))
    if relocation_role:
        listed = not d.relocation_countries or not countries or any(c in d.relocation_countries for c in countries)
        if d.willing_to_relocate and listed:
            lines.append(f"Candidate is willing to relocate to {names} for this role.")
        elif d.willing_to_relocate is False:
            lines.append("Candidate is not planning to relocate; do not offer relocation.")
        else:
            lines.append("Do not make statements about relocating.")
        if d.requires_sponsorship_outside_pakistan is True:
            lines.append("Candidate will need visa sponsorship.")
        elif d.requires_sponsorship_outside_pakistan is False:
            lines.append("Candidate does not need visa sponsorship.")
        else:
            lines.append("Do not state whether visa sponsorship is needed.")
    elif job.remote_type == "remote" and d.open_to_remote:
        lines.append(f"The role is remote; the candidate would work remotely from {d.current_city}.")
    return "\n".join(lines)


def _letter_issues(text: str, kb: KBContext, sources: list[str]) -> list[str]:
    issues = []
    for sentence in split_sentences(text):
        for i in check_text(sentence, kb, number_sources=sources, entity_corpus=sentence + "\n" + "\n".join(sources),
                            check_buzzwords=False):
            issues.append(f"{i} in: “{sentence[:90]}”")
        if _CLAIM_RE.search(sentence):  # first-person technology claims must be in the KB
            for term in unknown_entities(sentence, kb.corpus):
                if term.lower() in TECH_VOCAB:
                    issues.append(f"unverified technology claim '{term}' in: “{sentence[:90]}”")
    issues += [f"cliché: {b}" for b in find_buzzwords(text)]
    return issues


def _repair(text: str, kb: KBContext, sources: list[str]) -> tuple[str, list[str]]:
    kept, removed = [], []
    for sentence in split_sentences(text):
        bad = [i for i in _letter_issues(sentence, kb, sources) if not i.startswith("cliché")]
        (removed if bad else kept).append(sentence)
    return " ".join(kept), removed


def _salary_answer(profile: ProfileData, job: JobInfo) -> tuple[str | None, str | None, str]:
    """(answer, provenance, answer_key) for the job's salary question — bank first, then defaults notes."""
    from app.agents.application import bank_lookup, salary_key

    key = salary_key(job)
    hit = bank_lookup(profile, key)
    if hit:
        return hit[0], hit[1], key
    if profile.application_defaults.salary_expectation_notes:
        return (profile.application_defaults.salary_expectation_notes,
                "profile:application_defaults.salary_expectation_notes", key)
    return None, None, key


_NOT_A_PLACE_RE = re.compile(r"\b(?:remote|worldwide|anywhere|global|multiple|various|hybrid|emea|apac|latam)\b",
                             re.IGNORECASE)


def letter_address_location(location_raw: str | None) -> str | None:
    """The office location for a letter's address block — only when it is one place ("Berlin, Germany"), not
    an eligibility list ("Afghanistan, Albania, …"), "Worldwide" or "Remote"."""
    loc = (location_raw or "").split(";")[0].strip()
    if not loc or len(loc) > 50 or loc.count(",") > 2 or _NOT_A_PLACE_RE.search(loc):
        return None
    return loc


def build_document(kind: str, *, application_id: int | None = None, job_id: int | None = None, llm: Any = None,
                   instructions: str | None = None, log_fn: LogFn | None = None) -> dict:
    """Generate a supporting document. Returns {"document_id": ...} or {"status": "needs_input", ...}."""
    if kind not in SUPPORTED_KINDS:
        raise PermanentError(f"unsupported document kind {kind!r}; expected one of {sorted(SUPPORTED_KINDS)}")
    with session_scope() as s:
        app = s.get(Application, application_id) if application_id else None
        if application_id and app is None:
            raise PermanentError(f"application {application_id} not found")
        job_row = s.get(Job, app.job_id if app else job_id) if (app or job_id) else None
        if job_row is None and kind != "bio":
            raise PermanentError("documents.generate needs an application_id or job_id")
        company = s.get(Company, job_row.company_id) if job_row is not None and job_row.company_id else None
        job = JobInfo.from_job(job_row, company.name if company else None, company) if job_row is not None else None
        profile = get_profile(s)
        dossier = latest_dossier(s, job.company_id) if job else {}
        prev = _previous(s, kind, application_id, job.id if job else None)
        prev_id, version = (prev.id, prev.version + 1) if prev else (None, 1)
        model_name = _model_name(s)
        app_questions = list(app.questions or []) if app else []

    available = _llm_available(llm)
    label = DOC_TITLES.get(kind, kind).lower()
    target = f"{job.title} @ {job.company_name}" if job else profile.cv.basics.name
    if kind != "salary_response" and not available:
        raise PermanentError(
            f"Claude is required to write a {label}. Add an Anthropic API key in Settings → Integrations "
            "(tailored CVs and form answers from your profile work without it)."
        )
    if log_fn:
        log_fn(f"Writing a {label} for {target}", entity_type="application" if application_id else "job",
               entity_id=application_id or (job.id if job else None))

    kb = build_kb_context(profile)
    sources = [kb.corpus, _dossier_text(dossier), job.description_text if job else "", job.title if job else ""]
    changes: list[dict] = []
    model = model_name if available else None
    letter = LetterContent(kind=kind, is_letter=kind in ("cover_letter", "motivation_letter"),
                           title=DOC_TITLES.get(kind))
    if letter.is_letter and job:
        letter.date = long_date()
        place = letter_address_location(job.location_raw)
        letter.recipient = [f"{job.company_name} — Hiring Team"] + ([place] if place else [])
        letter.subject = f"Application: {job.title}"
        letter.salutation = "Dear Hiring Team,"
        letter.closing = "Kind regards,"
        letter.signature = profile.cv.basics.name

    if kind == "salary_response":
        assert job is not None
        answer, provenance, key = _salary_answer(profile, job)
        if not answer:
            from app.agents.application import ensure_answer_request

            with session_scope() as s:
                hr_id = ensure_answer_request(
                    s, key, label=f"Salary expectation for {job.title} at {job.company_name}", options=[],
                    job=job, application_id=application_id, sensitive=True)
            if log_fn:
                log_fn(f"Salary expectation for {job.company_name} is unknown — asked you in the Approval Center",
                       level="warn", entity_type="human_request", entity_id=hr_id)
            return {"status": "needs_input", "human_request_id": hr_id, "answer_key": key}
        paragraphs = [f"Thank you for asking. My salary expectation for the {job.title} role is {answer}."]
        model = None
        if available:
            draft: LetterDraft = llm.structured(
                purpose="documents.salary_response", instructions=KIND_INSTRUCTIONS["salary_response"] + "\n" + COMMON_RULES,
                user=f"JOB\n{_job_block(job)}\n\nAPPROVED SALARY ANSWER (verbatim source; key {key}):\n{answer}",
                schema=LetterDraft)
            text = " ".join(p.strip() for p in draft.paragraphs if p.strip())
            bad = [str(i) for i in check_text(text, kb, number_sources=[answer], entity_corpus=text, check_buzzwords=True)
                   if i.code in ("unverified_number", "blocked_term", "years_claim", "buzzword")]
            if text and not bad:
                paragraphs, model = [p.strip() for p in draft.paragraphs if p.strip()], model_name
            else:
                changes.append({"section": "letter", "item_id": None, "change": "used the approved answer verbatim",
                                "reason": "; ".join(bad)[:300] or "empty draft"})
        letter.paragraphs = paragraphs
        changes.append({"section": "letter", "item_id": key, "change": "salary figure from your approved answer",
                        "reason": provenance or ""})
    elif kind == "questionnaire":
        questions = [q.strip(" -•\t") for q in (instructions or "").splitlines() if q.strip(" -•\t")]
        if not questions:
            questions = [q.get("label") for q in app_questions
                         if q.get("type") in ("textarea", "text") and q.get("kind") == "custom" and q.get("label")]
        if not questions:
            raise PermanentError("questionnaire needs questions (one per line in instructions) or an application "
                                 "with free-text questions")
        draft_q: QuestionnaireDraft = llm.structured(
            purpose="documents.questionnaire", instructions=KIND_INSTRUCTIONS["questionnaire"] + "\n" + COMMON_RULES,
            user="\n\n".join([
                "JOB\n" + (_job_block(job) if job else "(none)"),
                "COMPANY DOSSIER\n" + _dossier_block(dossier, job.company_id if job else None),
                "LOGISTICS\n" + (logistics_block(profile, job) if job else ""),
                "QUESTIONS\n" + "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions[:25])),
            ]),
            schema=QuestionnaireDraft)
        for item in draft_q.items:
            if item.needs_user_input or not item.answer.strip():
                changes.append({"section": "questionnaire", "item_id": item.question[:80],
                                "change": "left for you to answer", "reason": "not in the knowledge base"})
                continue
            clean, removed = _repair(item.answer, kb, sources)
            if removed:
                changes.append({"section": "questionnaire", "item_id": item.question[:80],
                                "change": "removed unverifiable sentence(s)", "reason": " | ".join(removed)[:400]})
            if clean:
                letter.qa.append(QAItem(question=item.question, answer=clean))
        if not letter.qa:
            raise PermanentError("none of the questions could be answered from your profile")
    else:
        assert kind in KIND_INSTRUCTIONS
        lo, hi = LENGTH_LIMITS[kind]
        user_parts = [
            "JOB\n" + (_job_block(job) if job else "(general — no specific job)"),
            "COMPANY DOSSIER\n" + _dossier_block(dossier, job.company_id if job else None),
            "LOGISTICS\n" + (logistics_block(profile, job) if job else f"Candidate is based in {profile.application_defaults.current_city}, {profile.application_defaults.current_country}."),
            *([f"USER INSTRUCTIONS (from the candidate):\n{instructions.strip()}"] if instructions else []),
        ]
        feedback = ""
        draft_l: LetterDraft | None = None
        issues: list[str] = []
        for _attempt in range(2):
            draft_l = llm.structured(
                purpose=f"documents.{kind}", instructions=KIND_INSTRUCTIONS[kind] + "\n\n" + COMMON_RULES,
                user="\n\n".join(user_parts) + feedback, schema=LetterDraft)
            body = "\n\n".join(p.strip() for p in draft_l.paragraphs if p.strip())
            issues = _letter_issues(body, kb, sources)
            wc = word_count(body)
            if not lo * 0.9 <= wc <= hi * 1.1:
                issues.append(f"length {wc} words (target {lo}–{hi})")
            if not issues:
                break
            feedback = ("\n\nYOUR PREVIOUS DRAFT HAD PROBLEMS — fix all of them:\n- " + "\n- ".join(issues[:12]))
        assert draft_l is not None
        paragraphs = []
        for p in draft_l.paragraphs:
            clean, removed = _repair(p.strip(), kb, sources)
            if removed:
                changes.append({"section": "letter", "item_id": None, "change": "removed unverifiable sentence(s)",
                                "reason": " | ".join(removed)[:400]})
            if clean:
                paragraphs.append(clean)
        if not paragraphs:
            raise PermanentError(f"the {label} draft failed validation: {'; '.join(issues[:5])}")
        letter.paragraphs = paragraphs
        remaining = [i for i in issues if i.startswith(("cliché", "length"))]
        changes.append({"section": "letter", "item_id": None, "change": f"generated {label}",
                        "reason": ("Facts used: " + ", ".join(draft_l.kb_ids_used[:12])) if draft_l.kb_ids_used
                        else "From the knowledge base", "dossier_points": draft_l.dossier_points_used[:8]})
        if remaining:
            changes.append({"section": "letter", "item_id": None, "change": "warnings", "reason": "; ".join(remaining)})

    basics = profile.cv.basics
    directory = document_dir(application_id=application_id, job_id=job.id if job else None,
                             company=job.company_name if job else "general", kind=kind, version=version)
    files, info = write_letter_files(letter, basics, directory)
    from app.documents.render import letter_to_markdown

    with session_scope() as s:
        doc = Document(
            kind=kind, title=f"{DOC_TITLES.get(kind, kind)} — {target}"[:300], status=DocumentStatus.DRAFT.value,
            version=version, application_id=application_id, job_id=job.id if job else None,
            company_id=job.company_id if job else None, master_cv_version_id=None,
            content=letter.model_dump(mode="json"), text=letter_to_markdown(letter, basics), changes=changes,
            files=files, generated_by=AGENT, model=model,
        )
        master = current_master_cv(s)
        doc.master_cv_version_id = master.id if master else None
        _supersede_and_add(s, doc, prev_id)
        doc_id = doc.id
        if kind == "cover_letter" and application_id:
            app = s.get(Application, application_id)
            app.cover_letter_document_id = doc_id
            from app.agents.application import refresh_document_answers

            refresh_document_answers(s, app)
    qa_status = run_document_qa(doc_id)
    if log_fn:
        log_fn(f"{DOC_TITLES.get(kind, kind)} ready for {target}", level="success", entity_type="document",
               entity_id=doc_id)
    return {"document_id": doc_id, "kind": kind, "files": files, "render_errors": info.get("errors", []),
            "qa_status": qa_status, "words": word_count(letter.body_text())}


@task(kinds.DOCUMENT_GENERATE, agent=AGENT, concurrency=2, timeout_s=600)
def generate_document_task(ctx: TaskContext, payload: dict) -> dict:
    """Write a cover/motivation letter, technical intro, bio, questionnaire answers or salary response."""
    kind = str(payload.get("kind") or "")
    result = build_document(
        kind, application_id=payload.get("application_id"), job_id=payload.get("job_id"), llm=ctx.llm,
        instructions=payload.get("instructions"), log_fn=ctx.log,
    )
    application_id = payload.get("application_id")
    if kind == "cover_letter" and application_id and result.get("document_id"):
        from app.agents.application import refresh_document_answers

        with ctx.session() as s:  # keep the application's cover-letter answer pointing at the new letter
            app = s.get(Application, int(application_id))
            if app is not None:
                refresh_document_answers(s, app)
    return result


def upload_path(files: dict[str, str]) -> str | None:  # re-export for callers
    return preferred_upload(files)
