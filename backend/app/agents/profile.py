"""Profile agent — ``profile.ingest_master_cv``.

A new master CV version was uploaded (stored immutably by ``add_master_cv_version``). With Claude, the PDF is
extracted into a strict ``CVData`` (bullets verbatim), ids are kept stable against the current profile (so
facts and tailored-CV references keep working), the diff is summarised, and ``ProfileData.cv`` is updated
(facts, answer bank and application defaults are kept). Without Claude the previous structured CV stays in
place and the user is told.
"""

from __future__ import annotations

import base64
import re
from typing import Any

from rapidfuzz import fuzz

from app.agents.prompts.cv import CV_EXTRACT_INSTRUCTIONS
from app.core.activity import notify
from app.documents.formatting import slugify
from app.documents.storage import absolute_from_data
from app.models import MasterCVVersion, Severity
from app.orchestrator import kinds
from app.orchestrator.context import TaskContext
from app.orchestrator.errors import PermanentError
from app.orchestrator.registry import task
from app.profile.schema import CVData, Experience, Highlight, Project
from app.profile.service import get_profile, save_profile

AGENT = "profile"
MAX_PDF_BYTES = 20 * 1024 * 1024


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9%$€£+.]+", " ", (s or "").lower()).strip()


def _llm_available(llm: Any) -> bool:
    try:
        return bool(llm is not None and llm.available())
    except Exception:  # noqa: BLE001
        return False


def _match_items(new: list, old: list, key) -> dict[int, Any]:
    """index in ``new`` -> matching item in ``old`` (best fuzzy match on ``key``, each old item used once)."""
    out: dict[int, Any] = {}
    used: set[int] = set()
    for i, item in enumerate(new):
        best, best_score = None, 0.0
        for j, o in enumerate(old):
            if j in used:
                continue
            score = fuzz.token_set_ratio(key(item), key(o))
            if score > best_score:
                best, best_score = j, score
        if best is not None and best_score >= 85:
            out[i] = old[best]
            used.add(best)
    return out


def _stable_highlights(new: list[Highlight], old: list[Highlight], prefix: str, source: str) -> list[Highlight]:
    matched = _match_items(new, old, lambda h: _norm(h.text))
    taken = {h.id for h in matched.values()}
    out, n = [], len(old) + 1
    for i, h in enumerate(new):
        prev = matched.get(i)
        if prev is not None:
            hid = prev.id
        else:
            while f"{prefix}-{n}" in taken:
                n += 1
            hid = f"{prefix}-{n}"
            n += 1
        taken.add(hid)
        out.append(h.model_copy(update={"id": hid, "source": source,
                                        "skills": h.skills or (prev.skills if prev else []),
                                        "metrics": h.metrics or (prev.metrics if prev else [])}))
    return out


def stabilise_ids(new: CVData, old: CVData, version_no: int) -> CVData:
    """Reuse the current profile's ids for matching experiences/projects/education/bullets."""
    source = f"cv:v{version_no}"
    cv = new.model_copy(deep=True)
    exp_match = _match_items(cv.experience, old.experience, lambda e: _norm(f"{e.company} {e.start}"))
    for i, e in enumerate(cv.experience):
        prev: Experience | None = exp_match.get(i)
        eid = prev.id if prev else f"exp-{slugify(e.company, 24)}"
        cv.experience[i] = e.model_copy(update={
            "id": eid, "source": source,
            "company_aliases": e.company_aliases or (prev.company_aliases if prev else []),
            "context": e.context or (prev.context if prev else ""),
            "highlights": _stable_highlights(e.highlights, prev.highlights if prev else [], eid, source)})
    proj_match = _match_items(cv.projects, old.projects, lambda p: _norm(p.name))
    for i, p in enumerate(cv.projects):
        prevp: Project | None = proj_match.get(i)
        pid = prevp.id if prevp else f"proj-{slugify(p.name, 24)}"
        cv.projects[i] = p.model_copy(update={
            "id": pid, "source": source,
            "highlights": _stable_highlights(p.highlights, prevp.highlights if prevp else [], pid, source)})
    edu_match = _match_items(cv.education, old.education, lambda d: _norm(d.institution))
    for i, d in enumerate(cv.education):
        preve = edu_match.get(i)
        did = preve.id if preve else f"edu-{slugify(d.institution, 24)}"
        cv.education[i] = d.model_copy(update={
            "id": did, "source": source,
            "highlights": _stable_highlights(d.highlights, preve.highlights if preve else [], did, source)})
    return cv


def unverbatim_bullets(cv: CVData, raw_text: str) -> list[str]:
    """Bullets whose words do not appear (in order, near-verbatim) in the PDF text."""
    raw = _norm(raw_text)
    if not raw:
        return []
    bad = []
    for item in [*cv.experience, *cv.projects, *cv.education]:
        for h in item.highlights:
            t = _norm(h.text)
            if t and t not in raw and fuzz.partial_ratio(t, raw) < 90:
                bad.append(h.id)
    return bad


def diff_cv(old: CVData, new: CVData) -> list[str]:
    """Human-readable change list between two structured CVs."""
    lines: list[str] = []
    if old.basics.model_dump() != new.basics.model_dump():
        changed = [k for k, v in new.basics.model_dump().items() if old.basics.model_dump().get(k) != v]
        lines.append(f"Contact/header changed: {', '.join(changed)}")
    if _norm(old.summary) != _norm(new.summary):
        lines.append("Summary rewritten")
    old_exp = {e.id: e for e in old.experience}
    for e in new.experience:
        o = old_exp.pop(e.id, None)
        if o is None:
            lines.append(f"New role: {e.title} at {e.company} ({e.start}–{e.end or 'present'})")
            continue
        if (o.title, o.start, o.end) != (e.title, e.start, e.end):
            lines.append(f"{e.company}: {o.title} {o.start}–{o.end or 'present'} → {e.title} {e.start}–"
                         f"{e.end or 'present'}")
        lines.extend(_bullet_diff(e.company, o.highlights, e.highlights))
    lines.extend(f"Role removed: {o.title} at {o.company}" for o in old_exp.values())
    old_proj = {p.id: p for p in old.projects}
    for p in new.projects:
        o = old_proj.pop(p.id, None)
        if o is None:
            lines.append(f"New project: {p.name}")
        else:
            lines.extend(_bullet_diff(p.name, o.highlights, p.highlights))
    lines.extend(f"Project removed: {o.name}" for o in old_proj.values())
    old_skills = {s.lower() for g in old.skills for s in g.skills}
    new_skills = {s.lower() for g in new.skills for s in g.skills}
    added = sorted(s for g in new.skills for s in g.skills if s.lower() not in old_skills)
    removed = sorted(s for g in old.skills for s in g.skills if s.lower() not in new_skills)
    if added:
        lines.append(f"Skills added: {', '.join(added[:12])}")
    if removed:
        lines.append(f"Skills removed: {', '.join(removed[:12])}")
    if [c.name for c in old.certifications] != [c.name for c in new.certifications]:
        lines.append("Certifications changed")
    if [(d.institution, d.degree) for d in old.education] != [(d.institution, d.degree) for d in new.education]:
        lines.append("Education changed")
    return lines


def _bullet_diff(where: str, old: list[Highlight], new: list[Highlight]) -> list[str]:
    o = {h.id: _norm(h.text) for h in old}
    n = {h.id: _norm(h.text) for h in new}
    added = [i for i in n if i not in o]
    removed = [i for i in o if i not in n]
    edited = [i for i in n if i in o and n[i] != o[i]]
    parts = [f"{len(added)} bullet(s) added" if added else "", f"{len(removed)} removed" if removed else "",
             f"{len(edited)} edited" if edited else ""]
    parts = [p for p in parts if p]
    return [f"{where}: {', '.join(parts)}"] if parts else []


def _user_blocks(version: MasterCVVersion) -> list[dict] | str:
    text = "MASTER CV TEXT (extracted from the PDF; layout may be lost)\n" + (version.raw_text or "")[:60_000]
    if not version.file_path or not version.file_path.lower().endswith(".pdf"):
        return text
    try:
        data = absolute_from_data(version.file_path).read_bytes()
    except (OSError, ValueError):
        return text
    if len(data) > MAX_PDF_BYTES:
        return text
    return [
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                        "data": base64.b64encode(data).decode()}},
        {"type": "text", "text": text},
    ]


@task(kinds.PROFILE_INGEST_CV, agent=AGENT, concurrency=1, timeout_s=600)
def ingest_master_cv(ctx: TaskContext, payload: dict) -> dict:
    """Turn a newly uploaded master CV into the structured profile CV (needs Claude)."""
    vid = int(payload.get("master_cv_version_id") or 0)
    with ctx.session() as s:
        version = s.get(MasterCVVersion, vid) if vid else None
        if version is None:
            raise PermanentError(f"master CV version {vid} not found")
        s.expunge(version)
        profile = get_profile(s)
    label = f"master CV v{version.version_no}"
    if not _llm_available(ctx.llm):
        with ctx.session() as s:
            row = s.get(MasterCVVersion, vid)
            row.notes = ((row.notes + "\n") if row.notes else "") + \
                "Structured extraction pending: Claude is not configured; the previous structured CV is still in use."
            notify("profile", "New master CV stored; structured update needs Claude or manual edit in "
                   "Settings → Profile",
                   f"{label} ({version.original_filename or 'upload'}) is saved. Agents keep using the previous "
                   "structured CV until Claude is configured or you edit the profile manually.",
                   severity=Severity.IMPORTANT, entity_type="master_cv", entity_id=vid,
                   action_url="/settings/profile", dedupe_key=f"master-cv:{vid}", db=s)
        ctx.log(f"Stored {label}; structured update needs Claude (kept the previous structured CV)", level="warn",
                entity_type="master_cv", entity_id=vid)
        return {"status": "stored_only", "master_cv_version_id": vid}

    ctx.log(f"Reading {label} into the structured profile", entity_type="master_cv", entity_id=vid)
    extracted: CVData = ctx.llm.structured(purpose="profile.extract_cv", instructions=CV_EXTRACT_INSTRUCTIONS,
                                           user=_user_blocks(version), schema=CVData, include_profile=False,
                                           max_tokens=8000)
    if not extracted.basics.name.strip() or not extracted.experience:
        raise PermanentError("extraction returned no name or no experience — not updating the profile")
    cv = stabilise_ids(extracted, profile.cv, version.version_no)
    suspicious = unverbatim_bullets(cv, version.raw_text or "")
    changes = diff_cv(profile.cv, cv)
    dangling = sorted({f.relates_to for f in profile.facts if f.relates_to}
                      - {i.id for i in [*cv.experience, *cv.projects, *cv.education]})
    with ctx.session() as s:
        current = get_profile(s)
        updated = current.model_copy(update={"cv": cv})
        new_version = save_profile(s, updated, changed_by="agent:profile",
                                   reason=f"Structured CV updated from {label}")
        row = s.get(MasterCVVersion, vid)
        row.structured = cv.model_dump(mode="json")
        notes = []
        if suspicious:
            notes.append(f"Check wording of {len(suspicious)} bullet(s) not found verbatim in the PDF: "
                         + ", ".join(suspicious[:8]))
        if dangling:
            notes.append("Facts reference items no longer on the CV: " + ", ".join(dangling))
        row.notes = "\n".join(filter(None, [row.notes, *notes])) or None
        body = ("Changes: " + "; ".join(changes[:10]) if changes else "No content changes detected.") + (
            f"\n{notes[0]}" if notes else "")
        notify("profile", f"Profile updated from {label}", body,
               severity=Severity.IMPORTANT if (suspicious or dangling) else Severity.INFO, entity_type="master_cv",
               entity_id=vid, action_url="/settings/profile", dedupe_key=f"master-cv:{vid}", db=s)
    ctx.log(f"Profile CV updated from {label}: {len(changes)} change(s)", level="success", entity_type="master_cv",
            entity_id=vid, changes=changes[:20])
    return {"status": "updated", "master_cv_version_id": vid, "profile_version": new_version, "changes": changes,
            "unverified_bullets": suspicious, "dangling_fact_links": dangling}
