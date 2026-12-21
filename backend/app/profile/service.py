"""Candidate knowledge base service: loading, versioned updates, master CV versions, prompt context and
the verified-fact index used by the QA agent to catch fabrication."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from pypdf import PdfReader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.activity import audit
from app.db import session_scope
from app.models import (
    CandidateProfile,
    HumanRequest,
    HumanRequestKind,
    HumanRequestStatus,
    MasterCVVersion,
    ProfileRevision,
)
from app.profile.schema import CVData, ProfileData
from app.profile.seed import seed_profile

PROFILE_ID = 1


# --- loading & saving -----------------------------------------------------------------------


def get_profile(db: Session | None = None) -> ProfileData:
    if db is None:
        with session_scope() as s:
            return get_profile(s)
    row = db.get(CandidateProfile, PROFILE_ID)
    if row is None or not row.data:
        return seed_profile()
    return ProfileData.model_validate(row.data)


def get_profile_version(db: Session) -> int:
    row = db.get(CandidateProfile, PROFILE_ID)
    return row.version if row else 0


def save_profile(db: Session, profile: ProfileData, *, changed_by: str, reason: str) -> int:
    row = db.get(CandidateProfile, PROFILE_ID)
    data = profile.model_dump(mode="json")
    if row is None:
        row = CandidateProfile(id=PROFILE_ID, version=1, data=data)
        db.add(row)
    else:
        row.version += 1
        row.data = data
    db.flush()
    db.add(ProfileRevision(version=row.version, data=data, changed_by=changed_by, reason=reason))
    audit(changed_by, "profile.updated", "profile", PROFILE_ID, {"version": row.version, "reason": reason}, db=db)
    _profile_block_cache.cache_clear()
    return row.version


def current_master_cv(db: Session) -> MasterCVVersion | None:
    return db.scalar(select(MasterCVVersion).where(MasterCVVersion.is_current.is_(True)))


# --- master CV ------------------------------------------------------------------------------------


def extract_pdf_text(path: Path) -> str:
    reader = PdfReader(str(path))
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def add_master_cv_version(
    db: Session,
    source_path: Path,
    *,
    structured: CVData | None,
    original_filename: str | None = None,
    created_by: str = "user",
    notes: str | None = None,
) -> MasterCVVersion:
    """Store a new immutable master CV version (the previous one stays, marked not current)."""
    settings = get_settings()
    next_no = (db.scalar(select(func.max(MasterCVVersion.version_no))) or 0) + 1
    sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
    dest = settings.candidate_dir / f"master_cv_v{next_no}{source_path.suffix.lower() or '.pdf'}"
    if source_path.resolve() != dest.resolve():
        shutil.copyfile(source_path, dest)
    raw_text = extract_pdf_text(dest) if dest.suffix == ".pdf" else dest.read_text(errors="ignore")
    for prev in db.scalars(select(MasterCVVersion).where(MasterCVVersion.is_current.is_(True))):
        prev.is_current = False
    version = MasterCVVersion(
        version_no=next_no,
        original_filename=original_filename or source_path.name,
        file_path=str(dest.relative_to(settings.data_dir)),
        file_sha256=sha,
        raw_text=raw_text,
        structured=structured.model_dump(mode="json") if structured else {},
        is_current=True,
        created_by=created_by,
        notes=notes,
    )
    db.add(version)
    db.flush()
    audit(created_by, "master_cv.version_added", "master_cv", version.id, {"version_no": next_no, "sha256": sha}, db=db)
    return version


# --- first boot ---------------------------------------------------------------------------------------


def ensure_seeded(db: Session) -> bool:
    """Create master CV v1 + knowledge base on first boot. Returns True if seeding happened."""
    if db.get(CandidateProfile, PROFILE_ID) is not None:
        return False
    settings = get_settings()
    profile = seed_profile()
    pdf = settings.candidate_dir / "master_cv_v1.pdf"
    version = None
    if pdf.exists() and current_master_cv(db) is None:
        version = add_master_cv_version(
            db, pdf, structured=profile.cv,
            original_filename=f"{profile.cv.basics.name.replace(' ', '-') or 'Master'}_CV.pdf", created_by="system",
            notes="Initial master CV; structured content transcribed from the PDF.",
        )
    save_profile(db, profile, changed_by="system", reason="initial knowledge base from master CV v1 + brief")
    row = db.get(CandidateProfile, PROFILE_ID)
    if row is not None and version is not None:
        row.master_cv_version_id = version.id
    for c in profile.confirmations:
        db.add(
            HumanRequest(
                kind=HumanRequestKind.CONFIRM_FACT.value,
                status=HumanRequestStatus.OPEN.value,
                title=c.question.split("?")[0][:280] + "?",
                prompt=f"{c.question}\n\nWhy this matters: {c.why}",
                entity_type="profile",
                entity_id=PROFILE_ID,
                answer_target=f"profile.confirmation:{c.id}",
                dedupe_key=f"profile-confirmation:{c.id}",
            )
        )
    db.flush()
    return True


# --- prompt context ------------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _profile_block_cached(serialized: str) -> str:
    profile = ProfileData.model_validate_json(serialized)
    usable_facts = [f for f in profile.facts if f.usable_in_documents]
    blocked = [c for c in profile.confirmations if c.blocking and not c.answer]
    lines = [
        "CANDIDATE KNOWLEDGE BASE (the ONLY permitted source of facts about the candidate)",
        "Rules: never add employers, titles, dates, degrees, certifications, metrics, skills or responsibilities "
        "that are not listed here. You may select, reorder and rephrase. Quote metrics exactly.",
        "",
        "## Structured CV (master)",
        json.dumps(profile.cv.model_dump(mode="json"), ensure_ascii=False, indent=1),
        "",
        "## Additional verified facts (source in brackets)",
        *[f"- [{f.id} | {f.source}] {f.text}" for f in usable_facts],
        "",
        "## Application defaults (null = unknown: do NOT guess, flag for the user)",
        json.dumps(profile.application_defaults.model_dump(mode="json"), ensure_ascii=False),
    ]
    if profile.answer_bank:
        lines += ["", "## User-approved answers", *[f"- {a.question}: {a.answer}" for a in profile.answer_bank]]
    if blocked:
        lines += ["", "## Unresolved (do not use)", *[f"- {c.question}" for c in blocked]]
    lines += ["", "## Career objectives", json.dumps(profile.positioning, ensure_ascii=False)]
    return "\n".join(lines)


_profile_block_cache = _profile_block_cached


def profile_prompt_block() -> str:
    """Stable, cacheable profile text for system prompts (changes only when the profile changes)."""
    profile = get_profile()
    return _profile_block_cached(profile.model_dump_json())


# --- verified fact index (anti-fabrication) -------------------------------------------------------------

_NUM_RE = re.compile(r"\d[\d,.]*\s*(?:%|\+|k|K|x|X|MB/s|dB|LOC|seconds|ms)?")


@dataclass
class FactIndex:
    text_corpus: str
    numbers: set[str] = field(default_factory=set)
    skills: set[str] = field(default_factory=set)
    employers: set[str] = field(default_factory=set)
    titles: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    institutions: set[str] = field(default_factory=set)
    certifications: set[str] = field(default_factory=set)


def _norm_num(token: str) -> str:
    return re.sub(r"[\s,]", "", token).rstrip(".").lower()


def build_fact_index(profile: ProfileData) -> FactIndex:
    cv = profile.cv
    parts: list[str] = [cv.summary]
    idx = FactIndex(text_corpus="")
    for g in cv.skills:
        idx.skills.update(s.lower() for s in g.skills)
        parts.extend(g.skills)
    for e in cv.experience:
        idx.employers.add(e.company.lower())
        idx.employers.update(a.lower() for a in e.company_aliases)
        idx.titles.add(e.title.lower())
        idx.dates.update(d for d in (e.start, e.end) if d)
        idx.skills.update(t.lower() for t in e.tech)
        parts += [e.company, e.title, e.context, *e.tech]
        for h in e.highlights:
            parts.append(h.text)
            idx.skills.update(s.lower() for s in h.skills)
    for p in cv.projects:
        parts += [p.name, p.context, *p.tech]
        idx.skills.update(t.lower() for t in p.tech)
        for h in p.highlights:
            parts.append(h.text)
    for ed in cv.education:
        idx.institutions.add(ed.institution.lower())
        parts += [ed.institution, ed.degree, ed.gpa or "", *ed.honors]
        idx.dates.update(d for d in (ed.start, ed.end) if d)
    for c in cv.certifications:
        idx.certifications.add(c.name.lower())
        parts += [c.name, c.issuer]
    for f in profile.facts:
        if f.usable_in_documents:
            parts.append(f.text)
            idx.skills.update(t.lower() for t in f.tags)
    for a in profile.answer_bank:
        parts.append(a.answer)
    corpus = "\n".join(parts)
    idx.text_corpus = corpus
    idx.numbers = {_norm_num(m.group()) for m in _NUM_RE.finditer(corpus)}
    return idx


def unverified_numbers(text: str, index: FactIndex) -> list[str]:
    """Numbers/metrics in generated text that don't appear anywhere in the knowledge base."""
    out = []
    for m in _NUM_RE.finditer(text):
        token = _norm_num(m.group())
        bare = re.sub(r"[^\d.]", "", token)
        if not bare or len(bare) <= 1 and bare in {"1", "2", "3", "4", "5", "6", "7", "8", "9"}:
            continue  # small counting words like "3 years" checked elsewhere; single digits are noisy
        if token in index.numbers or any(bare and bare in n for n in index.numbers):
            continue
        if re.fullmatch(r"(19|20)\d{2}", bare):  # years are checked against dates separately
            continue
        out.append(m.group().strip())
    return out


def resolve_confirmation(db: Session, confirmation_id: str, answer: str, actor: str) -> None:
    profile = get_profile(db)
    changed = False
    for c in profile.confirmations:
        if c.id == confirmation_id:
            c.answer = answer
            changed = True
    if changed:
        save_profile(db, profile, changed_by=actor, reason=f"answered confirmation {confirmation_id}")


def now_iso() -> str:
    return datetime.now(UTC).isoformat()
