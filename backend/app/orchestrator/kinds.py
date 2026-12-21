"""Canonical task kinds (the orchestration contract between agents). Payload keys in comments."""

# Agent 1 — Job Discovery
DISCOVERY_RUN_ALL = "discovery.run_all"  # {} fan-out over enabled sources + tracked company boards
DISCOVERY_SOURCE = "discovery.source"  # {source: str, options?: {}}
DISCOVERY_COMPANY_BOARD = "discovery.company_board"  # {company_id: int}
INTEL_SPONSOR_REFRESH = "intel.sponsor_registers.refresh"  # {}
INTEL_FX_REFRESH = "intel.fx.refresh"  # {}

# Agent 2 — Qualification
QUALIFY_JOB = "qualify.job"  # {job_id}
JOBS_VERIFY_ACTIVE = "jobs.verify_active"  # {} re-check open status of high-priority jobs
JOBS_VERIFY_ONE = "jobs.verify_one"  # {job_id}

# Agent 3 — Career Matching
MATCH_JOB = "match.job"  # {job_id, force?: bool}
JOBS_REPRIORITIZE = "jobs.reprioritize"  # {} — recompute priorities after a ranking-settings change (no LLM)

# Agent 4 — Company Intelligence
COMPANY_RESEARCH = "company.research"  # {company_id, job_id?: int, force?: bool}

# Agent 5 — Recruiter Discovery
CONTACTS_DISCOVER = "contacts.discover"  # {company_id, job_id?: int}

# Agent 6 — CV Optimisation (+ supporting documents)
CV_TAILOR = "cv.tailor"  # {application_id}
DOCUMENT_GENERATE = "documents.generate"  # {application_id?, job_id?, kind: DocumentKind, instructions?: str}

# Agent 7 — Outreach
OUTREACH_DRAFT = "outreach.draft"  # {contact_id, job_id?: int, kind?: OutreachKind}
OUTREACH_SEND = "outreach.send"  # {outreach_id}  (only status=approved; enforced in handler)

# Agent 8 — Application
APPLICATION_PREPARE = "application.prepare"  # {job_id}
APPLICATION_SUBMIT = "application.submit"  # {application_id} (only status=approved; enforced in handler)

# Agent 9 — Follow-up
FOLLOWUP_CHECK = "followup.check"  # {}
INBOX_SYNC = "inbox.sync"  # {}
CORRESPONDENCE_CLASSIFY = "correspondence.classify"  # {correspondence_id}

# Agent 10 — Quality Assurance
QA_DOCUMENT = "qa.document"  # {document_id}
QA_OUTREACH = "qa.outreach"  # {outreach_id}
QA_APPLICATION = "qa.application"  # {application_id}

# Agent 11 — Career Strategy
STRATEGY_WEEKLY = "strategy.weekly"  # {}

# Orchestrator / platform
PIPELINE_SWEEP = "pipeline.sweep"  # {}
PROFILE_INGEST_CV = "profile.ingest_master_cv"  # {master_cv_version_id}
NOTIFY_DELIVER = "notifications.deliver"  # {notification_id}
NOTIFY_DIGEST = "notifications.digest"  # {}

AGENTS = {
    "discovery": "Job Discovery",
    "qualification": "Job Qualification",
    "matching": "Career Matching",
    "company_intel": "Company Intelligence",
    "recruiter_discovery": "Recruiter Discovery",
    "cv_optimizer": "CV Optimization",
    "outreach": "Outreach",
    "application": "Application",
    "followup": "Follow-up",
    "qa": "Quality Assurance",
    "strategy": "Career Strategy",
    "orchestrator": "Orchestrator",
    "profile": "Profile",
    "notifier": "Notifications",
    "intel": "Market Intelligence",
}
