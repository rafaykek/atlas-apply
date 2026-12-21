"""Entity response models: jobs, companies, contacts, applications, approvals, outreach, documents.

Field names are the binding contract in ``docs/API.md`` — do not rename.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator

from app.schemas.common import (
    APIModel,
    EvidenceList,
    IntList,
    JsonDict,
    LenientQAReport,
    LenientReadiness,
    OptStrList,
    QAReport,
    Readiness,
    Sparse,
    StrList,
    lenient_items,
    lenient_model,
    scalar_str,
)

# --- jobs ------------------------------------------------------------------------------------------------------


class JobLocation(Sparse):
    city: str | None = None
    region: str | None = None
    country: str | None = None
    country_code: str | None = None


class SeenOn(Sparse):
    source: str | None = None
    url: str | None = None
    source_job_id: str | None = None
    location: str | None = None


class RiskFlag(Sparse):
    flag: str = ""
    detail: str | None = None


def _risk_flags(value: Any) -> list[Any]:
    """``string[] | {flag, detail?}[]`` — never a mix: if any entry is structured, all become structured."""
    items = value if isinstance(value, list | tuple) else []
    strings: list[str] = []
    structured: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            flag = scalar_str(item.get("flag") or item.get("type") or item.get("code") or item.get("message"))
            if flag:
                detail = scalar_str(item.get("detail") or item.get("details") or item.get("quote"))
                structured.append({"flag": flag, "detail": detail})
        elif (text := scalar_str(item)) is not None:
            strings.append(text)
    if structured:
        return [RiskFlag(flag=s) for s in strings] + [RiskFlag(**d) for d in structured]
    return strings


RiskFlags = Annotated[list[str] | list[RiskFlag], BeforeValidator(_risk_flags)]


class Dimension(Sparse):
    key: str = ""
    label: str = ""
    score: float = 0
    note: str | None = None


class MatchExplanation(Sparse):
    summary: str | None = None
    main_advantage: str | None = None
    potential_concern: str | None = None
    strengths: OptStrList = None
    concerns: OptStrList = None
    matched_skills: OptStrList = None
    missing_skills: OptStrList = None
    dimensions: Annotated[list[Dimension] | None, lenient_items(Dimension)] = None
    recommendation_text: str | None = None
    method: str | None = None
    model: str | None = None


class JobSummary(APIModel):
    id: int
    title: str
    company_name: str
    company_id: int | None = None
    source: str
    source_url: str | None = None
    apply_url: str | None = None
    location_raw: str | None = None
    countries: StrList = []
    remote_type: str
    remote_scope: str | None = None
    pakistan_eligible: str
    visa_sponsorship: str
    relocation: str
    category: str
    employment_type: str
    seniority: str
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    salary_usd_annual_min: float | None = None
    salary_usd_annual_max: float | None = None
    posted_at: datetime | None = None
    discovered_at: datetime
    last_verified_at: datetime | None = None
    is_active: bool
    stage: str
    stage_reason: str | None = None
    heuristic_score: float | None = None
    match_score: float | None = None
    priority_score: float | None = None
    competition_score: float | None = None  # estimate, higher = fewer applicants
    competition_level: str | None = None  # low | medium | high | very_high
    recommendation: str | None = None
    scam_risk: str
    llm_evaluated: bool
    application_id: int | None = None
    application_status: str | None = None
    sponsor_status: dict[str, Any] = {}  # company's official sponsor-register matches (UK/NL), if any


class JobDetail(JobSummary):
    description_text: str = ""
    department: str | None = None
    locations: Annotated[list[JobLocation], lenient_items(JobLocation)] = []
    timezone_requirement: str | None = None
    eligibility_evidence: EvidenceList = []
    visa_evidence: EvidenceList = []
    relocation_evidence: EvidenceList = []
    category_reason: str | None = None
    years_experience_min: float | None = None
    years_experience_max: float | None = None
    skills_required: StrList = []
    skills_nice: StrList = []
    education_requirement: str | None = None
    deadline: datetime | None = None
    equity: str | None = None
    salary_source: str | None = None
    score_breakdown: JsonDict = {}
    match_explanation: Annotated[MatchExplanation, lenient_model(MatchExplanation)] = MatchExplanation()
    risk_flags: RiskFlags = []
    also_seen_on: Annotated[list[SeenOn], lenient_items(SeenOn)] = []
    duplicate_of_id: int | None = None
    notes: str | None = None
    user_rating: int | None = None
    last_seen_at: datetime
    closed_at: datetime | None = None
    scored_at: datetime | None = None
    company: CompanySummary | None = None
    contacts: list[ContactSummary] = []
    application: ApplicationSummary | None = None


class JobFacetCountry(BaseModel):
    code: str
    count: int


class JobFacetName(BaseModel):
    name: str
    count: int


class JobFacetValue(BaseModel):
    value: str
    count: int


class JobFacets(BaseModel):
    countries: list[JobFacetCountry]
    sources: list[JobFacetName]
    categories: list[JobFacetValue]
    stages: list[JobFacetValue]
    seniority: list[JobFacetValue]


# --- companies -------------------------------------------------------------------------------------------------


class RecentDevelopment(Sparse):
    title: str = ""
    detail: str | None = None
    url: str | None = None
    date: str | None = None


class Opportunity(Sparse):
    observation: str = ""
    evidence_url: str | None = None
    suggestion: str = ""
    relevance: str = ""


class Dossier(Sparse):
    product: str | None = None
    problems_solved: OptStrList = None
    customers: OptStrList = None
    tech_stack: OptStrList = None
    engineering_direction: OptStrList = None
    recent_developments: Annotated[
        list[RecentDevelopment] | None, lenient_items(RecentDevelopment, from_str="title")
    ] = None
    opportunities: Annotated[list[Opportunity] | None, lenient_items(Opportunity, from_str="observation")] = None
    candidate_fit: OptStrList = None
    hiring_signals: OptStrList = None
    risks: OptStrList = None
    outreach_angles: OptStrList = None


class ResearchSource(Sparse):
    url: str = ""
    title: str | None = None


class Research(APIModel):
    id: int
    summary: str = ""
    dossier: Annotated[Dossier, lenient_model(Dossier)] = Dossier()
    sources: Annotated[list[ResearchSource], lenient_items(ResearchSource, from_str="url")] = []
    method: str
    model: str | None = None
    cost_usd: float = 0.0
    created_at: datetime


class ResearchRef(APIModel):
    id: int
    created_at: datetime
    method: str


class CompanySummary(APIModel):
    id: int
    name: str
    domain: str | None = None
    website: str | None = None
    careers_url: str | None = None
    ats_type: str | None = None
    ats_slug: str | None = None
    track_jobs: bool
    hq_country: str | None = None
    size: str | None = None
    funding_stage: str | None = None
    tags: StrList = []
    remote_policy: str | None = None
    hires_in_pakistan: str
    sponsor_status: JsonDict = {}
    quality_score: float | None = None
    research_status: str
    last_researched_at: datetime | None = None
    open_jobs: int = 0
    top_priority: float | None = None
    contacts_count: int = 0


class CompanyDetail(CompanySummary):
    description: str | None = None
    industries: StrList = []
    tech_stack: StrList = []
    office_countries: StrList = []
    relocation_evidence: EvidenceList = []
    quality_notes: str | None = None
    linkedin_url: str | None = None
    github_org: str | None = None
    notes: str | None = None
    research: Research | None = None
    research_history: list[ResearchRef] = []
    jobs: list[JobSummary] = []
    contacts: list[ContactSummary] = []
    outreach: list[OutreachSummary] = []


# --- contacts ------------------------------------------------------------------------------------------------------


class ContactSource(Sparse):
    url: str = ""
    quote: str | None = None


class ContactSummary(APIModel):
    id: int
    company_id: int | None = None
    company_name: str | None = None
    job_id: int | None = None
    name: str
    title: str | None = None
    role_category: str
    linkedin_url: str | None = None
    profile_url: str | None = None
    email: str | None = None
    contact_status: str
    crm_stage: str
    do_not_contact: bool
    last_contacted_at: datetime | None = None
    next_follow_up_at: datetime | None = None
    confidence: float | None = None


class ContactDetail(ContactSummary):
    relevance: str | None = None
    outreach_strategy: str | None = None
    sources: Annotated[list[ContactSource], lenient_items(ContactSource, from_str="url")] = []
    email_source: str | None = None
    related_job_ids: IntList = []
    notes: str | None = None
    outreach: list[OutreachSummary] = []
    correspondence: list[CorrespondenceOut] = []


class ContactColumn(BaseModel):
    stage: str
    label: str
    items: list[ContactSummary]


class ContactBoard(BaseModel):
    columns: list[ContactColumn]


# --- correspondence -----------------------------------------------------------------------------------------------


class CorrespondenceOut(APIModel):
    id: int
    direction: str
    channel: str
    contact_id: int | None = None
    company_id: int | None = None
    application_id: int | None = None
    from_address: str | None = None
    to_address: str | None = None
    subject: str | None = None
    body_text: str = ""
    occurred_at: datetime
    classification: str
    summary: str | None = None
    requires_attention: bool


# --- outreach --------------------------------------------------------------------------------------------------------


class PersonalizationEvidence(Sparse):
    claim: str = ""
    source_url: str | None = None
    quote: str | None = None


class OutreachSummary(APIModel):
    id: int
    contact_id: int | None = None
    contact_name: str | None = None
    contact_title: str | None = None
    company_id: int | None = None
    company_name: str | None = None
    job_id: int | None = None
    job_title: str | None = None
    application_id: int | None = None
    channel: str
    kind: str
    strategy: str | None = None
    to_address: str | None = None
    subject: str | None = None
    status: str
    qa_status: str
    approved_at: datetime | None = None
    sent_at: datetime | None = None
    created_at: datetime


class OutreachDetail(OutreachSummary):
    body: str = ""
    personalization_evidence: Annotated[
        list[PersonalizationEvidence], lenient_items(PersonalizationEvidence, from_str="claim")
    ] = []
    qa_report: LenientQAReport = QAReport()
    error: str | None = None
    parent_id: int | None = None
    contact: ContactSummary | None = None
    contact_status: str | None = None


# --- documents -----------------------------------------------------------------------------------------------------------


class DocumentFiles(Sparse):
    pdf: str | None = None
    docx: str | None = None
    md: str | None = None


class DocChange(Sparse):
    section: str | None = None
    item_id: str | None = None
    change: str = ""
    reason: str = ""


class DocumentSummary(APIModel):
    id: int
    kind: str
    title: str
    status: str
    version: int
    parent_id: int | None = None
    application_id: int | None = None
    job_id: int | None = None
    company_id: int | None = None
    master_cv_version_id: int | None = None
    qa_status: str
    generated_by: str | None = None
    model: str | None = None
    created_at: datetime
    files: Annotated[DocumentFiles, lenient_model(DocumentFiles)] = DocumentFiles()


class DocumentDetail(DocumentSummary):
    content: JsonDict = {}
    text: str = ""
    changes: Annotated[list[DocChange], lenient_items(DocChange, from_str="change")] = []
    qa_report: LenientQAReport = QAReport()


class MasterCVOut(APIModel):
    id: int
    version_no: int
    original_filename: str | None = None
    file_sha256: str | None = None
    is_current: bool
    created_at: datetime
    created_by: str
    notes: str | None = None
    structured: JsonDict = {}
    file_url: str


class MasterCVList(BaseModel):
    current: MasterCVOut | None = None
    versions: list[MasterCVOut]


# --- applications ------------------------------------------------------------------------------------------------------


def _answer_value(value: Any) -> str | list[str] | None:
    if value is None:
        return None
    if isinstance(value, list | tuple):
        return [s for item in value if (s := scalar_str(item)) is not None]
    return scalar_str(value)


class PreparedAnswerOut(APIModel):
    id: str
    label: str = ""
    type: str = "text"
    required: bool = False
    options: StrList = []
    description: str | None = None
    kind: str = "custom"
    standard_key: str | None = None
    answer: Annotated[str | list[str] | None, BeforeValidator(_answer_value)] = None
    answer_source: str | None = None
    provenance: str | None = None
    confidence: float | None = None
    needs_user_input: bool = False
    sensitive: bool = False
    note: str | None = None


PreparedAnswers = Annotated[list[PreparedAnswerOut], lenient_items(PreparedAnswerOut)]


class SubmissionEvidence(Sparse):
    type: str | None = None
    text: str | None = None
    url: str | None = None
    screenshot_url: str | None = None
    detected_at: str | None = None


class EvidenceScreenshot(APIModel):
    """A page screenshot taken during a submission attempt (form filled, after the click, confirmation, …)."""

    name: str
    label: str  # capture label: filled | confirmation | uncertain | captcha | validation-errors | …
    captured_at: datetime | None = None
    url: str


class TimelineItem(Sparse):
    ts: datetime
    kind: str
    title: str
    detail: str | None = None


class ApplicationSummary(APIModel):
    id: int
    job_id: int
    company_id: int | None = None
    company_name: str
    job_title: str
    location: str | None = None
    category: str
    priority_score: float | None = None
    match_score: float | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    salary_usd_annual_min: float | None = None
    salary_usd_annual_max: float | None = None
    status: str
    status_reason: str | None = None
    method: str
    apply_url: str | None = None
    unresolved_count: int
    qa_status: str
    prepared_at: datetime | None = None
    approved_at: datetime | None = None
    submitted_at: datetime | None = None
    last_contact_at: datetime | None = None
    next_follow_up_at: datetime | None = None
    follow_up_count: int
    created_at: datetime
    updated_at: datetime


class ApplicationTask(Sparse):
    """Background work on an application: its queued/running tasks (preparing, re-tailoring, submitting…), or —
    when a draft has none although it is still being prepared — the last one, which stopped."""

    id: int
    kind: str
    title: str | None = None
    status: str  # queued | running | dead | cancelled | succeeded
    run_at: datetime | None = None  # a queued task starts then
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempts: int = 0
    max_attempts: int = 0
    waiting_reason: str | None = None  # queued on purpose until run_at: budget used up, plan usage limit, Claude busy…
    error: str | None = None  # the last failure (a retry is scheduled, or the task stopped)


class HandoffOut(APIModel):
    """A live browser page waiting for the user (a CAPTCHA, an emailed code, or the final click in assisted mode)."""

    id: int
    application_id: int
    company_name: str | None = None
    job_title: str | None = None
    kind: str  # captcha | code | assisted | check
    status: str  # waiting | checking_code | resolved | expired | cancelled | failed
    detail: str = ""
    code_length: int | None = None
    code_sent_to: str | None = None
    code_attempts: int = 0
    code_error: str | None = None
    window: bool = False  # a visible browser window is open on the machine running Atlas Apply
    live: bool = True  # the live view can show and drive the page
    submit_clicked: bool = False
    deadline: datetime
    seconds_left: int = 0
    created_at: datetime
    resolved_at: datetime | None = None
    outcome: str | None = None
    frame_url: str


class ApplicationDetail(ApplicationSummary):
    tasks: list[ApplicationTask] = []
    questions: PreparedAnswers = []
    readiness: LenientReadiness = Readiness()
    qa_report: LenientQAReport = QAReport()
    submission_evidence: Annotated[SubmissionEvidence, lenient_model(SubmissionEvidence)] = SubmissionEvidence()
    screenshots: list[EvidenceScreenshot] = []  # every attempt's captures, oldest first
    submission_attempts: int = 0
    last_error: str | None = None
    notes: str | None = None
    outcome_notes: str | None = None
    cv_document: DocumentSummary | None = None
    cover_letter_document: DocumentSummary | None = None
    other_documents: list[DocumentSummary] = []
    job: JobDetail
    contacts: list[ContactSummary] = []
    outreach: list[OutreachSummary] = []
    correspondence: list[CorrespondenceOut] = []
    timeline: list[TimelineItem] = []
    handoff: HandoffOut | None = None  # the page waiting for you right now, if any


class ApplicationColumn(BaseModel):
    status: str
    label: str
    items: list[ApplicationSummary]


class ApplicationBoard(BaseModel):
    columns: list[ApplicationColumn]


# --- approvals ------------------------------------------------------------------------------------------------------------


class ApprovalJob(APIModel):
    title: str
    company_name: str
    location_raw: str | None = None
    countries: StrList = []
    remote_type: str
    category: str
    visa_sponsorship: str
    relocation: str
    pakistan_eligible: str
    apply_url: str | None = None
    source_url: str | None = None
    posted_at: datetime | None = None
    match_summary: str | None = None
    main_advantage: str | None = None
    potential_concern: str | None = None


class ApprovalApplication(ApplicationSummary):
    job: ApprovalJob
    cv_document: DocumentSummary | None = None
    cover_letter_document: DocumentSummary | None = None
    unresolved_questions: list[PreparedAnswerOut] = []
    questions_count: int = 0
    contacts: list[ContactSummary] = []
    outreach: list[OutreachSummary] = []
    readiness: LenientReadiness = Readiness()


class HumanRequestOut(APIModel):
    id: int
    kind: str
    status: str
    title: str
    prompt: str = ""
    options: StrList = []
    entity_type: str | None = None
    entity_id: int | None = None
    answer: str | None = None
    created_at: datetime


class ApprovalCounts(BaseModel):
    applications: int
    outreach: int
    human_requests: int
    needs_human: int


class ApprovalsOut(BaseModel):
    applications: list[ApprovalApplication]
    outreach: list[OutreachDetail]
    human_requests: list[HumanRequestOut]
    counts: ApprovalCounts


class BulkResult(Sparse):
    type: str
    id: int
    ok: bool
    status: str | None = None
    error: str | None = None


class BulkOut(BaseModel):
    results: list[BulkResult]


# Resolve forward references between the entity models.
for _model in (JobDetail, CompanyDetail, ContactDetail, OutreachDetail, ApplicationDetail, ApprovalApplication):
    _model.model_rebuild()
