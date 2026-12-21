"""Enumerations shared by models, API schemas, agents and the frontend.

Values are stored as plain strings (portable across SQLite / PostgreSQL).
The frontend mirrors these in ``frontend/src/lib/enums.ts`` — keep them in sync.
"""

from __future__ import annotations

from enum import StrEnum


class JobCategory(StrEnum):
    """Opportunity classification (brief §1). Ordered by career priority."""

    RELOCATION_VISA = "relocation_visa"  # 1. Relocation + visa sponsorship
    REMOTE_TO_RELOCATION = "remote_to_relocation"  # 2. Remote initially + potential future relocation
    REMOTE_PK_ELIGIBLE = "remote_pk_eligible"  # 3. International remote, Pakistan eligible
    CONTRACTOR = "contractor"  # 4. International contractor opportunity
    REMOTE_UNCLEAR = "remote_unclear"  # 5. Remote but geographic eligibility unclear
    LOCAL_INTL_COMP = "local_intl_comp"  # 6. Local (Pakistan) opportunity with international compensation
    NOT_ELIGIBLE = "not_eligible"  # Explicitly excludes candidates in Pakistan / requires local work rights
    UNCLASSIFIED = "unclassified"


CATEGORY_RANK = {
    JobCategory.RELOCATION_VISA: 1,
    JobCategory.REMOTE_TO_RELOCATION: 2,
    JobCategory.REMOTE_PK_ELIGIBLE: 3,
    JobCategory.CONTRACTOR: 4,
    JobCategory.REMOTE_UNCLEAR: 5,
    JobCategory.LOCAL_INTL_COMP: 6,
    JobCategory.NOT_ELIGIBLE: 98,
    JobCategory.UNCLASSIFIED: 99,
}


class RemoteType(StrEnum):
    ONSITE = "onsite"
    HYBRID = "hybrid"
    REMOTE = "remote"
    UNKNOWN = "unknown"


class SponsorshipStatus(StrEnum):
    CONFIRMED = "confirmed"  # the posting / employer explicitly states visa sponsorship is offered
    LIKELY = "likely"  # strong indirect evidence (e.g. licensed sponsor register + relocation language)
    POSSIBLE = "possible"  # weak / ambiguous evidence ("relocation may be possible")
    NOT_OFFERED = "not_offered"  # posting explicitly says no sponsorship / must already have work rights
    UNKNOWN = "unknown"


class RelocationStatus(StrEnum):
    CONFIRMED = "confirmed"
    POSSIBLE = "possible"
    NOT_OFFERED = "not_offered"
    UNKNOWN = "unknown"


class Eligibility(StrEnum):
    """Can a candidate living in Pakistan be hired for this role as described?"""

    YES = "yes"  # explicit: worldwide / Pakistan / region clearly including Pakistan, or sponsorship offered
    LIKELY = "likely"
    UNCLEAR = "unclear"
    NO = "no"  # explicit exclusion (US-only remote, must have EU work permit, citizenship, clearance ...)


class EmploymentType(StrEnum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    INTERNSHIP = "internship"
    TEMPORARY = "temporary"
    UNKNOWN = "unknown"


class Seniority(StrEnum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF = "staff"
    PRINCIPAL = "principal"
    LEAD = "lead"
    MANAGER = "manager"
    UNKNOWN = "unknown"


class JobStage(StrEnum):
    """Discovery-side pipeline stage of a job (application lifecycle lives on Application)."""

    DISCOVERED = "discovered"
    RESEARCHING = "researching"  # qualification / matching in progress
    QUALIFIED = "qualified"
    HIGH_PRIORITY = "high_priority"
    FILTERED_OUT = "filtered_out"  # rejected by rules (irrelevant title, ineligible, scam ...)
    SKIPPED = "skipped"  # user dismissed
    EXPIRED = "expired"  # no longer live
    DUPLICATE = "duplicate"


class Recommendation(StrEnum):
    APPLY_NOW = "apply_now"
    APPLY = "apply"
    CONSIDER = "consider"
    SKIP = "skip"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ApplicationStatus(StrEnum):
    DRAFTING = "drafting"  # agents preparing documents / answers
    NEEDS_REVIEW = "needs_review"  # ready, awaiting the user's approval (Approval Center)
    APPROVED = "approved"  # user authorised submission; queued for the application agent
    SUBMITTING = "submitting"
    NEEDS_HUMAN = "needs_human"  # paused: CAPTCHA / MFA / missing info / legal declaration
    SUBMITTED = "submitted"  # submission confirmed with evidence
    FOLLOW_UP_DUE = "follow_up_due"
    RECRUITER_RESPONSE = "recruiter_response"
    INTERVIEW = "interview"
    TECHNICAL_ASSESSMENT = "technical_assessment"
    FINAL_INTERVIEW = "final_interview"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    CLOSED = "closed"
    PAUSED = "paused"
    DISCARDED = "discarded"  # user rejected the prepared draft
    FAILED = "failed"  # submission failed permanently (see last_error)


# Statuses from which the follow-up agent may act
ACTIVE_APPLICATION_STATUSES = {
    ApplicationStatus.SUBMITTED,
    ApplicationStatus.FOLLOW_UP_DUE,
    ApplicationStatus.RECRUITER_RESPONSE,
    ApplicationStatus.INTERVIEW,
    ApplicationStatus.TECHNICAL_ASSESSMENT,
    ApplicationStatus.FINAL_INTERVIEW,
}


class SubmissionMethod(StrEnum):
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    WORKABLE = "workable"
    SMARTRECRUITERS = "smartrecruiters"
    WORKDAY = "workday"
    GENERIC_FORM = "generic_form"
    EMAIL = "email"
    MANUAL = "manual"  # the platform cannot submit; user applies via link and records it


class ContactRole(StrEnum):
    FOUNDER = "founder"
    CTO = "cto"
    VP_ENGINEERING = "vp_engineering"
    ENGINEERING_MANAGER = "engineering_manager"
    AI_LEAD = "ai_lead"
    TECHNICAL_RECRUITER = "technical_recruiter"
    TALENT_ACQUISITION = "talent_acquisition"
    HIRING_MANAGER = "hiring_manager"
    ENGINEER = "engineer"
    OTHER = "other"


class ContactStatus(StrEnum):
    """How reachable / verified the contact is (brief §5)."""

    VERIFIED_EMAIL = "verified_email"  # email published by the person/company on a public page
    PUBLIC_PROFILE = "public_profile"  # public professional profile only (e.g. LinkedIn URL)
    INFERRED_EMAIL = "inferred_email"  # pattern-inferred email — NOT verified, never sent automatically
    UNAVAILABLE = "unavailable"


class CRMStage(StrEnum):
    DISCOVERED = "discovered"
    RESEARCHED = "researched"
    OUTREACH_DRAFTED = "outreach_drafted"
    OUTREACH_APPROVED = "outreach_approved"
    OUTREACH_SENT = "outreach_sent"
    RESPONSE_RECEIVED = "response_received"
    FOLLOW_UP_DUE = "follow_up_due"
    CONVERSATION_ACTIVE = "conversation_active"
    REFERRAL_OFFERED = "referral_offered"
    OPPORTUNITY_RECEIVED = "opportunity_received"
    CLOSED = "closed"
    DO_NOT_CONTACT = "do_not_contact"


class OutreachStatus(StrEnum):
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class OutreachKind(StrEnum):
    INITIAL = "initial"
    FOLLOW_UP = "follow_up"
    REFERRAL_REQUEST = "referral_request"
    APPLICATION_FOLLOW_UP = "application_follow_up"
    REPLY = "reply"
    THANK_YOU = "thank_you"


class Channel(StrEnum):
    EMAIL = "email"
    LINKEDIN = "linkedin"  # drafted only; the user sends it manually (no LinkedIn automation)
    OTHER = "other"


class DocumentKind(StrEnum):
    MASTER_CV = "master_cv"
    TAILORED_CV = "tailored_cv"
    COVER_LETTER = "cover_letter"
    MOTIVATION_LETTER = "motivation_letter"
    TECHNICAL_INTRO = "technical_intro"
    QUESTIONNAIRE = "questionnaire"
    BIO = "bio"
    SALARY_RESPONSE = "salary_response"
    OTHER = "other"


class DocumentStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class QAStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    WARNINGS = "warnings"
    FAILED = "failed"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    DEAD = "dead"  # exhausted retries / non-retryable error
    CANCELLED = "cancelled"


class Severity(StrEnum):
    INFO = "info"
    IMPORTANT = "important"
    URGENT = "urgent"


class HumanRequestKind(StrEnum):
    QUESTION = "question"  # information missing from the profile (e.g. salary expectation for a country)
    VERIFICATION = "verification"  # CAPTCHA / MFA / email verification on a portal
    DECLARATION = "declaration"  # legally significant statement the agent must not answer
    DECISION = "decision"  # offer / strategic decision
    CONFIRM_FACT = "confirm_fact"  # profile inconsistency that needs confirmation


class HumanRequestStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    DISMISSED = "dismissed"


class CorrespondenceClass(StrEnum):
    INTERVIEW_INVITE = "interview_invite"
    ASSESSMENT = "assessment"
    OFFER = "offer"
    REJECTION = "rejection"
    RECRUITER_REPLY = "recruiter_reply"
    REFERRAL = "referral"
    APPLICATION_ACK = "application_ack"  # automated "we received your application"
    SCHEDULING = "scheduling"
    OTHER = "other"
    UNCLASSIFIED = "unclassified"
