"""Jobs: discovery listing (filters / views / sorting), facets, detail, user triage and agent actions."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import String, and_, cast, func, or_, select

from app.api.deps import DB, CurrentUser, OwnerUser, Paging, actor, client_ip
from app.core.activity import audit
from app.intel.competition import LEVELS
from app.models import Application, Job, JobCategory, JobStage
from app.orchestrator import kinds, pipeline
from app.orchestrator.queue import enqueue
from app.schemas.builders import HIDDEN_STAGES, application_refs, job_detail, job_summaries, nulls_last
from app.schemas.common import Paged, TaskRef, like_pattern, split_csv
from app.schemas.entities import JobDetail, JobFacets, JobSummary
from app.schemas.inputs import JobPatch

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

RELOCATION_CATEGORIES = (JobCategory.RELOCATION_VISA.value, JobCategory.REMOTE_TO_RELOCATION.value)
REMOTE_CATEGORIES = (JobCategory.REMOTE_PK_ELIGIBLE.value, JobCategory.CONTRACTOR.value, JobCategory.REMOTE_UNCLEAR.value)
# competition level -> [lo, hi) score range (scores are "higher = fewer applicants")
COMPETITION_RANGES = {level: (floor, next((f for f, _ in reversed(LEVELS) if f > floor), 101.0))
                      for floor, level in LEVELS}
_ELIGIBLE_BOOL = {"true": ["yes", "likely"], "1": ["yes", "likely"], "false": ["no"], "0": ["no"]}


def get_job(db: DB, job_id: int) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return job


def _salary_usd():
    return func.coalesce(Job.salary_usd_annual_max, Job.salary_usd_annual_min)


@router.get("", response_model=Paged[JobSummary])
def list_jobs(
    db: DB,
    user: CurrentUser,
    paging: Paging,
    q: str | None = None,
    view: Literal["all", "relocation", "remote", "high_priority", "filtered"] = "all",
    category: str | None = None,
    country: str | None = None,
    remote_type: str | None = None,
    eligible: str | None = None,
    sponsorship: str | None = None,
    relocation: str | None = None,
    seniority: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    min_match: float | None = None,
    min_priority: float | None = None,
    competition: str | None = None,  # csv of low|medium|high|very_high
    min_salary_usd: float | None = None,
    posted_within_days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    active_only: bool = True,
    include_filtered: bool = False,
    sort: Literal["priority", "match", "competition", "posted", "discovered", "salary"] = "priority",
    order: Literal["asc", "desc"] = "desc",
) -> Paged[JobSummary]:
    conds = []
    if active_only:
        conds.append(Job.is_active.is_(True))
    stages = split_csv(stage)
    if view == "relocation":
        conds.append(Job.category.in_(RELOCATION_CATEGORIES))
    elif view == "remote":
        conds.append(Job.category.in_(REMOTE_CATEGORIES))
    elif view == "high_priority":
        conds.append(Job.stage == JobStage.HIGH_PRIORITY.value)
    elif view == "filtered":
        conds.append(Job.stage == JobStage.FILTERED_OUT.value)
    if stages:
        conds.append(Job.stage.in_(stages))
    elif view != "filtered":
        hidden = [JobStage.DUPLICATE.value] + ([] if include_filtered else [JobStage.FILTERED_OUT.value])
        conds.append(Job.stage.notin_(hidden))
    if q and q.strip():
        pattern = like_pattern(q)
        conds.append(or_(Job.title.ilike(pattern, escape="\\"), Job.company_name.ilike(pattern, escape="\\"),
                         Job.location_raw.ilike(pattern, escape="\\")))
    for column, raw in ((Job.category, category), (Job.remote_type, remote_type), (Job.visa_sponsorship, sponsorship),
                        (Job.relocation, relocation), (Job.seniority, seniority), (Job.source, source)):
        values = split_csv(raw)
        if values:
            conds.append(column.in_(values))
    eligible_values = [v for part in split_csv(eligible) for v in _ELIGIBLE_BOOL.get(part.lower(), [part])]
    if eligible_values:
        conds.append(Job.pakistan_eligible.in_(eligible_values))
    codes = [c.upper() for c in split_csv(country) if c.isalpha() and len(c) <= 3]
    if codes:  # JSON array membership, portable across SQLite/PostgreSQL text renderings: ["DE", "NL"]
        conds.append(or_(*[cast(Job.countries, String).like(f'%"{code}"%') for code in codes]))
    if min_match is not None:
        conds.append(Job.match_score >= min_match)
    if min_priority is not None:
        conds.append(Job.priority_score >= min_priority)
    levels = [lv for lv in split_csv(competition) if lv in COMPETITION_RANGES]
    if levels:
        conds.append(or_(*[and_(Job.competition_score >= lo, Job.competition_score < hi)
                           for lo, hi in (COMPETITION_RANGES[lv] for lv in levels)]))
    if min_salary_usd is not None:
        conds.append(_salary_usd() >= min_salary_usd)
    if posted_within_days:
        since = datetime.now(UTC) - timedelta(days=posted_within_days)
        conds.append(func.coalesce(Job.posted_at, Job.discovered_at) >= since)

    sort_col = {
        "priority": Job.priority_score,
        "match": Job.match_score,
        "competition": Job.competition_score,  # desc = least competition first
        "posted": Job.posted_at,
        "discovered": Job.discovered_at,
        "salary": _salary_usd(),
    }[sort]
    total = db.scalar(select(func.count(Job.id)).where(*conds)) or 0
    rows = db.execute(
        select(Job, Application.id, Application.status)
        .outerjoin(Application, Application.job_id == Job.id)
        .where(*conds)
        .order_by(*nulls_last(sort_col, descending=order == "desc"), Job.id.desc())
        .offset(paging.offset)
        .limit(paging.page_size)
    ).all()
    refs = {job.id: (aid, st) for job, aid, st in rows if aid is not None}
    items = job_summaries(db, [r[0] for r in rows], refs=refs)
    return Paged[JobSummary](items=items, total=total, page=paging.page, page_size=paging.page_size)


@router.get("/facets", response_model=JobFacets)
def facets(db: DB, user: CurrentUser) -> JobFacets:
    active = [Job.is_active.is_(True)]
    visible = [*active, Job.stage.notin_(HIDDEN_STAGES)]

    def grouped(column, conds):
        return db.execute(select(column, func.count(Job.id)).where(*conds).group_by(column)
                          .order_by(func.count(Job.id).desc(), column)).all()

    countries: Counter[str] = Counter()
    for codes in db.scalars(select(Job.countries).where(*visible)):
        for code in set(codes or []) if isinstance(codes, list) else ():
            if isinstance(code, str) and code:
                countries[code.upper()] += 1
    return JobFacets.model_validate({
        "countries": [{"code": c, "count": n} for c, n in sorted(countries.items(), key=lambda kv: (-kv[1], kv[0]))],
        "sources": [{"name": v, "count": n} for v, n in grouped(Job.source, visible)],
        "categories": [{"value": v, "count": n} for v, n in grouped(Job.category, visible)],
        "stages": [{"value": v, "count": n} for v, n in grouped(Job.stage, active)],
        "seniority": [{"value": v, "count": n} for v, n in grouped(Job.seniority, visible)],
    })


@router.get("/{job_id}", response_model=JobDetail)
def get_job_detail(job_id: int, db: DB, user: CurrentUser) -> JobDetail:
    return job_detail(db, get_job(db, job_id))


@router.patch("/{job_id}", response_model=JobDetail)
def patch_job(job_id: int, body: JobPatch, request: Request, db: DB, user: OwnerUser) -> JobDetail:
    job = get_job(db, job_id)
    sent = body.model_fields_set
    if "stage" in sent and body.stage and body.stage != job.stage:
        audit(actor(user), "job.stage_changed", "job", job.id, {"from": job.stage, "to": body.stage},
              client_ip(request), db=db)
        job.stage = body.stage
        job.stage_reason = "Set by user"
    if "notes" in sent:
        job.notes = body.notes
    if "user_rating" in sent:
        job.user_rating = body.user_rating or None  # 0 clears the rating
    db.commit()
    return job_detail(db, job)


@router.post("/{job_id}/prepare-application", response_model=TaskRef)
def prepare_application(job_id: int, request: Request, db: DB, user: OwnerUser) -> TaskRef:
    job = get_job(db, job_id)
    if application_refs(db, [job.id]):
        raise HTTPException(status.HTTP_409_CONFLICT, "An application already exists for this job")
    if job.duplicate_of_id:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This posting duplicates job #{job.duplicate_of_id}; "
                                                      "prepare the application from the original")
    task_id = pipeline.request_application(job.id, db=db, requested_by_user=True)
    audit(actor(user), "job.prepare_requested", "job", job.id, {"task_id": task_id}, client_ip(request), db=db)
    db.commit()
    return pipeline.task_ref(db, task_id, "application")  # says so when it will wait for the budget


@router.post("/{job_id}/rescore", response_model=TaskRef)
def rescore(job_id: int, db: DB, user: OwnerUser) -> TaskRef:
    job = get_job(db, job_id)
    task_id = enqueue(kinds.MATCH_JOB, {"job_id": job.id, "force": True}, dedupe_key=f"match:{job.id}",
                      entity_type="job", entity_id=job.id, title=f"Re-scoring {job.title}"[:300], db=db)
    db.commit()
    return TaskRef(task_id=task_id)


@router.post("/{job_id}/verify", response_model=TaskRef)
def verify(job_id: int, db: DB, user: OwnerUser) -> TaskRef:
    job = get_job(db, job_id)
    task_id = enqueue(kinds.JOBS_VERIFY_ONE, {"job_id": job.id}, dedupe_key=f"verify:{job.id}",
                      entity_type="job", entity_id=job.id, title=f"Checking {job.title} is still open"[:300], db=db)
    db.commit()
    return TaskRef(task_id=task_id)
