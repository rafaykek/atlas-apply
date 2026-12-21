/**
 * API types transcribed from docs/API.md (binding contract). Field names are exact.
 * Enum-valued fields are typed as their union but stay assignable from string-producing code paths
 * via `| (string & {})` where the backend may add values ahead of the frontend.
 */
import type {
  ApplicationStatus,
  Channel,
  ContactRole,
  ContactStatus,
  CorrespondenceClass,
  CRMStage,
  DocumentKind,
  DocumentStatus,
  Eligibility,
  EmploymentType,
  EventLevel,
  HumanRequestKind,
  HumanRequestStatus,
  JobCategory,
  JobStage,
  OutreachKind,
  OutreachStatus,
  QAStatus,
  RelocationStatus,
  RemoteType,
  RiskLevel,
  CompetitionLevel,
  Seniority,
  Severity,
  SponsorshipStatus,
  SubmissionMethod,
  TaskStatus,
} from "./enums";

/** An enum-typed string that tolerates values added later on the backend. */
type Open<T extends string> = T | (string & {});

export type ISODate = string;

export interface Paged<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface TaskRef {
  task_id: number;
  /** Set by endpoints for work the user asks for: whether it's already running, or waits (and why, until when). */
  status?: string;
  run_at?: ISODate;
  waiting_reason?: string;
}

export interface Ok {
  ok: boolean;
}

// --- Auth / system --------------------------------------------------------------------------

export interface SetupStatus {
  needs_setup: boolean;
  setup_token_required: boolean;
}

export interface User {
  id: number;
  email: string;
  name: string | null;
  role: "owner" | "viewer";
}

export interface SystemStatus {
  environment: string;
  database: "sqlite" | "postgresql";
  worker: {
    alive: boolean;
    worker_id?: string;
    ts?: ISODate;
    age_seconds?: number;
    running?: { id: number; kind: string; title: string | null }[];
    registered_kinds?: string[];
  };
  queue: { queued: number; running: number; succeeded: number; dead: number; cancelled: number };
  /** Queued tasks deferred on purpose (budget used up, plan limit, Claude busy) that aren't due yet. */
  waiting?: { count: number; for_budget: number; resumes_at: ISODate | null };
  llm_configured: boolean;
  integrations: Record<string, string>;
  submission_dry_run: boolean;
  module_errors: Record<string, string>;
}

// --- Shared --------------------------------------------------------------------------------------

export interface Evidence {
  quote: string;
  source: string;
  url?: string | null;
}

export interface MatchDimension {
  key: string;
  label: string;
  score: number;
  note?: string;
}

export interface MatchExplanation {
  summary?: string;
  main_advantage?: string;
  potential_concern?: string;
  strengths?: string[];
  concerns?: string[];
  matched_skills?: string[];
  missing_skills?: string[];
  dimensions?: MatchDimension[];
  recommendation_text?: string;
  method?: "heuristic" | "llm";
  model?: string;
}

export interface QAIssue {
  severity: "error" | "warning" | "info";
  message: string;
  location?: string;
}

export interface QAReport {
  status?: string;
  issues?: QAIssue[];
  checked_at?: string;
}

export interface Readiness {
  items?: { key: string; label: string; ok: boolean; detail?: string }[];
  ready?: boolean;
}

// --- Overview ----------------------------------------------------------------------------------

export interface OverviewKpis {
  jobs_total: number;
  jobs_new_7d: number;
  high_quality: number;
  relocation: number;
  international_remote: number;
  awaiting_approval: number;
  submitted: number;
  recruiters: number;
  outreach_awaiting_approval: number;
  interviews: number;
  offers: number;
  response_rate: number | null;
  conversion_rate: number | null;
}

export interface Overview {
  kpis: OverviewKpis;
  categories: { category: string; count: number }[];
  funnel: { stage: string; label: string; count: number }[];
  discovery_timeseries: { date: string; discovered: number; relevant: number }[];
  applications_timeseries: { date: string; prepared: number; submitted: number; responses: number }[];
  top_opportunities: JobSummary[];
  upcoming_followups: { type: "application" | "contact"; id: number; title: string; due_at: ISODate }[];
  recent_activity: AgentEvent[];
  agents: AgentStatus[];
  costs: { today_usd: number; month_usd: number; daily_budget_usd: number; monthly_budget_usd: number };
  setup: {
    llm_configured: boolean;
    email_configured: boolean;
    inbox_configured: boolean;
    telegram_configured: boolean;
    open_confirmations: number;
  };
}

// --- Jobs ----------------------------------------------------------------------------------------

export interface JobSummary {
  id: number;
  title: string;
  company_name: string;
  company_id: number | null;
  source: string;
  source_url: string | null;
  apply_url: string | null;
  location_raw: string | null;
  countries: string[];
  remote_type: Open<RemoteType>;
  remote_scope: string | null;
  pakistan_eligible: Open<Eligibility>;
  visa_sponsorship: Open<SponsorshipStatus>;
  relocation: Open<RelocationStatus>;
  category: Open<JobCategory>;
  employment_type: Open<EmploymentType>;
  seniority: Open<Seniority>;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_period: string | null;
  salary_usd_annual_min: number | null;
  salary_usd_annual_max: number | null;
  posted_at: ISODate | null;
  discovered_at: ISODate;
  last_verified_at: ISODate | null;
  is_active: boolean;
  stage: Open<JobStage>;
  stage_reason: string | null;
  heuristic_score: number | null;
  match_score: number | null;
  priority_score: number | null;
  /** Estimated competition, 0-100: higher = fewer applicants per opening. */
  competition_score: number | null;
  competition_level: Open<CompetitionLevel> | null;
  recommendation: string | null;
  scam_risk: Open<RiskLevel>;
  llm_evaluated: boolean;
  application_id: number | null;
  application_status: string | null;
  /** Company's official sponsor-register matches (UK/NL), if any. */
  sponsor_status: Record<string, SponsorEntry | unknown>;
}

export type RiskFlag = string | { flag: string; detail?: string };

export interface JobDetail extends JobSummary {
  description_text: string;
  department: string | null;
  locations: { city?: string; region?: string; country?: string; country_code?: string }[];
  timezone_requirement: string | null;
  eligibility_evidence: Evidence[];
  visa_evidence: Evidence[];
  relocation_evidence: Evidence[];
  category_reason: string | null;
  years_experience_min: number | null;
  years_experience_max: number | null;
  skills_required: string[];
  skills_nice: string[];
  education_requirement: string | null;
  deadline: ISODate | null;
  equity: string | null;
  salary_source: string | null;
  score_breakdown: Record<string, unknown>;
  match_explanation: MatchExplanation;
  risk_flags: RiskFlag[];
  also_seen_on: { source: string; url: string; source_job_id: string; location?: string | null }[];
  duplicate_of_id: number | null;
  notes: string | null;
  user_rating: number | null;
  last_seen_at: ISODate;
  closed_at: ISODate | null;
  scored_at: ISODate | null;
  company: CompanySummary | null;
  contacts: ContactSummary[];
  application: ApplicationSummary | null;
}

export interface JobFacets {
  countries: { code: string; count: number }[];
  sources: { name: string; count: number }[];
  categories: { value: string; count: number }[];
  stages: { value: string; count: number }[];
  seniority: { value: string; count: number }[];
}

export interface JobPatch {
  stage?: "skipped" | "qualified" | "high_priority";
  notes?: string;
  user_rating?: -1 | 0 | 1;
}

// --- Companies ------------------------------------------------------------------------------

export interface SponsorEntry {
  licensed?: boolean;
  routes?: string[];
  rating?: string;
  checked_at?: string;
  [k: string]: unknown;
}

export interface CompanySummary {
  id: number;
  name: string;
  domain: string | null;
  website: string | null;
  careers_url: string | null;
  ats_type: string | null;
  ats_slug: string | null;
  track_jobs: boolean;
  hq_country: string | null;
  size: string | null;
  funding_stage: string | null;
  tags: string[];
  remote_policy: string | null;
  hires_in_pakistan: Open<Eligibility>;
  sponsor_status: Record<string, SponsorEntry | unknown>;
  quality_score: number | null;
  research_status: string;
  last_researched_at: ISODate | null;
  open_jobs: number;
  top_priority: number | null;
  contacts_count: number;
}

export interface Dossier {
  product?: string;
  problems_solved?: string[];
  customers?: string[];
  tech_stack?: string[];
  engineering_direction?: string[];
  recent_developments?: { title: string; detail?: string; url?: string; date?: string }[];
  opportunities?: { observation: string; evidence_url?: string; suggestion: string; relevance: string }[];
  candidate_fit?: string[];
  hiring_signals?: string[];
  risks?: string[];
  outreach_angles?: string[];
}

export interface Research {
  id: number;
  summary: string;
  dossier: Dossier;
  sources: { url: string; title?: string }[];
  method: string;
  model: string | null;
  cost_usd: number;
  created_at: ISODate;
}

export interface CompanyDetail extends CompanySummary {
  description: string | null;
  industries: string[];
  tech_stack: string[];
  office_countries: string[];
  relocation_evidence: Evidence[];
  quality_notes: string | null;
  linkedin_url: string | null;
  github_org: string | null;
  notes: string | null;
  research: Research | null;
  research_history: { id: number; created_at: ISODate; method: string }[];
  jobs: JobSummary[];
  contacts: ContactSummary[];
  outreach: OutreachSummary[];
}

export interface CompanyCreate {
  name?: string;
  website?: string;
  careers_url?: string;
  ats_type?: string;
  ats_slug?: string;
}

// --- Contacts ---------------------------------------------------------------------------------

export interface ContactSummary {
  id: number;
  company_id: number | null;
  company_name: string | null;
  job_id: number | null;
  name: string;
  title: string | null;
  role_category: Open<ContactRole>;
  linkedin_url: string | null;
  profile_url: string | null;
  email: string | null;
  contact_status: Open<ContactStatus>;
  crm_stage: Open<CRMStage>;
  do_not_contact: boolean;
  last_contacted_at: ISODate | null;
  next_follow_up_at: ISODate | null;
  confidence: number | null;
}

export interface ContactDetail extends ContactSummary {
  relevance: string | null;
  outreach_strategy: string | null;
  sources: { url: string; quote?: string }[];
  email_source: string | null;
  related_job_ids: number[];
  notes: string | null;
  outreach: OutreachSummary[];
  correspondence: Correspondence[];
}

export interface ContactBoard {
  columns: { stage: string; label: string; items: ContactSummary[] }[];
}

export interface ContactPatch {
  crm_stage?: string;
  do_not_contact?: boolean;
  notes?: string;
  email?: string;
  title?: string;
}

export interface ContactCreate {
  company_id: number;
  name: string;
  title?: string;
  role_category?: string;
  linkedin_url?: string;
  email?: string;
  notes?: string;
}

// --- Applications -----------------------------------------------------------------------------

export interface ApplicationSummary {
  id: number;
  job_id: number;
  company_id: number | null;
  company_name: string;
  job_title: string;
  location: string | null;
  category: Open<JobCategory>;
  priority_score: number | null;
  match_score: number | null;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_period: string | null;
  salary_usd_annual_min: number | null;
  salary_usd_annual_max: number | null;
  status: Open<ApplicationStatus>;
  status_reason: string | null;
  method: Open<SubmissionMethod>;
  apply_url: string | null;
  unresolved_count: number;
  qa_status: Open<QAStatus>;
  prepared_at: ISODate | null;
  approved_at: ISODate | null;
  submitted_at: ISODate | null;
  last_contact_at: ISODate | null;
  next_follow_up_at: ISODate | null;
  follow_up_count: number;
  created_at: ISODate;
  updated_at: ISODate;
}

export type AnswerSource = "profile" | "answer_bank" | "llm" | "document" | "user" | "default";

export interface PreparedAnswer {
  id: string;
  label: string;
  type: string;
  required: boolean;
  options: string[];
  description: string | null;
  kind: "standard" | "custom" | "eeo" | "document" | "consent" | (string & {});
  standard_key: string | null;
  answer: string | string[] | null;
  answer_source: AnswerSource | (string & {}) | null;
  provenance: string | null;
  confidence: number | null;
  needs_user_input: boolean;
  sensitive: boolean;
  note: string | null;
  answer_key?: string | null;
}

export interface SubmissionEvidence {
  type?: string;
  text?: string;
  url?: string;
  screenshot_url?: string;
  detected_at?: string;
}

/** A page screenshot from a submission attempt (form filled, after the click, confirmation…). */
export interface EvidenceScreenshot {
  name: string;
  label: string;
  captured_at: ISODate | null;
  url: string;
}

export interface TimelineItem {
  ts: ISODate;
  kind: string;
  title: string;
  detail?: string;
}

/** Background work on an application: its queued/running tasks, or the last one when preparing stopped. */
export interface ApplicationTask {
  id: number;
  kind: string;
  title?: string;
  status: "queued" | "running" | "dead" | "cancelled" | "succeeded" | string;
  run_at?: ISODate;
  started_at?: ISODate;
  finished_at?: ISODate;
  attempts: number;
  max_attempts: number;
  waiting_reason?: string;
  error?: string;
}

export interface ApplicationDetail extends ApplicationSummary {
  tasks: ApplicationTask[];
  questions: PreparedAnswer[];
  readiness: Readiness;
  qa_report: QAReport;
  submission_evidence: SubmissionEvidence;
  screenshots: EvidenceScreenshot[];
  submission_attempts: number;
  last_error: string | null;
  notes: string | null;
  outcome_notes: string | null;
  cv_document: DocumentSummary | null;
  cover_letter_document: DocumentSummary | null;
  other_documents: DocumentSummary[];
  job: JobDetail;
  contacts: ContactSummary[];
  outreach: OutreachSummary[];
  correspondence: Correspondence[];
  timeline: TimelineItem[];
  /** A browser page waiting for you right now (CAPTCHA, emailed code, or your final click), if any. */
  handoff: Handoff | null;
}

/** A portal check handed to the user: Atlas Apply keeps the page open and never completes the check itself. */
export interface Handoff {
  id: number;
  application_id: number;
  company_name: string | null;
  job_title: string | null;
  kind: "captcha" | "code" | "assisted" | "check" | string;
  status: "waiting" | "checking_code" | "resolved" | "expired" | "cancelled" | "failed" | string;
  detail: string;
  code_length: number | null;
  code_sent_to: string | null;
  code_attempts: number;
  code_error: string | null;
  /** a visible browser window is open on the machine running Atlas Apply */
  window: boolean;
  live: boolean;
  submit_clicked: boolean;
  deadline: ISODate;
  seconds_left: number;
  created_at: ISODate;
  resolved_at: ISODate | null;
  outcome: string | null;
  frame_url: string;
}

export type HandoffInput =
  | { kind: "click"; x: number; y: number }
  | { kind: "type"; text: string }
  | { kind: "key"; key: string }
  | { kind: "scroll"; dy: number; x?: number; y?: number };

export interface ApplicationBoard {
  columns: { status: string; label: string; items: ApplicationSummary[] }[];
}

export interface ApplicationPatch {
  status?: string;
  notes?: string;
  outcome_notes?: string;
  answers?: { id: string; answer: string | string[] }[];
}

export type RegenerateWhat = "cv" | "cover_letter" | "answers" | "all";

// --- Approvals ----------------------------------------------------------------------------------

export interface ApprovalApplication extends ApplicationSummary {
  job: {
    title: string;
    company_name: string;
    location_raw: string | null;
    countries: string[];
    remote_type: Open<RemoteType>;
    category: Open<JobCategory>;
    visa_sponsorship: Open<SponsorshipStatus>;
    relocation: Open<RelocationStatus>;
    pakistan_eligible: Open<Eligibility>;
    apply_url: string | null;
    source_url: string | null;
    posted_at: ISODate | null;
    match_summary: string | null;
    main_advantage: string | null;
    potential_concern: string | null;
  };
  cv_document: DocumentSummary | null;
  cover_letter_document: DocumentSummary | null;
  unresolved_questions: PreparedAnswer[];
  questions_count: number;
  contacts: ContactSummary[];
  outreach: OutreachSummary[];
  readiness: Readiness;
}

export interface HumanRequest {
  id: number;
  kind: Open<HumanRequestKind>;
  status: Open<HumanRequestStatus>;
  title: string;
  prompt: string;
  options: string[];
  entity_type: string | null;
  entity_id: number | null;
  answer: string | null;
  created_at: ISODate;
}

export interface Approvals {
  applications: ApprovalApplication[];
  outreach: OutreachDetail[];
  human_requests: HumanRequest[];
  counts: { applications: number; outreach: number; human_requests: number; needs_human: number };
}

export type BulkAction = "approve" | "reject" | "pause";

export interface BulkResult {
  results: { type: "application" | "outreach"; id: number; ok: boolean; status?: string; error?: string }[];
}

// --- Outreach ------------------------------------------------------------------------------------

export interface OutreachSummary {
  id: number;
  contact_id: number | null;
  contact_name: string | null;
  contact_title: string | null;
  company_id: number | null;
  company_name: string | null;
  job_id: number | null;
  job_title: string | null;
  application_id: number | null;
  channel: Open<Channel>;
  kind: Open<OutreachKind>;
  strategy: string | null;
  to_address: string | null;
  subject: string | null;
  status: Open<OutreachStatus>;
  qa_status: Open<QAStatus>;
  approved_at: ISODate | null;
  sent_at: ISODate | null;
  created_at: ISODate;
}

export interface OutreachDetail extends OutreachSummary {
  body: string;
  personalization_evidence: { claim: string; source_url?: string; quote?: string }[];
  qa_report: QAReport;
  error: string | null;
  parent_id: number | null;
  contact: ContactSummary | null;
  contact_status: string | null;
}

// --- Documents -----------------------------------------------------------------------------------

export interface DocumentSummary {
  id: number;
  kind: Open<DocumentKind>;
  title: string;
  status: Open<DocumentStatus>;
  version: number;
  parent_id: number | null;
  application_id: number | null;
  job_id: number | null;
  company_id: number | null;
  master_cv_version_id: number | null;
  qa_status: Open<QAStatus>;
  generated_by: string | null;
  model: string | null;
  created_at: ISODate;
  files: { pdf?: string; docx?: string; md?: string };
}

export interface DocumentChange {
  section?: string;
  item_id?: string;
  change: string;
  reason: string;
}

export interface DocumentDetail extends DocumentSummary {
  content: Record<string, unknown>;
  text: string;
  changes: DocumentChange[];
  qa_report: QAReport;
}

export interface MasterCV {
  id: number;
  version_no: number;
  original_filename: string | null;
  file_sha256: string | null;
  is_current: boolean;
  created_at: ISODate;
  created_by: string;
  notes: string | null;
  structured: Record<string, unknown>;
  file_url: string;
}

export interface MasterCVList {
  current: MasterCV | null;
  versions: MasterCV[];
}

// --- Profile -------------------------------------------------------------------------------------

export interface ProfileLink {
  label: string;
  url: string;
}
export interface Highlight {
  id: string;
  text: string;
  skills: string[];
  metrics: string[];
  source: string;
}
export interface Experience {
  id: string;
  company: string;
  company_aliases: string[];
  title: string;
  location: string;
  start: string;
  end: string | null;
  employment_type: string;
  context: string;
  highlights: Highlight[];
  tech: string[];
  source: string;
}
export interface Education {
  id: string;
  institution: string;
  degree: string;
  location: string;
  start: string;
  end: string;
  gpa: string | null;
  honors: string[];
  highlights: Highlight[];
  source: string;
}
export interface Project {
  id: string;
  name: string;
  context: string;
  url: string | null;
  highlights: Highlight[];
  tech: string[];
  source: string;
}
export interface SkillGroup {
  name: string;
  skills: string[];
}
export interface Certification {
  name: string;
  issuer: string;
  date: string;
  credential_id: string | null;
  url: string | null;
}
export interface CVData {
  basics: {
    name: string;
    headline: string;
    city: string;
    country: string;
    email: string;
    phone: string;
    links: ProfileLink[];
  };
  summary: string;
  skills: SkillGroup[];
  experience: Experience[];
  education: Education[];
  projects: Project[];
  certifications: Certification[];
  section_order: string[];
}
export interface Fact {
  id: string;
  text: string;
  relates_to: string | null;
  tags: string[];
  metrics: string[];
  source: string;
  usable_in_documents: boolean;
}
export interface Confirmation {
  id: string;
  question: string;
  why: string;
  blocking: boolean;
  answer: string | null;
}
export interface ApplicationDefaults {
  citizenships: string[] | null;
  current_country: string;
  current_city: string;
  work_authorizations: string[] | null;
  requires_sponsorship_outside_pakistan: boolean | null;
  willing_to_relocate: boolean | null;
  relocation_countries: string[];
  open_to_remote: boolean;
  notice_period: string | null;
  earliest_start_date: string | null;
  salary_expectation_notes: string | null;
  eeo_default: string;
  pronouns: string | null;
  how_did_you_hear_default: string;
}
export interface AnswerBankEntry {
  key: string;
  question: string;
  answer: string;
  source: string;
  updated_at: string | null;
}
export interface ProfileData {
  cv: CVData;
  facts: Fact[];
  application_defaults: ApplicationDefaults;
  answer_bank: AnswerBankEntry[];
  confirmations: Confirmation[];
  positioning: Record<string, unknown>;
}
export interface Profile {
  version: number;
  data: ProfileData;
  master_cv_version_id: number | null;
  updated_at: ISODate;
}
export interface ProfileRevision {
  id: number;
  version: number;
  changed_by: string;
  reason: string | null;
  created_at: ISODate;
}

// --- Activity & orchestration ----------------------------------------------------------------

export interface AgentEvent {
  id: number;
  ts: ISODate;
  agent: string;
  task_id: number | null;
  level: Open<EventLevel>;
  message: string;
  entity_type: string | null;
  entity_id: number | null;
  data: Record<string, unknown>;
}

export interface ActivityPage {
  items: AgentEvent[];
  last_id: number;
}

export interface TaskOut {
  id: number;
  kind: string;
  agent: string;
  title: string | null;
  status: Open<TaskStatus>;
  priority: number;
  attempts: number;
  max_attempts: number;
  run_at: ISODate;
  created_at: ISODate;
  started_at: ISODate | null;
  finished_at: ISODate | null;
  error: string | null;
  entity_type: string | null;
  entity_id: number | null;
  cost_usd: number;
  result: Record<string, unknown>;
}

export interface AgentStatus {
  agent: string;
  label: string;
  running: number;
  queued: number;
  failed_24h: number;
  succeeded_24h: number;
  last_activity_at: ISODate | null;
  cost_today_usd: number;
  current: { task_id: number; title: string | null; kind: string }[];
}

export interface Schedule {
  name: string;
  task_kind: string;
  interval_seconds: number;
  enabled: boolean;
  last_run_at: ISODate | null;
  next_run_at: ISODate | null;
  description: string | null;
}

// --- Settings ------------------------------------------------------------------------------------

export interface SearchPrefs {
  target_titles: string[];
  search_keywords: string[];
  exclude_title_keywords: string[];
  priority_countries: string[];
  excluded_countries: string[];
  acceptable_seniority: string[];
  max_years_required: number;
  languages: string[];
  max_job_age_days: number;
}
export interface CompensationPrefs {
  min_relocation_salary_usd: number;
  target_relocation_salary_usd: number;
  min_remote_salary_usd: number;
  target_remote_salary_usd: number;
  preferred_currencies: string[];
}
export interface ScoringPrefs {
  match_weights: Record<string, number>;
  priority_weights: Record<string, number>;
  category_values: Record<string, number>;
  llm_eval_min_heuristic: number;
  high_priority_min: number;
  auto_prepare_min: number;
  auto_prepare_min_match: number;
  research_min: number;
  competition_famous_companies: string[];
  competition_well_known_companies: string[];
}
export interface SchedulePrefs {
  discovery_hours: number;
  verify_hours: number;
  followup_check_hours: number;
  status_update_hours: number;
  inbox_sync_minutes: number;
  strategy_days: number;
  sponsor_register_days: number;
  pipeline_sweep_minutes: number;
}
export interface AutomationPrefs {
  auto_qualify: boolean;
  auto_research: boolean;
  auto_prepare_applications: boolean;
  auto_draft_outreach: boolean;
  max_applications_prepared_per_day: number;
  max_auto_prepare_per_company: number;
  max_high_competition_per_day: number;
  max_submissions_per_day: number;
  max_outreach_drafts_per_day: number;
  max_outreach_sends_per_day: number;
  max_contacts_per_company: number;
  max_outreach_per_company_per_30d: number;
  follow_up_business_days: number[];
  max_follow_ups: number;
  submission_mode: "auto" | "assisted";
  /** open the submission browser as a parked window that is raised when a portal check needs you */
  handoff_window: boolean;
  /** how long a page waits for you (CAPTCHA, emailed code, your final click), 1–20 minutes */
  handoff_wait_minutes: number;
  cover_letter_policy: "when_required" | "when_allowed" | "never";
  send_outreach_window_local: [number, number];
}
export interface BudgetPrefs {
  daily_llm_usd: number;
  monthly_llm_usd: number;
  per_agent_daily_usd: Record<string, number>;
  daily_web_searches: number;
  max_llm_jobs_per_day: number;
}
export type Effort = "low" | "medium" | "high" | "xhigh" | "max";
export interface AgentModel {
  model: string;
  effort: Effort;
  max_tokens: number;
}
export interface ModelPrefs {
  agents: Record<string, AgentModel>;
  use_server_fallbacks: boolean;
}
export interface NotificationPrefs {
  in_app: boolean;
  telegram: boolean;
  email: boolean;
  push_min_severity: Severity;
  notify_high_priority_jobs: boolean;
  high_priority_job_min_priority: number;
  daily_digest: boolean;
  quiet_hours_pkt: [number, number] | null;
}
export interface SourcePrefs {
  enabled: Record<string, boolean>;
  options: Record<string, Record<string, unknown>>;
}
export interface Settings {
  search: SearchPrefs;
  compensation: CompensationPrefs;
  scoring: ScoringPrefs;
  schedules: SchedulePrefs;
  automation: AutomationPrefs;
  budgets: BudgetPrefs;
  models: ModelPrefs;
  notifications: NotificationPrefs;
  sources: SourcePrefs;
}
export type SettingsSection = keyof Settings;

export interface ModelChoice {
  id: string;
  label: string;
  note: string;
}

export interface IntegrationField {
  key: string;
  label: string;
  secret: boolean;
  required: boolean;
  value: string | null;
  placeholder?: string;
}

export type IntegrationProvider = "anthropic" | "smtp" | "imap" | "telegram" | "hunter";

export interface Integration {
  provider: IntegrationProvider | (string & {});
  label: string;
  description: string;
  configured: boolean;
  source: "env" | "dashboard" | "ant_profile" | "claude_code" | null;
  enabled: boolean;
  status: string;
  last_checked_at: ISODate | null;
  last_error: string | null;
  required_for: string[];
  fields: IntegrationField[];
  docs_url: string | null;
}

// --- Notifications -----------------------------------------------------------------------------

export interface Notification {
  id: number;
  ts: ISODate;
  kind: string;
  severity: Open<Severity>;
  title: string;
  body: string;
  entity_type: string | null;
  entity_id: number | null;
  action_url: string | null;
  read_at: ISODate | null;
}

export interface NotificationList {
  items: Notification[];
  unread: number;
}

// --- Misc --------------------------------------------------------------------------------------

export interface SourceRun {
  id: number;
  source: string;
  target: string | null;
  status: string;
  started_at: ISODate;
  finished_at: ISODate | null;
  fetched: number;
  new: number;
  updated: number;
  relevant: number;
  errors: unknown[];
}

export interface SourceInfo {
  name: string;
  label: string;
  kind: "ats" | "aggregator" | "feed" | "email" | "directory" | (string & {});
  enabled: boolean;
  description: string;
  requires: string | null;
  compliance_note: string | null;
  last_run: SourceRun | null;
  jobs_total: number;
  jobs_relevant: number;
}

export interface Costs {
  by_day: { date: string; usd: number }[];
  by_agent: { agent: string; usd: number; calls: number }[];
  by_model: { model: string; usd: number; input_tokens: number; output_tokens: number }[];
  today_usd: number;
  month_usd: number;
  budgets: BudgetPrefs;
}

export interface AuditEntry {
  id: number;
  ts: ISODate;
  actor: string;
  action: string;
  entity_type: string | null;
  entity_id: number | null;
  details: Record<string, unknown>;
  ip: string | null;
}

export interface StrategyReport {
  id: number;
  period_start: ISODate;
  period_end: ISODate;
  metrics: Record<string, unknown>;
  summary: string;
  recommendations: { title: string; detail: string; action?: string }[];
  method: string;
  model: string | null;
  created_at: ISODate;
}

export interface Correspondence {
  id: number;
  direction: "inbound" | "outbound" | (string & {});
  channel: string;
  contact_id: number | null;
  company_id: number | null;
  application_id: number | null;
  from_address: string | null;
  to_address: string | null;
  subject: string | null;
  body_text: string;
  occurred_at: ISODate;
  classification: Open<CorrespondenceClass>;
  summary: string | null;
  requires_attention: boolean;
}

// --- Browser extension ---------------------------------------------------------------------------

export interface ExtensionToken {
  id: number;
  name: string;
  prefix: string;
  created_at: ISODate;
  last_used_at: ISODate | null;
  revoked_at: ISODate | null;
}
export interface ExtensionTokenCreated extends ExtensionToken {
  /** shown once */
  token: string;
}
