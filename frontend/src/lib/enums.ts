/**
 * Mirror of backend/app/models/enums.py — keep in sync.
 * Every enum has: the ordered values, a human label, and (where it represents state) a semantic tone.
 * Tones map to reserved status colours; anything that is identity rather than state stays neutral.
 */

export type Tone = "neutral" | "muted" | "accent" | "good" | "warn" | "serious" | "crit";

export interface EnumMeta {
  label: string;
  tone: Tone;
  /** Optional longer explanation for tooltips. */
  hint?: string;
}

type Spec<T extends string> = Record<T, EnumMeta>;

function values<T extends string>(spec: Spec<T>): T[] {
  return Object.keys(spec) as T[];
}

/** Lookup that never throws on values the backend adds before the frontend knows about them. */
export function meta<T extends string>(spec: Spec<T>, value: string | null | undefined): EnumMeta {
  if (!value) return { label: "—", tone: "muted" };
  return (spec as Record<string, EnumMeta>)[value] ?? { label: humanize(value), tone: "neutral" };
}

export function humanize(value: string): string {
  const s = value.replace(/[_.]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export interface Option {
  value: string;
  label: string;
}

export function options<T extends string>(spec: Spec<T>): Option[] {
  return values(spec).map((v) => ({ value: v, label: spec[v].label }));
}

// ---------------------------------------------------------------------------------------------
// Jobs
// ---------------------------------------------------------------------------------------------

export type JobCategory =
  | "relocation_visa"
  | "remote_to_relocation"
  | "remote_pk_eligible"
  | "contractor"
  | "remote_unclear"
  | "local_intl_comp"
  | "not_eligible"
  | "unclassified";

export const JOB_CATEGORY: Spec<JobCategory> = {
  relocation_visa: { label: "Relocation + visa", tone: "neutral", hint: "Relocation with visa sponsorship" },
  remote_to_relocation: { label: "Remote → relocation", tone: "neutral", hint: "Remote first, potential future relocation" },
  remote_pk_eligible: { label: "Intl remote", tone: "neutral", hint: "International remote, open to candidates in Pakistan" },
  contractor: { label: "Intl contractor", tone: "neutral", hint: "International contract / contractor role" },
  remote_unclear: { label: "Remote, scope unclear", tone: "neutral", hint: "Remote, but geographic eligibility is unclear" },
  local_intl_comp: { label: "Local, intl pay", tone: "neutral", hint: "Pakistan-based role with international compensation" },
  not_eligible: { label: "Not eligible", tone: "muted", hint: "Excludes candidates in Pakistan or requires local work rights" },
  unclassified: { label: "Unclassified", tone: "muted", hint: "Not classified yet" },
};
export const JOB_CATEGORIES = values(JOB_CATEGORY);
export const CATEGORY_RANK: Record<JobCategory, number> = {
  relocation_visa: 1,
  remote_to_relocation: 2,
  remote_pk_eligible: 3,
  contractor: 4,
  remote_unclear: 5,
  local_intl_comp: 6,
  not_eligible: 98,
  unclassified: 99,
};

export type RemoteType = "onsite" | "hybrid" | "remote" | "unknown";
export const REMOTE_TYPE: Spec<RemoteType> = {
  onsite: { label: "On-site", tone: "neutral" },
  hybrid: { label: "Hybrid", tone: "neutral" },
  remote: { label: "Remote", tone: "neutral" },
  unknown: { label: "Unknown", tone: "muted" },
};

export type SponsorshipStatus = "confirmed" | "likely" | "possible" | "not_offered" | "unknown";
export const SPONSORSHIP: Spec<SponsorshipStatus> = {
  confirmed: { label: "Sponsorship confirmed", tone: "good", hint: "The posting or employer explicitly offers visa sponsorship" },
  likely: { label: "Sponsorship likely", tone: "accent", hint: "Strong indirect evidence (e.g. licensed sponsor + relocation language) — not stated outright" },
  possible: { label: "Sponsorship possible", tone: "warn", hint: "Weak or ambiguous evidence" },
  not_offered: { label: "No sponsorship", tone: "crit", hint: "The posting says no sponsorship / existing work rights required" },
  unknown: { label: "Sponsorship unknown", tone: "muted", hint: "Nothing in the posting or company data either way" },
};
/** Short labels for dense table cells. */
export const SPONSORSHIP_SHORT: Record<SponsorshipStatus, string> = {
  confirmed: "Confirmed",
  likely: "Likely",
  possible: "Possible",
  not_offered: "Not offered",
  unknown: "Unknown",
};

export type RelocationStatus = "confirmed" | "possible" | "not_offered" | "unknown";
export const RELOCATION: Spec<RelocationStatus> = {
  confirmed: { label: "Relocation support", tone: "good", hint: "Relocation package or support is stated" },
  possible: { label: "Relocation possible", tone: "warn", hint: "Relocation mentioned but not committed" },
  not_offered: { label: "No relocation", tone: "crit" },
  unknown: { label: "Relocation unknown", tone: "muted" },
};
export const RELOCATION_SHORT: Record<RelocationStatus, string> = {
  confirmed: "Supported",
  possible: "Possible",
  not_offered: "Not offered",
  unknown: "Unknown",
};

export type Eligibility = "yes" | "likely" | "unclear" | "no";
export const ELIGIBILITY: Spec<Eligibility> = {
  yes: { label: "Pakistan eligible", tone: "good", hint: "Explicitly open to candidates in Pakistan (worldwide, region incl. PK, or sponsorship)" },
  likely: { label: "Likely eligible", tone: "accent", hint: "Region or wording suggests Pakistan is included" },
  unclear: { label: "Eligibility unclear", tone: "muted", hint: "The posting does not say where candidates may be based" },
  no: { label: "Not eligible", tone: "crit", hint: "Explicit exclusion (e.g. US-only, EU work permit, citizenship, clearance)" },
};
export const ELIGIBILITY_SHORT: Record<Eligibility, string> = {
  yes: "Eligible",
  likely: "Likely",
  unclear: "Unclear",
  no: "Excluded",
};

export type EmploymentType = "full_time" | "part_time" | "contract" | "internship" | "temporary" | "unknown";
export const EMPLOYMENT_TYPE: Spec<EmploymentType> = {
  full_time: { label: "Full-time", tone: "neutral" },
  part_time: { label: "Part-time", tone: "neutral" },
  contract: { label: "Contract", tone: "neutral" },
  internship: { label: "Internship", tone: "neutral" },
  temporary: { label: "Temporary", tone: "neutral" },
  unknown: { label: "Unknown", tone: "muted" },
};

export type Seniority = "intern" | "junior" | "mid" | "senior" | "staff" | "principal" | "lead" | "manager" | "unknown";
export const SENIORITY: Spec<Seniority> = {
  intern: { label: "Intern", tone: "neutral" },
  junior: { label: "Junior", tone: "neutral" },
  mid: { label: "Mid-level", tone: "neutral" },
  senior: { label: "Senior", tone: "neutral" },
  staff: { label: "Staff", tone: "neutral" },
  principal: { label: "Principal", tone: "neutral" },
  lead: { label: "Lead", tone: "neutral" },
  manager: { label: "Manager", tone: "neutral" },
  unknown: { label: "Unspecified", tone: "muted" },
};

export type JobStage =
  | "discovered"
  | "researching"
  | "qualified"
  | "high_priority"
  | "filtered_out"
  | "skipped"
  | "expired"
  | "duplicate";
export const JOB_STAGE: Spec<JobStage> = {
  discovered: { label: "Discovered", tone: "neutral", hint: "Waiting for qualification" },
  researching: { label: "Evaluating", tone: "accent", hint: "Qualification / matching in progress" },
  qualified: { label: "Qualified", tone: "good" },
  high_priority: { label: "High priority", tone: "accent" },
  filtered_out: { label: "Filtered out", tone: "muted", hint: "Rejected by rules (irrelevant, ineligible, scam…)" },
  skipped: { label: "Skipped", tone: "muted", hint: "Dismissed by you" },
  expired: { label: "Expired", tone: "muted", hint: "No longer live" },
  duplicate: { label: "Duplicate", tone: "muted" },
};

export type Recommendation = "apply_now" | "apply" | "consider" | "skip";
export const RECOMMENDATION: Spec<Recommendation> = {
  apply_now: { label: "Apply now", tone: "good" },
  apply: { label: "Apply", tone: "good" },
  consider: { label: "Consider", tone: "warn" },
  skip: { label: "Skip", tone: "muted" },
};

export type RiskLevel = "low" | "medium" | "high";
export const RISK_LEVEL: Spec<RiskLevel> = {
  low: { label: "Low risk", tone: "neutral" },
  medium: { label: "Medium risk", tone: "warn" },
  high: { label: "High risk", tone: "crit" },
};

// ---------------------------------------------------------------------------------------------
// Applications
// ---------------------------------------------------------------------------------------------

export type ApplicationStatus =
  | "drafting"
  | "needs_review"
  | "approved"
  | "submitting"
  | "needs_human"
  | "submitted"
  | "follow_up_due"
  | "recruiter_response"
  | "interview"
  | "technical_assessment"
  | "final_interview"
  | "offer"
  | "rejected"
  | "withdrawn"
  | "closed"
  | "paused"
  | "discarded"
  | "failed";

export const APPLICATION_STATUS: Spec<ApplicationStatus> = {
  drafting: { label: "Preparing", tone: "accent", hint: "Agents are tailoring documents and answers" },
  needs_review: { label: "Needs review", tone: "warn", hint: "Ready — waiting for your approval" },
  approved: { label: "Approved", tone: "accent", hint: "Queued for the application agent" },
  submitting: { label: "Submitting", tone: "accent" },
  needs_human: { label: "Needs your action", tone: "serious", hint: "Paused: CAPTCHA, MFA, missing info or a legal declaration" },
  submitted: { label: "Submitted", tone: "good", hint: "Confirmed with evidence" },
  follow_up_due: { label: "Follow-up due", tone: "warn" },
  recruiter_response: { label: "Recruiter replied", tone: "good" },
  interview: { label: "Interview", tone: "good" },
  technical_assessment: { label: "Assessment", tone: "good" },
  final_interview: { label: "Final interview", tone: "good" },
  offer: { label: "Offer", tone: "good" },
  rejected: { label: "Rejected", tone: "muted" },
  withdrawn: { label: "Withdrawn", tone: "muted" },
  closed: { label: "Closed", tone: "muted" },
  paused: { label: "Paused", tone: "neutral" },
  discarded: { label: "Discarded", tone: "muted" },
  failed: { label: "Failed", tone: "crit", hint: "Submission failed — see the last error" },
};
export const APPLICATION_STATUSES = values(APPLICATION_STATUS);
/** Statuses the user may set manually (post-submission outcomes). */
export const MANUAL_APPLICATION_STATUSES: ApplicationStatus[] = [
  "recruiter_response",
  "interview",
  "technical_assessment",
  "final_interview",
  "offer",
  "rejected",
  "withdrawn",
  "closed",
];
export const POST_SUBMISSION_STATUSES: ApplicationStatus[] = [
  "submitted",
  "follow_up_due",
  "recruiter_response",
  "interview",
  "technical_assessment",
  "final_interview",
  "offer",
  "rejected",
  "withdrawn",
  "closed",
];

export type SubmissionMethod =
  | "greenhouse"
  | "lever"
  | "ashby"
  | "workable"
  | "smartrecruiters"
  | "workday"
  | "generic_form"
  | "email"
  | "manual";
export const SUBMISSION_METHOD: Spec<SubmissionMethod> = {
  greenhouse: { label: "Greenhouse", tone: "neutral" },
  lever: { label: "Lever", tone: "neutral" },
  ashby: { label: "Ashby", tone: "neutral" },
  workable: { label: "Workable", tone: "neutral" },
  smartrecruiters: { label: "SmartRecruiters", tone: "neutral" },
  workday: { label: "Workday", tone: "neutral" },
  generic_form: { label: "Web form", tone: "neutral" },
  email: { label: "Email", tone: "neutral" },
  manual: { label: "Manual", tone: "neutral", hint: "Atlas Apply can't submit this one — apply via the link and record it" },
};

// ---------------------------------------------------------------------------------------------
// Contacts & outreach
// ---------------------------------------------------------------------------------------------

export type ContactRole =
  | "founder"
  | "cto"
  | "vp_engineering"
  | "engineering_manager"
  | "ai_lead"
  | "technical_recruiter"
  | "talent_acquisition"
  | "hiring_manager"
  | "engineer"
  | "other";
export const CONTACT_ROLE: Spec<ContactRole> = {
  founder: { label: "Founder", tone: "neutral" },
  cto: { label: "CTO", tone: "neutral" },
  vp_engineering: { label: "VP Engineering", tone: "neutral" },
  engineering_manager: { label: "Engineering manager", tone: "neutral" },
  ai_lead: { label: "AI lead", tone: "neutral" },
  technical_recruiter: { label: "Technical recruiter", tone: "neutral" },
  talent_acquisition: { label: "Talent acquisition", tone: "neutral" },
  hiring_manager: { label: "Hiring manager", tone: "neutral" },
  engineer: { label: "Engineer", tone: "neutral" },
  other: { label: "Other", tone: "muted" },
};

export type ContactStatus = "verified_email" | "public_profile" | "inferred_email" | "unavailable";
export const CONTACT_STATUS: Spec<ContactStatus> = {
  verified_email: { label: "Verified email", tone: "good", hint: "Email published by the person or company on a public page" },
  public_profile: { label: "Public profile", tone: "accent", hint: "Public professional profile only — reach out manually" },
  inferred_email: { label: "Inferred email · unverified", tone: "warn", hint: "Pattern-inferred address. Never sent automatically." },
  unavailable: { label: "No contact route", tone: "muted" },
};

export type CRMStage =
  | "discovered"
  | "researched"
  | "outreach_drafted"
  | "outreach_approved"
  | "outreach_sent"
  | "response_received"
  | "follow_up_due"
  | "conversation_active"
  | "referral_offered"
  | "opportunity_received"
  | "closed"
  | "do_not_contact";
export const CRM_STAGE: Spec<CRMStage> = {
  discovered: { label: "Discovered", tone: "neutral" },
  researched: { label: "Researched", tone: "neutral" },
  outreach_drafted: { label: "Draft ready", tone: "warn" },
  outreach_approved: { label: "Approved", tone: "accent" },
  outreach_sent: { label: "Contacted", tone: "accent" },
  response_received: { label: "Replied", tone: "good" },
  follow_up_due: { label: "Follow-up due", tone: "warn" },
  conversation_active: { label: "In conversation", tone: "good" },
  referral_offered: { label: "Referral offered", tone: "good" },
  opportunity_received: { label: "Opportunity", tone: "good" },
  closed: { label: "Closed", tone: "muted" },
  do_not_contact: { label: "Do not contact", tone: "crit" },
};
export const CRM_STAGES = values(CRM_STAGE);

export type OutreachStatus = "needs_review" | "approved" | "sending" | "sent" | "failed" | "rejected" | "cancelled";
export const OUTREACH_STATUS: Spec<OutreachStatus> = {
  needs_review: { label: "Needs review", tone: "warn" },
  approved: { label: "Approved", tone: "accent" },
  sending: { label: "Sending", tone: "accent" },
  sent: { label: "Sent", tone: "good" },
  failed: { label: "Failed", tone: "crit" },
  rejected: { label: "Rejected", tone: "muted" },
  cancelled: { label: "Cancelled", tone: "muted" },
};

export type OutreachKind = "initial" | "follow_up" | "referral_request" | "application_follow_up" | "reply" | "thank_you";
export const OUTREACH_KIND: Spec<OutreachKind> = {
  initial: { label: "Introduction", tone: "neutral" },
  follow_up: { label: "Follow-up", tone: "neutral" },
  referral_request: { label: "Referral request", tone: "neutral" },
  application_follow_up: { label: "Application follow-up", tone: "neutral" },
  reply: { label: "Reply", tone: "neutral" },
  thank_you: { label: "Thank-you note", tone: "neutral" },
};

export type Channel = "email" | "linkedin" | "other";
export const CHANNEL: Spec<Channel> = {
  email: { label: "Email", tone: "neutral" },
  linkedin: { label: "LinkedIn", tone: "neutral", hint: "Drafted only — you send it manually" },
  other: { label: "Other", tone: "neutral" },
};

// ---------------------------------------------------------------------------------------------
// Documents & QA
// ---------------------------------------------------------------------------------------------

export type DocumentKind =
  | "master_cv"
  | "tailored_cv"
  | "cover_letter"
  | "motivation_letter"
  | "technical_intro"
  | "questionnaire"
  | "bio"
  | "salary_response"
  | "other";
export const DOCUMENT_KIND: Spec<DocumentKind> = {
  master_cv: { label: "Master CV", tone: "neutral" },
  tailored_cv: { label: "Tailored CV", tone: "neutral" },
  cover_letter: { label: "Cover letter", tone: "neutral" },
  motivation_letter: { label: "Motivation letter", tone: "neutral" },
  technical_intro: { label: "Technical intro", tone: "neutral" },
  questionnaire: { label: "Questionnaire", tone: "neutral" },
  bio: { label: "Bio", tone: "neutral" },
  salary_response: { label: "Salary response", tone: "neutral" },
  other: { label: "Other", tone: "neutral" },
};

export type DocumentStatus = "draft" | "approved" | "rejected" | "superseded";
export const DOCUMENT_STATUS: Spec<DocumentStatus> = {
  draft: { label: "Draft", tone: "neutral" },
  approved: { label: "Approved", tone: "good" },
  rejected: { label: "Rejected", tone: "muted" },
  superseded: { label: "Superseded", tone: "muted" },
};

export type QAStatus = "pending" | "passed" | "warnings" | "failed";
export const QA_STATUS: Spec<QAStatus> = {
  pending: { label: "QA pending", tone: "neutral" },
  passed: { label: "QA passed", tone: "good" },
  warnings: { label: "QA warnings", tone: "warn" },
  failed: { label: "QA failed", tone: "crit" },
};

// ---------------------------------------------------------------------------------------------
// Orchestration, notifications, requests, correspondence
// ---------------------------------------------------------------------------------------------

export type TaskStatus = "queued" | "running" | "succeeded" | "dead" | "cancelled";
export const TASK_STATUS: Spec<TaskStatus> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "accent" },
  succeeded: { label: "Succeeded", tone: "good" },
  dead: { label: "Failed", tone: "crit", hint: "Exhausted retries or a non-retryable error" },
  cancelled: { label: "Cancelled", tone: "muted" },
};

export type Severity = "info" | "important" | "urgent";
export const SEVERITY: Spec<Severity> = {
  info: { label: "Info", tone: "neutral" },
  important: { label: "Important", tone: "warn" },
  urgent: { label: "Urgent", tone: "crit" },
};

export type HumanRequestKind = "question" | "verification" | "declaration" | "decision" | "confirm_fact";
export const HUMAN_REQUEST_KIND: Spec<HumanRequestKind> = {
  question: { label: "Missing information", tone: "accent" },
  verification: { label: "Verification needed", tone: "serious", hint: "CAPTCHA, MFA or email verification on a portal" },
  declaration: { label: "Legal declaration", tone: "warn", hint: "A legally significant statement Atlas Apply must not answer for you" },
  decision: { label: "Decision", tone: "accent" },
  confirm_fact: { label: "Confirm a fact", tone: "warn", hint: "A profile inconsistency that needs your confirmation" },
};

export type HumanRequestStatus = "open" | "answered" | "dismissed";
export const HUMAN_REQUEST_STATUS: Spec<HumanRequestStatus> = {
  open: { label: "Open", tone: "warn" },
  answered: { label: "Answered", tone: "good" },
  dismissed: { label: "Dismissed", tone: "muted" },
};

export type CorrespondenceClass =
  | "interview_invite"
  | "assessment"
  | "offer"
  | "rejection"
  | "recruiter_reply"
  | "referral"
  | "application_ack"
  | "scheduling"
  | "other"
  | "unclassified";
export const CORRESPONDENCE_CLASS: Spec<CorrespondenceClass> = {
  interview_invite: { label: "Interview invite", tone: "good" },
  assessment: { label: "Assessment", tone: "good" },
  offer: { label: "Offer", tone: "good" },
  rejection: { label: "Rejection", tone: "muted" },
  recruiter_reply: { label: "Recruiter reply", tone: "good" },
  referral: { label: "Referral", tone: "good" },
  application_ack: { label: "Acknowledgement", tone: "neutral" },
  scheduling: { label: "Scheduling", tone: "accent" },
  other: { label: "Other", tone: "neutral" },
  unclassified: { label: "Unclassified", tone: "muted" },
};

export type EventLevel = "debug" | "info" | "success" | "warn" | "error";
export const EVENT_LEVEL: Spec<EventLevel> = {
  debug: { label: "Debug", tone: "muted" },
  info: { label: "Info", tone: "neutral" },
  success: { label: "Success", tone: "good" },
  warn: { label: "Warning", tone: "warn" },
  error: { label: "Error", tone: "crit" },
};

export type ResearchStatus = "none" | "queued" | "done" | "failed";
export const RESEARCH_STATUS: Spec<ResearchStatus> = {
  none: { label: "Not researched", tone: "muted" },
  queued: { label: "Researching", tone: "accent" },
  done: { label: "Researched", tone: "good" },
  failed: { label: "Research failed", tone: "crit" },
};

// ---------------------------------------------------------------------------------------------
// Agents (orchestrator/kinds.AGENTS)
// ---------------------------------------------------------------------------------------------

export const AGENTS: Record<string, string> = {
  discovery: "Job Discovery",
  qualification: "Job Qualification",
  matching: "Career Matching",
  company_intel: "Company Intelligence",
  recruiter_discovery: "Recruiter Discovery",
  cv_optimizer: "CV Optimization",
  outreach: "Outreach",
  application: "Application",
  followup: "Follow-up",
  qa: "Quality Assurance",
  strategy: "Career Strategy",
  orchestrator: "Orchestrator",
  profile: "Profile",
  notifier: "Notifications",
  intel: "Market Intelligence",
};
/** The eleven task agents (shown in the status grid, budgets and model settings). */
export const CORE_AGENTS = [
  "discovery",
  "qualification",
  "matching",
  "company_intel",
  "recruiter_discovery",
  "cv_optimizer",
  "outreach",
  "application",
  "followup",
  "qa",
  "strategy",
] as const;

export function agentLabel(agent: string | null | undefined): string {
  if (!agent) return "—";
  return AGENTS[agent] ?? humanize(agent);
}

export const MATCH_DIMENSIONS: Record<string, string> = {
  technical: "Technical skills",
  experience: "Experience",
  seniority: "Seniority",
  projects: "Projects",
  industry: "Industry",
  education: "Education",
  language_location: "Language & location",
  role_fit: "Role fit",
};
export const PRIORITY_DIMENSIONS: Record<string, string> = {
  match: "Match",
  category: "Opportunity category",
  competition: "Lower competition",
  compensation: "Compensation",
  company: "Company quality",
  freshness: "Freshness",
};

/** Estimated applicant competition for an opening (backend/app/intel/competition.py). */
export type CompetitionLevel = "low" | "medium" | "high" | "very_high";
export const COMPETITION: Spec<CompetitionLevel> = {
  low: { label: "Low competition", tone: "good", hint: "Lesser-known employer or narrow audience: fewer applicants per opening" },
  medium: { label: "Medium competition", tone: "neutral", hint: "A known employer or a widely advertised role" },
  high: { label: "High competition", tone: "warn", hint: "Widely known employer, worldwide remote or job-board role: many applicants" },
  very_high: { label: "Very high competition", tone: "serious", hint: "Household-name employer: very large applicant pools" },
};

export const SOURCE_KIND: Record<string, string> = {
  ats: "ATS board",
  aggregator: "Aggregator",
  feed: "Feed",
  email: "Email alerts",
  directory: "Directory",
};
