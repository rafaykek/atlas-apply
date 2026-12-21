"""Companies: registry listing (with aggregated job/contact counts), detail, manual add, research triggers."""

from __future__ import annotations

import logging
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import exists, func, or_, select

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.models import Company, CompanyResearch, Contact, Job
from app.orchestrator import kinds
from app.orchestrator.queue import enqueue
from app.schemas.builders import HIDDEN_STAGES, company_detail, company_summary, nulls_last
from app.schemas.common import Paged, TaskRef, like_pattern
from app.schemas.entities import CompanyDetail, CompanySummary
from app.schemas.inputs import CompanyCreate, CompanyPatch

log = logging.getLogger("atlas.api.companies")
router = APIRouter(prefix="/api/companies", tags=["companies"])

_LEGAL_SUFFIXES = re.compile(
    r"\b(inc|incorporated|llc|ltd|limited|gmbh|ag|bv|b\.v|sa|sas|srl|plc|corp|corporation|co|company|oy|ab|as|aps|"
    r"pty|pvt|private)\b\.?",
    re.I,
)
# ATS boards: host pattern → (ats_type, where the slug lives)
_ATS_HOSTS = [
    (re.compile(r"^(boards|job-boards)(\.eu)?\.greenhouse\.io$"), "greenhouse", "path"),
    (re.compile(r"^jobs(\.eu)?\.lever\.co$"), "lever", "path"),
    (re.compile(r"^jobs\.ashbyhq\.com$"), "ashby", "path"),
    (re.compile(r"^apply\.workable\.com$"), "workable", "path"),
    (re.compile(r"^(jobs|careers)\.smartrecruiters\.com$"), "smartrecruiters", "path"),
    (re.compile(r"^([a-z0-9-]+)\.recruitee\.com$"), "recruitee", "host"),
    (re.compile(r"^([a-z0-9-]+)\.jobs\.personio\.(de|com)$"), "personio", "host"),
]


def normalize_company_name(name: str) -> str:
    text = _LEGAL_SUFFIXES.sub(" ", name.lower())
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _url(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    return value if "://" in value else f"https://{value}"


def _host(url: str | None) -> str | None:
    try:
        host = urlsplit(url).hostname if url else None
    except ValueError:
        return None
    return host[4:] if host and host.startswith("www.") else host


def parse_ats_url(url: str | None) -> tuple[str, str] | None:
    """Recognise public ATS board URLs (greenhouse, lever, ashby, workable, ...) → (ats_type, slug)."""
    host = _host(url)
    if not host or not url:
        return None
    for pattern, ats, where in _ATS_HOSTS:
        m = pattern.match(host)
        if not m:
            continue
        if where == "host":
            return ats, m.group(1)
        path = [p for p in urlsplit(url).path.split("/") if p]
        if path:
            return ats, path[0]
    return None


def _detect_ats(url: str) -> dict[str, Any] | None:
    """ATS detection via the intel module when available (may fetch the careers page); never raises."""
    try:
        from app.intel.ats_detect import detect_ats
    except ImportError:
        return None
    try:
        result = detect_ats(url)
    except Exception:  # noqa: BLE001 - detection is best-effort
        log.warning("ATS detection failed for %s", url, exc_info=True)
        return None
    if not result:
        return None
    if isinstance(result, tuple | list):
        return {"ats_type": result[0], "ats_slug": result[1] if len(result) > 1 else None}
    get = result.get if isinstance(result, dict) else (lambda k, d=None: getattr(result, k, d))
    return {
        "ats_type": get("ats_type") or get("type"),
        "ats_slug": get("ats_slug") or get("slug"),
        "ats_config": get("ats_config") or get("config") or {},
    }


def get_company(db: DB, company_id: int) -> Company:
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company not found")
    return company


def _enqueue_board(db: DB, company: Company) -> int:
    return enqueue(kinds.DISCOVERY_COMPANY_BOARD, {"company_id": company.id}, dedupe_key=f"board:{company.id}",
                   entity_type="company", entity_id=company.id, title=f"Checking {company.name} job board"[:300], db=db)


@router.get("", response_model=Paged[CompanySummary])
def list_companies(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    q: str | None = None,
    tracked: bool | None = None,
    has_research: bool | None = None,
    sort: Literal["priority", "name", "jobs", "recent"] = "priority",
) -> Paged[CompanySummary]:
    jobs_agg = (
        select(Job.company_id.label("cid"), func.count(Job.id).label("open_jobs"),
               func.max(Job.priority_score).label("top_priority"))
        .where(Job.company_id.is_not(None), Job.is_active.is_(True), Job.stage.notin_(HIDDEN_STAGES))
        .group_by(Job.company_id)
        .subquery()
    )
    contacts_agg = (
        select(Contact.company_id.label("cid"), func.count(Contact.id).label("contacts_count"))
        .where(Contact.company_id.is_not(None))
        .group_by(Contact.company_id)
        .subquery()
    )
    conds = []
    if q and q.strip():
        pattern = like_pattern(q)
        conds.append(or_(Company.name.ilike(pattern, escape="\\"), Company.domain.ilike(pattern, escape="\\")))
    if tracked is not None:
        conds.append(Company.track_jobs.is_(tracked))
    if has_research is not None:
        researched = exists().where(CompanyResearch.company_id == Company.id)
        conds.append(researched if has_research else ~researched)
    open_jobs = func.coalesce(jobs_agg.c.open_jobs, 0)
    order = {
        "priority": [*nulls_last(jobs_agg.c.top_priority), open_jobs.desc(), func.lower(Company.name)],
        "name": [func.lower(Company.name), Company.id],
        "jobs": [open_jobs.desc(), *nulls_last(jobs_agg.c.top_priority), func.lower(Company.name)],
        "recent": [Company.updated_at.desc(), Company.id.desc()],
    }[sort]
    total = db.scalar(select(func.count(Company.id)).where(*conds)) or 0
    rows = db.execute(
        select(Company, jobs_agg.c.open_jobs, jobs_agg.c.top_priority, contacts_agg.c.contacts_count)
        .outerjoin(jobs_agg, jobs_agg.c.cid == Company.id)
        .outerjoin(contacts_agg, contacts_agg.c.cid == Company.id)
        .where(*conds)
        .order_by(*order)
        .offset(paging.offset)
        .limit(paging.page_size)
    ).all()
    items = [company_summary(c, (int(n or 0), top, int(k or 0))) for c, n, top, k in rows]
    return Paged[CompanySummary](items=items, total=total, page=paging.page, page_size=paging.page_size)


@router.get("/{company_id}", response_model=CompanyDetail)
def get_company_detail(company_id: int, db: DB, user: CurrentUser) -> CompanyDetail:
    return company_detail(db, get_company(db, company_id))


@router.post("", response_model=CompanyDetail)
def add_company(body: CompanyCreate, request: Request, db: DB, user: OwnerUser) -> CompanyDetail:
    website = _url(body.website)
    careers = _url(body.careers_url)
    if not (body.name and body.name.strip()) and not website and not careers:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Provide a name, website or careers URL")
    ats_type = (body.ats_type or "").strip().lower() or None
    ats_slug = (body.ats_slug or "").strip() or None
    ats_config: dict[str, Any] = {}
    parsed = parse_ats_url(careers) or parse_ats_url(website)
    if not (ats_type and ats_slug):
        detected = _detect_ats(careers or website) if (careers or website) else None
        if detected and detected.get("ats_type"):
            ats_type = ats_type or detected["ats_type"]
            ats_slug = ats_slug or detected.get("ats_slug")
            ats_config = detected.get("ats_config") or {}
        elif parsed:
            ats_type, ats_slug = ats_type or parsed[0], ats_slug or parsed[1]
    # A company's own domain never comes from an ATS host (boards.greenhouse.io/acme is not acme's site).
    domain = _host(website) or (None if parsed or not careers else _host(careers))
    name = (body.name or "").strip() or (
        (ats_slug or (domain or "").split(".")[0]).replace("-", " ").replace("_", " ").title()
    )
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Could not derive a company name")
    normalized = normalize_company_name(name) or name.lower()

    match_conds = [Company.normalized_name == normalized]
    if domain:
        match_conds.append(Company.domain == domain)
    if ats_type and ats_slug:
        match_conds.append((Company.ats_type == ats_type) & (Company.ats_slug == ats_slug))
    company = db.scalar(select(Company).where(or_(*match_conds)).order_by(Company.id).limit(1))
    created = company is None
    if company is None:
        company = Company(name=name[:300], normalized_name=normalized[:300])
        db.add(company)
    company.domain = company.domain or domain
    company.website = company.website or website
    company.careers_url = company.careers_url or careers
    if ats_type:
        company.ats_type = ats_type
        company.ats_slug = ats_slug or company.ats_slug
        if ats_config:
            company.ats_config = ats_config
    company.track_jobs = True
    db.flush()
    _enqueue_board(db, company)
    audit(actor(user), "company.added" if created else "company.tracked", "company", company.id,
          {"name": company.name, "ats_type": company.ats_type}, client_ip(request), db=db)
    db.commit()
    return company_detail(db, company)


@router.patch("/{company_id}", response_model=CompanyDetail)
def patch_company(company_id: int, body: CompanyPatch, request: Request, db: DB, user: OwnerUser) -> CompanyDetail:
    company = get_company(db, company_id)
    sent = body.model_fields_set
    start_tracking = False
    if "notes" in sent:
        company.notes = body.notes
    if "ats_type" in sent:
        company.ats_type = (body.ats_type or "").strip().lower() or None
        start_tracking = company.track_jobs
    if "ats_slug" in sent:
        company.ats_slug = (body.ats_slug or "").strip() or None
        start_tracking = company.track_jobs
    if "track_jobs" in sent and body.track_jobs is not None:
        start_tracking = start_tracking or (body.track_jobs and not company.track_jobs)
        company.track_jobs = body.track_jobs
    if start_tracking and company.track_jobs:
        _enqueue_board(db, company)
    audit(actor(user), "company.updated", "company", company.id, {"fields": sorted(sent)}, client_ip(request), db=db)
    db.commit()
    return company_detail(db, company)


@router.post("/{company_id}/research", response_model=TaskRef)
def research(company_id: int, db: DB, user: OwnerUser) -> TaskRef:
    company = get_company(db, company_id)
    task_id = enqueue(kinds.COMPANY_RESEARCH, {"company_id": company.id, "force": True},
                      dedupe_key=f"research:{company.id}", entity_type="company", entity_id=company.id,
                      title=f"Researching {company.name}"[:300], db=db)
    company.research_status = "queued"
    db.commit()
    return TaskRef(task_id=task_id)


@router.post("/{company_id}/discover-contacts", response_model=TaskRef)
def discover_contacts(company_id: int, db: DB, user: OwnerUser) -> TaskRef:
    company = get_company(db, company_id)
    task_id = enqueue(kinds.CONTACTS_DISCOVER, {"company_id": company.id}, dedupe_key=f"contacts:{company.id}",
                      entity_type="company", entity_id=company.id,
                      title=f"Finding decision-makers at {company.name}"[:300], db=db)
    db.commit()
    return TaskRef(task_id=task_id)
