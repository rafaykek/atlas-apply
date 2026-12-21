"""ORM models. Single source of truth for the persistent schema.

Conventions
-----------
* Integer surrogate keys, UTC-aware timestamps (``UTCDateTime``).
* JSON columns are NOT mutation-tracked: always *reassign* (``obj.data = {**obj.data, "k": v}``)
  or call ``sqlalchemy.orm.attributes.flag_modified(obj, "data")``.
* Enum-valued columns are stored as strings; the allowed values live in ``app.models.enums``.
* "evidence" JSON fields hold lists of ``{"quote": str, "source": str, "url": str | None}`` so every
  inference shown in the UI can be traced back to the text it came from.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.models.enums import (
    ApplicationStatus,
    ContactStatus,
    CRMStage,
    DocumentStatus,
    Eligibility,
    EmploymentType,
    HumanRequestStatus,
    JobCategory,
    JobStage,
    OutreachStatus,
    QAStatus,
    RelocationStatus,
    RemoteType,
    RiskLevel,
    Seniority,
    Severity,
    SponsorshipStatus,
    TaskStatus,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes on every backend (SQLite drops tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):  # noqa: ANN001
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect):  # noqa: ANN001
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


JSONType = JSON().with_variant(JSONB(), "postgresql")


class EncryptedJSON(TypeDecorator):
    """JSON encrypted at rest with Fernet (personal knowledge base, answer bank)."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):  # noqa: ANN001
        if value is None:
            return None
        from app.core.security import encrypt_json  # lazy: avoid import cycle

        return encrypt_json(value)

    def process_result_value(self, value, dialect):  # noqa: ANN001
        if value is None:
            return None
        from app.core.security import decrypt_json

        return decrypt_json(value)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONType, list[Any]: JSONType}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Auth / settings / credentials
# ---------------------------------------------------------------------------


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="owner", nullable=False)  # owner | viewer
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(400))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    user: Mapped[User] = relationship()


class Setting(Base):
    """Key/value store for user-editable preferences (see app.core.settings_store)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class IntegrationCredential(Base):
    """Credentials entered from the dashboard. ``secret_encrypted`` is Fernet-encrypted JSON."""

    __tablename__ = "integration_credentials"

    provider: Mapped[str] = mapped_column(String(50), primary_key=True)  # anthropic|smtp|imap|telegram|hunter
    secret_encrypted: Mapped[str | None] = mapped_column(Text)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # non-secret fields (host, port ...)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="unconfigured")  # unconfigured|ok|error
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------------------
# Candidate knowledge base
# ---------------------------------------------------------------------------


class MasterCVVersion(Base):
    """Immutable versions of the master CV. Never overwritten — a change creates a new version."""

    __tablename__ = "master_cv_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version_no: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(300))
    file_path: Mapped[str | None] = mapped_column(String(500))  # relative to data_dir
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    raw_text: Mapped[str] = mapped_column(Text, default="")
    structured: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # see app.profile.schema.CVData
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(50), default="system")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class CandidateProfile(Base):
    """Singleton (id=1) verified candidate knowledge base. See app.profile.schema.ProfileData."""

    __tablename__ = "candidate_profile"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, default=dict)
    master_cv_version_id: Mapped[int | None] = mapped_column(ForeignKey("master_cv_versions.id"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ProfileRevision(Base):
    __tablename__ = "profile_revisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, default=dict)
    changed_by: Mapped[str] = mapped_column(String(50), default="user")
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Companies, jobs, sources
# ---------------------------------------------------------------------------


class Company(TimestampMixin, Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    domain: Mapped[str | None] = mapped_column(String(255), index=True)
    website: Mapped[str | None] = mapped_column(String(500))
    careers_url: Mapped[str | None] = mapped_column(String(500))
    linkedin_url: Mapped[str | None] = mapped_column(String(500))
    github_org: Mapped[str | None] = mapped_column(String(200))
    # ATS used for its job board: greenhouse|lever|ashby|workable|smartrecruiters|recruitee|personio|workday|none
    ats_type: Mapped[str | None] = mapped_column(String(40))
    ats_slug: Mapped[str | None] = mapped_column(String(200))
    ats_config: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # e.g. workday host/site
    track_jobs: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # poll its ATS board
    hq_country: Mapped[str | None] = mapped_column(String(80))
    office_countries: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    size: Mapped[str | None] = mapped_column(String(40))  # "11-50", "1000+"
    funding_stage: Mapped[str | None] = mapped_column(String(60))
    description: Mapped[str | None] = mapped_column(Text)
    industries: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    tech_stack: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    tags: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # yc, ai-native, remote-first, vc:<name> ...
    remote_policy: Mapped[str | None] = mapped_column(String(60))  # remote_first|hybrid|office|unknown
    hires_in_pakistan: Mapped[str] = mapped_column(String(20), default=Eligibility.UNCLEAR.value)
    # {"uk": {"licensed": true, "routes": [...], "rating": "A", "checked_at": iso}, "nl": {...}}
    sponsor_status: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    relocation_evidence: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    quality_score: Mapped[float | None] = mapped_column(Float)  # 0-100
    quality_notes: Mapped[str | None] = mapped_column(Text)
    research_status: Mapped[str] = mapped_column(String(30), default="none")  # none|queued|done|failed
    last_researched_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str | None] = mapped_column(Text)

    jobs: Mapped[list[Job]] = relationship(back_populates="company")
    contacts: Mapped[list[Contact]] = relationship(back_populates="company")
    research: Mapped[list[CompanyResearch]] = relationship(
        back_populates="company", order_by="CompanyResearch.created_at.desc()"
    )

    __table_args__ = (Index("ix_companies_ats", "ats_type", "ats_slug"),)


class CompanyResearch(Base):
    """A research dossier produced by the Company Intelligence agent (versioned, never edited in place)."""

    __tablename__ = "company_research"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    # Structured dossier: product, problems_solved, customers, tech_stack, engineering_direction,
    # recent_developments, opportunities[{observation, evidence_url, suggestion, relevance}],
    # candidate_fit[], hiring_signals[], risks[]
    dossier: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    sources: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # [{url, title, retrieved_at}]
    method: Mapped[str] = mapped_column(String(30), default="llm_web")  # llm_web | deterministic
    model: Mapped[str | None] = mapped_column(String(80))
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)

    company: Mapped[Company] = relationship(back_populates="research")


class Job(TimestampMixin, Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    company_name: Mapped[str] = mapped_column(String(300), nullable=False)  # as listed by the source

    # provenance ---------------------------------------------------------------
    source: Mapped[str] = mapped_column(String(50), nullable=False)  # greenhouse|lever|remoteok|...
    source_job_id: Mapped[str] = mapped_column(String(300), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(1000))  # listing page
    apply_url: Mapped[str | None] = mapped_column(String(1000))
    also_seen_on: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # [{source, url, source_job_id}]
    raw: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # trimmed source payload

    # content ------------------------------------------------------------------
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    normalized_title: Mapped[str] = mapped_column(String(400), default="")
    role_family: Mapped[str | None] = mapped_column(String(60))  # ai_engineer|ml_engineer|backend|fullstack|...
    description_text: Mapped[str] = mapped_column(Text, default="")
    description_html: Mapped[str | None] = mapped_column(Text)  # sanitised; never rendered unsanitised
    department: Mapped[str | None] = mapped_column(String(200))

    # location & eligibility ---------------------------------------------------------
    location_raw: Mapped[str | None] = mapped_column(String(500))
    locations: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # [{city, region, country, country_code}]
    countries: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # ISO-3166 alpha-2 codes
    remote_type: Mapped[str] = mapped_column(String(20), default=RemoteType.UNKNOWN.value)
    remote_scope: Mapped[str | None] = mapped_column(String(300))  # "worldwide", "EMEA", "US only", "UTC±3" ...
    timezone_requirement: Mapped[str | None] = mapped_column(String(200))
    pakistan_eligible: Mapped[str] = mapped_column(String(20), default=Eligibility.UNCLEAR.value)
    eligibility_evidence: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    visa_sponsorship: Mapped[str] = mapped_column(String(20), default=SponsorshipStatus.UNKNOWN.value)
    visa_evidence: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    relocation: Mapped[str] = mapped_column(String(20), default=RelocationStatus.UNKNOWN.value)
    relocation_evidence: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    category: Mapped[str] = mapped_column(String(30), default=JobCategory.UNCLASSIFIED.value, index=True)
    category_reason: Mapped[str | None] = mapped_column(Text)

    # terms -----------------------------------------------------------------------
    employment_type: Mapped[str] = mapped_column(String(20), default=EmploymentType.UNKNOWN.value)
    seniority: Mapped[str] = mapped_column(String(20), default=Seniority.UNKNOWN.value)
    years_experience_min: Mapped[float | None] = mapped_column(Float)
    years_experience_max: Mapped[float | None] = mapped_column(Float)
    salary_min: Mapped[float | None] = mapped_column(Float)
    salary_max: Mapped[float | None] = mapped_column(Float)
    salary_currency: Mapped[str | None] = mapped_column(String(8))
    salary_period: Mapped[str | None] = mapped_column(String(10))  # year|month|day|hour
    salary_usd_annual_min: Mapped[float | None] = mapped_column(Float)
    salary_usd_annual_max: Mapped[float | None] = mapped_column(Float)
    salary_source: Mapped[str | None] = mapped_column(String(30))  # posting|ats_field|estimate
    equity: Mapped[str | None] = mapped_column(String(100))
    skills_required: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    skills_nice: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    education_requirement: Mapped[str | None] = mapped_column(String(300))
    deadline: Mapped[datetime | None] = mapped_column(UTCDateTime)

    # freshness ------------------------------------------------------------------------
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    discovered_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    # dedupe -------------------------------------------------------------------------------
    fingerprint: Mapped[str] = mapped_column(String(64), default="", index=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))

    # evaluation ---------------------------------------------------------------------------
    stage: Mapped[str] = mapped_column(String(30), default=JobStage.DISCOVERED.value, index=True)
    stage_reason: Mapped[str | None] = mapped_column(Text)
    heuristic_score: Mapped[float | None] = mapped_column(Float)  # deterministic pre-score 0-100
    match_score: Mapped[float | None] = mapped_column(Float, index=True)  # candidate↔job fit 0-100
    priority_score: Mapped[float | None] = mapped_column(Float, index=True)  # objective-weighted ranking 0-100
    # estimated competition for the opening, 0-100, higher = fewer applicants (app/intel/competition.py)
    competition_score: Mapped[float | None] = mapped_column(Float, index=True)
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    # {summary, strengths[], concerns[], main_advantage, potential_concern, dimension_notes{...},
    #  method: heuristic|llm, model}
    match_explanation: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    recommendation: Mapped[str | None] = mapped_column(String(20))
    scored_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    llm_evaluated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scam_risk: Mapped[str] = mapped_column(String(10), default=RiskLevel.LOW.value)
    risk_flags: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # scam / prompt-injection indicators
    user_rating: Mapped[int | None] = mapped_column(Integer)  # -1 / +1 feedback, used by strategy agent
    notes: Mapped[str | None] = mapped_column(Text)

    company: Mapped[Company | None] = relationship(back_populates="jobs")
    application: Mapped[Application | None] = relationship(back_populates="job", uselist=False)

    __table_args__ = (
        UniqueConstraint("source", "source_job_id", name="uq_jobs_source_id"),
        Index("ix_jobs_stage_priority", "stage", "priority_score"),
    )


class SourceRun(Base):
    """One execution of a job source connector (observability + incremental state)."""

    __tablename__ = "source_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    target: Mapped[str | None] = mapped_column(String(300))  # e.g. company slug or search query
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|ok|partial|error
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    fetched: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    relevant: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    task_id: Mapped[int | None] = mapped_column(Integer)


class SponsorRegisterEntry(Base):
    """Official government registers of licensed visa sponsors (UK Home Office, NL IND)."""

    __tablename__ = "sponsor_register"

    id: Mapped[int] = mapped_column(primary_key=True)
    country: Mapped[str] = mapped_column(String(2), nullable=False)  # GB | NL
    organisation: Mapped[str] = mapped_column(String(400), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(400), nullable=False, index=True)
    town: Mapped[str | None] = mapped_column(String(200))
    route: Mapped[str | None] = mapped_column(String(200))
    rating: Mapped[str | None] = mapped_column(String(100))
    register_date: Mapped[str | None] = mapped_column(String(40))
    loaded_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


# ---------------------------------------------------------------------------
# Contacts / CRM / outreach / correspondence
# ---------------------------------------------------------------------------


class Contact(TimestampMixin, Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))  # primary related job
    related_job_ids: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str | None] = mapped_column(String(300))
    role_category: Mapped[str] = mapped_column(String(40), default="other")
    linkedin_url: Mapped[str | None] = mapped_column(String(500))
    profile_url: Mapped[str | None] = mapped_column(String(500))  # other public profile (team page, GitHub, blog)
    email: Mapped[str | None] = mapped_column(String(320))
    contact_status: Mapped[str] = mapped_column(String(30), default=ContactStatus.UNAVAILABLE.value)
    email_source: Mapped[str | None] = mapped_column(String(500))  # URL / description of where it was found
    relevance: Mapped[str | None] = mapped_column(Text)  # why this person matters
    outreach_strategy: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # [{url, quote}]
    confidence: Mapped[float | None] = mapped_column(Float)  # 0-1 identity confidence
    crm_stage: Mapped[str] = mapped_column(String(30), default=CRMStage.DISCOVERED.value, index=True)
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_contacted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_response_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    next_follow_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str | None] = mapped_column(Text)

    company: Mapped[Company | None] = relationship(back_populates="contacts")

    __table_args__ = (Index("ix_contacts_company_name", "company_id", "name"),)


class OutreachMessage(TimestampMixin, Base):
    __tablename__ = "outreach_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("outreach_messages.id", ondelete="SET NULL"))
    channel: Mapped[str] = mapped_column(String(20), default="email")
    kind: Mapped[str] = mapped_column(String(30), default="initial")
    strategy: Mapped[str | None] = mapped_column(String(60))  # founder|cto|eng_manager|recruiter|talent|engineer
    to_address: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    # every personalised claim must map to a source: [{claim, source_url, quote}]
    personalization_evidence: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(20), default=OutreachStatus.NEEDS_REVIEW.value, index=True)
    qa_status: Mapped[str] = mapped_column(String(20), default=QAStatus.PENDING.value)
    qa_report: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    scheduled_for: Mapped[datetime | None] = mapped_column(UTCDateTime)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    provider_message_id: Mapped[str | None] = mapped_column(String(300))  # RFC822 Message-ID
    thread_key: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(80))


class Correspondence(Base):
    """Every inbound/outbound communication (email sync, sent outreach, portal confirmations)."""

    __tablename__ = "correspondence"

    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)  # inbound|outbound
    channel: Mapped[str] = mapped_column(String(20), default="email")
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"), index=True)
    outreach_id: Mapped[int | None] = mapped_column(ForeignKey("outreach_messages.id", ondelete="SET NULL"))
    from_address: Mapped[str | None] = mapped_column(String(320))
    to_address: Mapped[str | None] = mapped_column(String(1000))
    subject: Mapped[str | None] = mapped_column(String(500))
    body_text: Mapped[str] = mapped_column(Text, default="")
    message_id: Mapped[str | None] = mapped_column(String(500), unique=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(500))
    thread_key: Mapped[str | None] = mapped_column(String(500), index=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    classification: Mapped[str] = mapped_column(String(30), default="unclassified")
    summary: Mapped[str | None] = mapped_column(Text)
    requires_attention: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)


# ---------------------------------------------------------------------------
# Applications & documents
# ---------------------------------------------------------------------------


class Application(TimestampMixin, Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    # One application per (canonical) job — the core duplicate-application guard.
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True, nullable=False)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(30), default=ApplicationStatus.DRAFTING.value, index=True)
    status_reason: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str] = mapped_column(String(30), default="manual")  # SubmissionMethod
    apply_url: Mapped[str | None] = mapped_column(String(1000))

    cv_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    cover_letter_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    # Form questions + prepared answers:
    # [{id, label, type, required, options[], answer, answer_source: profile|answer_bank|llm|user,
    #   provenance, confidence, needs_user_input: bool, sensitive: bool, field_ref}]
    questions: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    unresolved_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    readiness: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # checklist shown in Approval Center
    qa_status: Mapped[str] = mapped_column(String(20), default=QAStatus.PENDING.value)
    qa_report: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)

    prepared_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Evidence of a confirmed submission: {type: confirmation_page|email|user_attested, text, url,
    # screenshot_path, html_path, detected_at}
    submission_evidence: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    submission_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)

    last_contact_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    next_follow_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    follow_up_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    outcome_notes: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    job: Mapped[Job] = relationship(back_populates="application")
    cv_document: Mapped[Document | None] = relationship(foreign_keys=[cv_document_id])
    cover_letter_document: Mapped[Document | None] = relationship(foreign_keys=[cover_letter_document_id])


class Document(Base):
    """Generated or uploaded document. Versioned via parent_id; content kept as structured JSON + text."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False, index=True)  # DocumentKind
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=DocumentStatus.DRAFT.value)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    application_id: Mapped[int | None] = mapped_column(Integer, index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), index=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    master_cv_version_id: Mapped[int | None] = mapped_column(ForeignKey("master_cv_versions.id"))
    content: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # structured (e.g. tailored CVData)
    text: Mapped[str] = mapped_column(Text, default="")  # plain-text / markdown rendering
    # Traceability: [{section, item_id, change, reason}] (tailored CV) or rationale for letters
    changes: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    files: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # {"pdf": rel_path, "docx": ..., "md": ...}
    qa_status: Mapped[str] = mapped_column(String(20), default=QAStatus.PENDING.value)
    qa_report: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    generated_by: Mapped[str | None] = mapped_column(String(80))  # agent name / "user"
    model: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class HumanRequest(TimestampMixin, Base):
    """Something only the user can provide/decide. Shown in the Approval Center."""

    __tablename__ = "human_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)  # HumanRequestKind
    status: Mapped[str] = mapped_column(String(20), default=HumanRequestStatus.OPEN.value, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    entity_type: Mapped[str | None] = mapped_column(String(40))  # application|profile|job|outreach
    entity_id: Mapped[int | None] = mapped_column(Integer)
    # where the answer should be stored, e.g. "answer_bank.salary_expectation.DE" or "application:12:q:3"
    answer_target: Mapped[str | None] = mapped_column(String(300))
    answer: Mapped[str | None] = mapped_column(Text)
    remember_answer: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(String(300), index=True)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class BrowserHandoff(TimestampMixin, Base):
    """A live browser page waiting for the user: a CAPTCHA, an emailed code, or (assisted) the final click.

    The worker holds the page open until ``deadline`` and reads ``BrowserHandoffEvent`` rows the user sends from
    Atlas Apply (a pasted code, live-view clicks and keys, show-window, cancel). Atlas Apply never completes the check itself.
    """

    __tablename__ = "browser_handoffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # captcha | code | assisted | check
    # waiting | checking_code | resolved | expired | cancelled | failed
    status: Mapped[str] = mapped_column(String(20), default="waiting", nullable=False, index=True)
    detail: Mapped[str] = mapped_column(String(500), default="")
    code_length: Mapped[int | None] = mapped_column(Integer)
    code_sent_to: Mapped[str | None] = mapped_column(String(200))  # masked, e.g. "a…3@gmail.com"
    code_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    code_error: Mapped[str | None] = mapped_column(String(300))
    window: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # visible window on this machine
    live: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # live view frames available
    submit_clicked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    viewer_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # live view open in Atlas Apply
    deadline: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    outcome: Mapped[str | None] = mapped_column(String(300))


class BrowserHandoffEvent(Base):
    """Input for a waiting ``BrowserHandoff``: code | click | type | key | scroll | show | cancel."""

    __tablename__ = "browser_handoff_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    handoff_id: Mapped[int] = mapped_column(ForeignKey("browser_handoffs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class ApiToken(Base):
    """A bearer token for the "Fill with Atlas Apply" browser extension (only its SHA-256 is stored)."""

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), default="Browser extension")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    prefix: Mapped[str] = mapped_column(String(12), default="")  # first characters, to tell tokens apart
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


# ---------------------------------------------------------------------------
# Orchestration, observability, audit
# ---------------------------------------------------------------------------


class Task(Base):
    """Durable task queue row. See app.orchestrator.queue."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    agent: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(String(20), default=TaskStatus.QUEUED.value, index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # higher runs first
    run_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    timeout_s: Mapped[int] = mapped_column(Integer, default=600, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    worker_id: Mapped[str | None] = mapped_column(String(100))
    # While a task with this key is queued/running, enqueueing the same key is a no-op.
    dedupe_key: Mapped[str | None] = mapped_column(String(300), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(300))  # human readable "Researching Acme GmbH"
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # resumable checkpoint state
    result: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (
        Index("ix_tasks_claim", "status", "run_at", "priority"),
        # At most one *active* task per dedupe key (portable partial unique index: SQLite + PostgreSQL).
        Index(
            "uq_tasks_active_dedupe",
            "dedupe_key",
            unique=True,
            sqlite_where=text("status IN ('queued','running') AND dedupe_key IS NOT NULL"),
            postgresql_where=text("status IN ('queued','running') AND dedupe_key IS NOT NULL"),
        ),
    )


class Schedule(Base):
    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    task_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    description: Mapped[str | None] = mapped_column(String(300))


class AgentEvent(Base):
    """Activity feed: what agents are doing (streamed to the dashboard)."""

    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    agent: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, index=True)
    level: Mapped[str] = mapped_column(String(10), default="info")  # debug|info|success|warn|error
    message: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)


class LLMCall(Base):
    """Cost + token accounting for every Claude request."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    agent: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer)
    purpose: Mapped[str | None] = mapped_column(String(120))
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    web_searches: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    request_id: Mapped[str | None] = mapped_column(String(120))
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str | None] = mapped_column(Text)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(50), nullable=False)  # high_priority_job|approval_ready|recruiter_reply|...
    severity: Mapped[str] = mapped_column(String(20), default=Severity.INFO.value)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="")
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    action_url: Mapped[str | None] = mapped_column(String(300))  # dashboard route, e.g. /approvals?app=12
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    delivered: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # {"telegram": iso, "email": iso}
    dedupe_key: Mapped[str | None] = mapped_column(String(300), index=True)


class AuditLog(Base):
    """Append-only record of security-relevant and externally visible actions."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)  # user:<id> | agent:<name> | system
    action: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64))


class StrategyReport(Base):
    __tablename__ = "strategy_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    period_start: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    summary: Mapped[str] = mapped_column(Text, default="")
    recommendations: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # [{title, detail, action}]
    method: Mapped[str] = mapped_column(String(20), default="deterministic")
    model: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


__all__ = [
    "AgentEvent",
    "Application",
    "AuditLog",
    "Base",
    "CandidateProfile",
    "Company",
    "CompanyResearch",
    "Contact",
    "Correspondence",
    "Document",
    "HumanRequest",
    "BrowserHandoff",
    "BrowserHandoffEvent",
    "ApiToken",
    "IntegrationCredential",
    "Job",
    "LLMCall",
    "MasterCVVersion",
    "Notification",
    "OutreachMessage",
    "ProfileRevision",
    "Schedule",
    "Setting",
    "SourceRun",
    "SponsorRegisterEntry",
    "StrategyReport",
    "Task",
    "User",
    "UserSession",
    "utcnow",
]

# Re-exported for convenience in type hints
_ = (ApplicationStatus, DocumentStatus, QAStatus, OutreachStatus)
