# Atlas Apply API contract (v1)

Binding contract between `backend/app/api/*` and `frontend/`. Field names are exact. Types use
TypeScript notation. Timestamps are ISO-8601 UTC strings. Enum values come from
`backend/app/models/enums.py` (mirrored in `frontend/src/lib/enums.ts`).

**Conventions**
- Auth: HttpOnly cookie `atlas_session`. Every `POST/PUT/PATCH/DELETE` must send header `X-Atlas-CSRF: 1`.
- `401` → not logged in (frontend redirects to /login). `403` → read-only user or missing CSRF header.
- Errors: `{ "detail": string }` (FastAPI validation errors keep FastAPI's shape).
- Paginated lists: `Paged<T> = { items: T[]; total: number; page: number; page_size: number }` with query
  `page` (1-based) and `page_size` (≤200, default 50).
- Multi-value filters are comma-separated (`category=relocation_visa,remote_pk_eligible`).
- "Enqueue" endpoints return `TaskRef = { task_id: number; status?: string; run_at?: string; waiting_reason?: string }`; progress appears in Agent Activity. Endpoints for work the user asks for (prepare-application, regenerate) fill the optional members: `status` (`running` means the request could not be merged into the task already running), and when the task will wait, `waiting_reason` (e.g. `"daily LLM budget $10.00 reached; application daily budget $5.00 reached"`, every cap in the way) with `run_at`, when it starts. If the same work is already queued (often deferred), the request is merged into that task (its payload wins) instead of being dropped, and it is made due now unless the budget is still used up.
- Money: raw posting values (`salary_min/max/currency/period`) plus normalised `salary_usd_annual_min/max`.

---
## Auth — `app/api/auth.py` (done)
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | /api/auth/setup-status | – | `{needs_setup: boolean, setup_token_required: boolean}` |
| POST | /api/auth/setup | `{email, password, name?, setup_token?}` | `User` (sets cookie) |
| POST | /api/auth/login | `{email, password}` | `User` (sets cookie) |
| POST | /api/auth/logout | – | `{ok: true}` |
| GET | /api/auth/me | – | `User = {id, email, name: string|null, role: "owner"|"viewer"}` |
| POST | /api/auth/change-password | `{current_password, new_password}` | `{ok: true}` |

## System — `app/api/system.py` (done)
- `GET /api/health` → `{status: "ok", ts}` (no auth)
- `GET /api/system/status` → `{environment, database: "sqlite"|"postgresql", worker: {alive: boolean, worker_id?, ts?, age_seconds?, running?: {id, kind, title}[], registered_kinds?: string[]}, queue: {queued, running, succeeded, dead, cancelled}, waiting: {count, for_budget, resumes_at: string|null} (queued tasks deferred on purpose and not yet due), llm_configured: boolean, integrations: Record<string,string>, submission_dry_run: boolean, module_errors: Record<string,string>}`

---
## Overview — `app/api/overview.py`
`GET /api/overview` →
```ts
{
  kpis: { jobs_total: number; jobs_new_7d: number; high_quality: number; relocation: number;
          international_remote: number; awaiting_approval: number; submitted: number; recruiters: number;
          outreach_awaiting_approval: number; interviews: number; offers: number;
          response_rate: number | null;   // responded / submitted (0-1)
          conversion_rate: number | null; // reached interview+ / submitted (0-1)
        };
  categories: { category: string; count: number }[];          // active, non-filtered jobs
  funnel: { stage: string; label: string; count: number }[];  // discovered, qualified, high_priority, prepared, approved, submitted, responded, interview, offer
  discovery_timeseries: { date: string; discovered: number; relevant: number }[];   // last 30 days, YYYY-MM-DD
  applications_timeseries: { date: string; prepared: number; submitted: number; responses: number }[];
  top_opportunities: JobSummary[];       // top 8 active by priority without application
  upcoming_followups: { type: "application" | "contact"; id: number; title: string; due_at: string }[];
  recent_activity: AgentEvent[];         // latest 15
  agents: AgentStatus[];
  costs: { today_usd: number; month_usd: number; daily_budget_usd: number; monthly_budget_usd: number };
  setup: { llm_configured: boolean; email_configured: boolean; inbox_configured: boolean;
           telegram_configured: boolean; open_confirmations: number };
}
```
"high_quality" = active jobs with priority_score ≥ scoring.high_priority_min. "relocation" = categories
relocation_visa + remote_to_relocation. "international_remote" = remote_pk_eligible + contractor.

---
## Jobs — `app/api/jobs.py`
```ts
JobSummary = { id; title; company_name; company_id: number|null; source; source_url: string|null; apply_url: string|null;
  location_raw: string|null; countries: string[]; remote_type; remote_scope: string|null; pakistan_eligible;
  visa_sponsorship; relocation; category; employment_type; seniority;
  salary_min: number|null; salary_max: number|null; salary_currency: string|null; salary_period: string|null;
  salary_usd_annual_min: number|null; salary_usd_annual_max: number|null;
  posted_at: string|null; discovered_at; last_verified_at: string|null; is_active: boolean;
  stage; stage_reason: string|null; heuristic_score: number|null; match_score: number|null; priority_score: number|null;
  competition_score: number|null /* estimate, 0-100, higher = fewer applicants */;
  competition_level: "low"|"medium"|"high"|"very_high"|null /* reasons: score_breakdown.priority.competition_reasons */;
  recommendation: string|null; scam_risk; llm_evaluated: boolean;
  application_id: number|null; application_status: string|null;
  sponsor_status: Record<string, any> /* company's official sponsor-register matches */ }
JobDetail = JobSummary & { description_text; department: string|null; locations: {city?, region?, country?, country_code?}[];
  timezone_requirement: string|null; eligibility_evidence: Evidence[]; visa_evidence: Evidence[]; relocation_evidence: Evidence[];
  category_reason: string|null; years_experience_min: number|null; years_experience_max: number|null;
  skills_required: string[]; skills_nice: string[]; education_requirement: string|null; deadline: string|null;
  equity: string|null; salary_source: string|null; score_breakdown: Record<string, any>; match_explanation: MatchExplanation;
  risk_flags: string[] | {flag: string, detail?: string}[]; also_seen_on: {source, url, source_job_id, location}[]; duplicate_of_id: number|null;
  notes: string|null; user_rating: number|null; last_seen_at; closed_at: string|null; scored_at: string|null;
  company: CompanySummary|null; contacts: ContactSummary[]; application: ApplicationSummary|null }
Evidence = { quote: string; source: string; url?: string|null }
MatchExplanation = { summary?: string; main_advantage?: string; potential_concern?: string; strengths?: string[];
  concerns?: string[]; matched_skills?: string[]; missing_skills?: string[];
  dimensions?: { key: string; label: string; score: number; note?: string }[];
  recommendation_text?: string; method?: "heuristic"|"llm"; model?: string }
```
| Method | Path | Notes |
|---|---|---|
| GET | /api/jobs | filters: `q, view (all\|relocation\|remote\|high_priority\|filtered), category, country, remote_type, eligible, sponsorship, relocation, seniority, stage, source, min_match, min_priority, competition (csv of low\|medium\|high\|very_high), min_salary_usd, posted_within_days, active_only (default true), include_filtered (default false), sort (priority\|match\|competition\|posted\|discovered\|salary; competition desc = least competition first), order (asc\|desc)`; → `Paged<JobSummary>`. view=relocation ⇒ category in (relocation_visa, remote_to_relocation); view=remote ⇒ (remote_pk_eligible, contractor, remote_unclear); view=filtered ⇒ stage=filtered_out. |
| GET | /api/jobs/facets | → `{countries: {code, count}[], sources: {name, count}[], categories: {value, count}[], stages: {value, count}[], seniority: {value, count}[]}` |
| GET | /api/jobs/{id} | → `JobDetail` |
| PATCH | /api/jobs/{id} | `{stage?: "skipped"\|"qualified"\|"high_priority", notes?, user_rating?: -1\|0\|1}` → `JobDetail` |
| POST | /api/jobs/{id}/prepare-application | → `TaskRef` (409 if an application exists) |
| POST | /api/jobs/{id}/rescore | → `{task_id}` (match.job force) |
| POST | /api/jobs/{id}/verify | → `{task_id}` |

## Companies — `app/api/companies.py`
```ts
CompanySummary = { id; name; domain: string|null; website: string|null; careers_url: string|null; ats_type: string|null;
  ats_slug: string|null; track_jobs: boolean; hq_country: string|null; size: string|null; funding_stage: string|null;
  tags: string[]; remote_policy: string|null; hires_in_pakistan; sponsor_status: Record<string, any>;
  quality_score: number|null; research_status; last_researched_at: string|null;
  open_jobs: number; top_priority: number|null; contacts_count: number }
CompanyDetail = CompanySummary & { description: string|null; industries: string[]; tech_stack: string[];
  office_countries: string[]; relocation_evidence: Evidence[]; quality_notes: string|null; linkedin_url: string|null;
  github_org: string|null; notes: string|null; research: Research|null; research_history: {id, created_at, method}[];
  jobs: JobSummary[]; contacts: ContactSummary[]; outreach: OutreachSummary[] }
Research = { id; summary; dossier: Dossier; sources: {url, title?}[]; method; model: string|null; cost_usd; created_at }
Dossier = { product?: string; problems_solved?: string[]; customers?: string[]; tech_stack?: string[];
  engineering_direction?: string[]; recent_developments?: {title, detail?, url?, date?}[];
  opportunities?: {observation, evidence_url?, suggestion, relevance}[]; candidate_fit?: string[];
  hiring_signals?: string[]; risks?: string[]; outreach_angles?: string[] }
```
| GET | /api/companies | `q, tracked, has_research, sort (priority\|name\|jobs\|recent)` → `Paged<CompanySummary>` |
| GET | /api/companies/{id} | → `CompanyDetail` |
| POST | /api/companies | `{name?, website?, careers_url?, ats_type?, ats_slug?}` → `CompanyDetail` (detects ATS when possible, sets track_jobs, enqueues `discovery.company_board`) |
| PATCH | /api/companies/{id} | `{track_jobs?, notes?, ats_type?, ats_slug?}` → `CompanyDetail` |
| POST | /api/companies/{id}/research | → `{task_id}` (force) |
| POST | /api/companies/{id}/discover-contacts | → `{task_id}` |

## Contacts (Recruiter CRM) — `app/api/contacts.py`
```ts
ContactSummary = { id; company_id: number|null; company_name: string|null; job_id: number|null; name; title: string|null;
  role_category; linkedin_url: string|null; profile_url: string|null; email: string|null; contact_status; crm_stage;
  do_not_contact: boolean; last_contacted_at: string|null; next_follow_up_at: string|null; confidence: number|null }
ContactDetail = ContactSummary & { relevance: string|null; outreach_strategy: string|null; sources: {url, quote?}[];
  email_source: string|null; related_job_ids: number[]; notes: string|null; outreach: OutreachSummary[];
  correspondence: Correspondence[] }
```
| GET | /api/contacts | `q, company_id, crm_stage, role_category, contact_status` → `Paged<ContactSummary>` |
| GET | /api/contacts/board | → `{columns: {stage: string; label: string; items: ContactSummary[]}[]}` (CRM stages in enum order) |
| GET | /api/contacts/{id} | → `ContactDetail` |
| POST | /api/contacts | `{company_id, name, title?, role_category?, linkedin_url?, email?, notes?}` → `ContactDetail` (user-added email ⇒ `verified_email`, email_source "added by user") |
| PATCH | /api/contacts/{id} | `{crm_stage?, do_not_contact?, notes?, email?, title?}` → `ContactDetail` |
| POST | /api/contacts/{id}/draft-outreach | `{job_id?, kind?}` → `{task_id}` |

## Applications — `app/api/applications.py`
```ts
ApplicationSummary = { id; job_id; company_id: number|null; company_name; job_title; location: string|null; category;
  priority_score: number|null; match_score: number|null; salary_min; salary_max; salary_currency; salary_period;
  salary_usd_annual_min; salary_usd_annual_max; status; status_reason: string|null; method; apply_url: string|null;
  unresolved_count: number; qa_status; prepared_at: string|null; approved_at: string|null; submitted_at: string|null;
  last_contact_at: string|null; next_follow_up_at: string|null; follow_up_count: number; created_at; updated_at }
PreparedAnswer = { id; label; type; required: boolean; options: string[]; description: string|null; kind; standard_key: string|null;
  answer: string|string[]|null; answer_source: string|null; provenance: string|null; confidence: number|null;
  needs_user_input: boolean; sensitive: boolean; note: string|null }   // see app/automation/schema.py
ApplicationDetail = ApplicationSummary & { questions: PreparedAnswer[]; readiness: Readiness; qa_report: QAReport;
  submission_evidence: {type?, text?, url?, screenshot_url?, detected_at?}; submission_attempts: number; last_error: string|null;
  notes: string|null; outcome_notes: string|null; cv_document: DocumentSummary|null; cover_letter_document: DocumentSummary|null;
  other_documents: DocumentSummary[]; job: JobDetail; contacts: ContactSummary[]; outreach: OutreachSummary[];
  correspondence: Correspondence[]; timeline: {ts: string; kind: string; title: string; detail?: string}[];
  tasks: ApplicationTask[];   // queued/running tasks; for a drafting application with none, its last preparation task
  handoff: Handoff|null }      // a browser page waiting for you right now (see Hand-offs)
ApplicationTask = { id; kind; title?; status: "queued"|"running"|"dead"|"cancelled"|"succeeded"; run_at? (queued only);
  started_at?; finished_at?; attempts; max_attempts; waiting_reason? (deferred on purpose: budget, plan limit, Claude busy);
  error? (last failure, first line) }
Readiness = { items?: {key: string; label: string; ok: boolean; detail?: string}[]; ready?: boolean }
QAReport = { status?: string; issues?: {severity: "error"|"warning"|"info"; message: string; location?: string}[]; checked_at?: string }
```
| GET | /api/applications | `status, q, sort (updated\|priority\|submitted)` → `Paged<ApplicationSummary>` |
| GET | /api/applications/board | → `{columns: {status: string; label: string; items: ApplicationSummary[]}[]}` |
| GET | /api/applications/{id} | → `ApplicationDetail` |
| PATCH | /api/applications/{id} | `{status?, notes?, outcome_notes?, answers?: {id: string; answer: string|string[]}[]}` → `ApplicationDetail`. Manual status moves allowed among post-submission statuses (recruiter_response, interview, technical_assessment, final_interview, offer, rejected, withdrawn, closed). Editing answers marks them `answer_source: "user"`, `needs_user_input: false` and recomputes `unresolved_count`. |
| POST | /api/applications/{id}/approve | from `needs_review` only; 409 `{detail}` if `unresolved_count > 0` → `ApplicationDetail` |
| POST | /api/applications/{id}/reject | `{reason?}` → status `discarded` |
| POST | /api/applications/{id}/pause · /resume | → `ApplicationDetail` |
| POST | /api/applications/{id}/regenerate | `{what: "cv"\|"cover_letter"\|"answers"\|"all", instructions?}` → `TaskRef` |
| POST | /api/applications/{id}/mark-submitted | `{note, confirmation_url?}` → user-attested submission (evidence.type="user_attested") |
| POST | /api/applications/{id}/retry-submit | from `needs_human`/`failed` → back to `approved` + enqueue → `ApplicationDetail` |
| POST | /api/applications/{id}/open-form | from `needs_review`/`approved`/`needs_human`/`failed`, no unresolved questions → `approved` and an **assisted** submission is queued: Atlas Apply fills the form and stops before submitting; you submit (counts as your approval). 409 while a submission is running → `ApplicationDetail` |

## Hand-offs — `app/api/handoffs.py`
A portal check (CAPTCHA, emailed/texted code, "verify you're human") or, in assisted mode, the final click, waiting in
a page the worker keeps open. Atlas Apply never completes the check: these endpoints only pass **your** input to that page.
```ts
Handoff = { id; application_id; company_name; job_title; kind: "captcha"|"code"|"assisted"|"check";
  status: "waiting"|"checking_code"|"resolved"|"expired"|"cancelled"|"failed"; detail; code_length: number|null;
  code_sent_to: string|null (masked); code_attempts; code_error: string|null; window: boolean (visible window on the
  machine running Atlas Apply); live: boolean; submit_clicked; deadline; seconds_left; created_at; resolved_at; outcome; frame_url }
```
| GET | /api/handoffs/active | → `Handoff[]` (pages waiting now; rows whose worker is gone are left out) |
| GET | /api/handoffs/{id} | → `Handoff` |
| POST | /api/handoffs/{id}/code | `{code}` (spaces/dashes dropped; 4–12 letters/digits, case kept) → typed into the page, then its Submit is pressed → `Handoff` |
| POST | /api/handoffs/{id}/input | `{kind: "click", x, y}` · `{kind: "type", text}` · `{kind: "key", key}` (Enter, Tab, Backspace, Escape, arrows…) · `{kind: "scroll", dy, x?, y?}` — viewport CSS pixels → 204 |
| POST | /api/handoffs/{id}/show | raise the browser window on the machine running Atlas Apply → `Handoff` |
| POST | /api/handoffs/{id}/cancel | stop waiting; nothing is submitted, the application goes to `needs_human` → `Handoff` |
| GET | /api/handoffs/{id}/frame | latest JPEG of the page (`no-store`); 204 until the first frame. Fetching frames is what turns the live view on |

All writes are owner-only; 409 once the page no longer waits.

## Browser extension — `app/api/extension.py`
| GET · POST | /api/extension/tokens | list · `{name}` → `{id, name, prefix, created_at, last_used_at, revoked_at, token}` (token shown once; SHA-256 stored) |
| DELETE | /api/extension/tokens/{id} | revoke |

Called by the extension with `Authorization: Bearer atl_…` (plus `X-Atlas-CSRF` on POST):

| GET | /api/ext/ping | → `{ok, name}` |
| GET | /api/ext/match?url= | prepared applications for the form at `url` (URL, then job id: gh_jid / numeric / UUID), else recent ready ones → `{id, company_name, job_title, status, apply_url, unresolved_count, match: "url"\|"job_id"\|"recent"}[]` |
| GET | /api/ext/applications/{id}/fill | `{application, fields: PreparedAnswer-like (with field_ref), files: {resume?, cover_letter?: {name, url}}, cover_letter_text, unresolved: string[]}` |
| GET | /api/ext/applications/{id}/files/{resume\|cover_letter} | the PDF |
| POST | /api/ext/applications/{id}/submitted | `{url, text?, screenshot?: "data:image/png;base64,…"}` after **you** submitted → `submitted`, evidence `type: "browser_extension"` |

## Approval Center — `app/api/approvals.py`
```ts
ApprovalApplication = ApplicationSummary & { job: { title; company_name; location_raw; countries; remote_type; category;
  visa_sponsorship; relocation; pakistan_eligible; apply_url; source_url; posted_at; match_summary: string|null;
  main_advantage: string|null; potential_concern: string|null };
  cv_document: DocumentSummary|null; cover_letter_document: DocumentSummary|null;
  unresolved_questions: PreparedAnswer[]; questions_count: number; contacts: ContactSummary[];
  outreach: OutreachSummary[]; readiness: Readiness }
HumanRequest = { id; kind; status; title; prompt; options: string[]; entity_type: string|null; entity_id: number|null;
  answer: string|null; created_at }
```
| GET | /api/approvals | → `{applications: ApprovalApplication[] (needs_review, then needs_human); outreach: OutreachDetail[] (needs_review); human_requests: HumanRequest[] (open); counts: {applications, outreach, human_requests, needs_human}}` |
| POST | /api/approvals/bulk | `{application_ids?: number[], outreach_ids?: number[], action: "approve"\|"reject"\|"pause"}` → `{results: {type: "application"\|"outreach"; id; ok: boolean; status?: string; error?: string}[]}` ("Approve & Apply to Selected") |
| POST | /api/human-requests/{id}/answer | `{answer: string, remember?: boolean}` → `HumanRequest` (applies the answer: profile confirmation / application question / answer bank) |
| POST | /api/human-requests/{id}/dismiss | → `HumanRequest` |

## Outreach — `app/api/outreach.py`
```ts
OutreachSummary = { id; contact_id: number|null; contact_name: string|null; contact_title: string|null; company_id: number|null;
  company_name: string|null; job_id: number|null; job_title: string|null; application_id: number|null; channel; kind;
  strategy: string|null; to_address: string|null; subject: string|null; status; qa_status; approved_at: string|null;
  sent_at: string|null; created_at }
OutreachDetail = OutreachSummary & { body: string; personalization_evidence: {claim, source_url?, quote?}[]; qa_report: QAReport;
  error: string|null; parent_id: number|null; contact: ContactSummary|null; contact_status: string|null }
```
| GET | /api/outreach | `status, channel, company_id, contact_id` → `Paged<OutreachSummary>` |
| GET | /api/outreach/{id} | → `OutreachDetail` |
| PATCH | /api/outreach/{id} | `{subject?, body?, to_address?}` (only while needs_review) → `OutreachDetail` |
| POST | /api/outreach/{id}/approve · /reject `{reason?}` · /mark-sent | → `OutreachDetail`. Email + verified address ⇒ approve enqueues `outreach.send`; LinkedIn/other or unverified address ⇒ approved means "ready to send manually"; `/mark-sent` records a manual send. |

## Documents — `app/api/documents.py`
```ts
DocumentSummary = { id; kind; title; status; version; parent_id: number|null; application_id: number|null; job_id: number|null;
  company_id: number|null; master_cv_version_id: number|null; qa_status; generated_by: string|null; model: string|null;
  created_at; files: { pdf?: string; docx?: string; md?: string } }   // values are download URLs
DocumentDetail = DocumentSummary & { content: Record<string, any>; text: string; changes: {section?, item_id?, change, reason}[]; qa_report: QAReport }
MasterCV = { id; version_no; original_filename: string|null; file_sha256: string|null; is_current: boolean; created_at;
  created_by; notes: string|null; structured: Record<string, any>; file_url: string }
```
| GET | /api/documents | `kind, application_id, job_id, q` → `Paged<DocumentSummary>` |
| GET | /api/documents/{id} | → `DocumentDetail` |
| GET | /api/documents/{id}/file | `format=pdf\|docx\|md`, `inline=1` → file (path confined to data dir) |
| PATCH | /api/documents/{id} | `{text?, content?, status?}` → content edits create a new version (parent_id) → `DocumentDetail` |
| GET | /api/master-cv | → `{current: MasterCV|null; versions: MasterCV[]}` |
| POST | /api/master-cv | multipart `file` (PDF ≤ 5 MB) → `MasterCV` (new version; enqueues `profile.ingest_master_cv`) |
| GET | /api/master-cv/{id}/file | → PDF |

## Profile — `app/api/profile.py`
| GET | /api/profile | → `{version: number; data: ProfileData; master_cv_version_id: number|null; updated_at}` (see `app/profile/schema.py`) |
| PUT | /api/profile | `{data: ProfileData, reason: string}` → same shape (new version) |
| PATCH | /api/profile/application-defaults | partial `ApplicationDefaults` → profile |
| GET | /api/profile/revisions | → `{id, version, changed_by, reason, created_at}[]` |
| POST | /api/profile/answer-bank | `{key, question, answer}` → profile · `DELETE /api/profile/answer-bank/{key}` |

## Activity & orchestration — `app/api/activity.py`
```ts
AgentEvent = { id; ts; agent; task_id: number|null; level: "debug"|"info"|"success"|"warn"|"error"; message;
  entity_type: string|null; entity_id: number|null; data: Record<string, any> }
TaskOut = { id; kind; agent; title: string|null; status; priority; attempts; max_attempts; run_at; created_at;
  started_at: string|null; finished_at: string|null; error: string|null; entity_type: string|null; entity_id: number|null;
  cost_usd: number; result: Record<string, any> }
AgentStatus = { agent: string; label: string; running: number; queued: number; failed_24h: number; succeeded_24h: number;
  last_activity_at: string|null; cost_today_usd: number; current: {task_id: number; title: string|null; kind: string}[] }
Schedule = { name; task_kind; interval_seconds; enabled: boolean; last_run_at: string|null; next_run_at: string|null; description: string|null }
```
| GET | /api/activity | `agent, level, entity_type, entity_id, after_id, before_id, limit (≤500)` → `{items: AgentEvent[]; last_id: number}` newest first |
| GET | /api/activity/stream | SSE (`text/event-stream`), query `after_id`. Events: `event: agent_event` data=`AgentEvent`; comment heartbeat every 15 s. |
| GET | /api/tasks | `status, agent, kind` → `Paged<TaskOut>` |
| POST | /api/tasks/{id}/retry · /cancel | → `TaskOut` |
| GET | /api/agents | → `AgentStatus[]` (all agents in `orchestrator/kinds.AGENTS`) |
| GET | /api/schedules | → `Schedule[]` · `PATCH /api/schedules/{name}` `{enabled}` · `POST /api/schedules/{name}/run` |

## Settings & integrations — `app/api/settings.py`
| GET | /api/settings | → `{search, compensation, scoring, schedules, automation, budgets, models, notifications, sources}` (see `core/settings_store.py`) |
| PUT | /api/settings/{section} | partial section → full section. A change to `scoring` or `compensation` enqueues `jobs.reprioritize` (re-ranks every scored job from its stored match score; no Claude calls). A change to `budgets` makes tasks deferred for a budget due now (those the new budget still doesn't cover defer again) |
| GET | /api/settings/model-choices | → `{id, label, note}[]` |
| GET | /api/integrations | → `Integration[]` |
| PUT | /api/integrations/{provider} | `{values: Record<string,string>, enabled?: boolean}` → `Integration` (secrets encrypted at rest; blank secret = keep existing) |
| POST | /api/integrations/{provider}/test | → `{ok: boolean; message: string}` |
| DELETE | /api/integrations/{provider} | → `{ok: true}` |
```ts
Integration = { provider: "anthropic"|"smtp"|"imap"|"telegram"|"hunter"; label; description; configured: boolean;
  source: "env"|"dashboard"|null; enabled: boolean; status: string; last_checked_at: string|null; last_error: string|null;
  required_for: string[]; fields: {key; label; secret: boolean; required: boolean; value: string|null /* masked for secrets */; placeholder?: string}[];
  docs_url: string|null }
```
Provider fields: anthropic `api_key`; smtp `host, port, username, password, from_address`; imap `host, port, username, password, folder`; telegram `bot_token, chat_id`; hunter `api_key`.

## Notifications — `app/api/notifications.py`
`Notification = { id; ts; kind; severity: "info"|"important"|"urgent"; title; body; entity_type; entity_id; action_url: string|null; read_at: string|null }`
| GET | /api/notifications | `unread_only, limit` → `{items: Notification[]; unread: number}` |
| POST | /api/notifications/{id}/read · /api/notifications/read-all | → `{ok: true}` |

## Misc — `app/api/misc.py`
| GET | /api/sources | → `{name; label; kind: "ats"|"aggregator"|"feed"|"email"|"directory"; enabled: boolean; description; requires: string|null; compliance_note: string|null; last_run: SourceRun|null; jobs_total: number; jobs_relevant: number}[]` |
| PATCH | /api/sources/{name} | `{enabled}` · `POST /api/sources/{name}/run` → `{task_id}` |
| GET | /api/source-runs | `source` → `Paged<SourceRun>`; `SourceRun = {id, source, target, status, started_at, finished_at, fetched, new, updated, relevant, errors}` |
| GET | /api/costs | `days` (default 30) → `{by_day: {date, usd}[]; by_agent: {agent, usd, calls}[]; by_model: {model, usd, input_tokens, output_tokens}[]; today_usd; month_usd; budgets: BudgetPrefs}` |
| GET | /api/audit | `action, actor` → `Paged<{id, ts, actor, action, entity_type, entity_id, details, ip}>` |
| GET | /api/strategy/reports | → `{id, period_start, period_end, metrics, summary, recommendations: {title, detail, action?}[], method, model, created_at}[]` · `POST /api/strategy/run` → `{task_id}` |
| GET | /api/conversations | `application_id, contact_id, company_id` → `Paged<Correspondence>`; `Correspondence = {id, direction, channel, contact_id, company_id, application_id, from_address, to_address, subject, body_text, occurred_at, classification, summary, requires_attention}` |
| POST | /api/inbox/sync | → `{task_id}` |
