# Atlas Apply — Architecture

Atlas Apply is a single-user, self-hosted career automation platform: a FastAPI backend, a durable
DB-backed task queue processed by a background worker, eleven task-specific agents, and a React
dashboard. It runs locally on macOS (Apple Silicon) and in Docker/cloud.

```
                ┌──────────────── React dashboard (Vite, served by FastAPI in prod) ───────────────┐
                │ Overview · Discover · Relocation · Remote · Contacts · Applications · Approvals  │
                │ Companies · Documents · Agent Activity (SSE) · Settings                          │
                └──────────────────────────────┬────────────────────────────────────────────────────┘
                                               │ JSON /api (cookie session + CSRF header)
┌───────────────────────── API process (uvicorn app.main:app) ────────────────────────────────────┐
│ auth · REST routers · approvals (the only path to submit/send) · SSE activity stream            │
└──────────────────────────────┬─────────────────────────────────────────────────────────────────┘
                               │ SQLAlchemy (PostgreSQL in prod / SQLite for zero-config + tests)
┌──────────────────────────────┴──── Database ─────────────────────────────────────────────────────┐
│ jobs · companies · contacts · applications · documents · outreach · correspondence · tasks ·     │
│ schedules · agent_events · llm_calls · notifications · audit_log · settings · credentials (enc.)  │
└──────────────────────────────┬─────────────────────────────────────────────────────────────────┘
                               │ claim/lease/complete (fenced)
┌──────────────────────── Worker process (python -m app.worker) ───────────────────────────────────┐
│ Scheduler (durable schedules) → Task queue → thread pool (per-kind concurrency limits)            │
│ Agents: discovery · qualification · matching · company_intel · recruiter_discovery · cv_optimizer │
│         outreach · application · followup · qa · strategy  (+ notifier, profile, orchestrator)    │
│ Shared services: LLM (Claude, budgets, cost ledger) · PoliteHttp (rate limits, robots, retries)   │
│                  Playwright (form filling, PDF rendering) · SMTP/IMAP · Telegram                  │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Pipeline
```
discovery.source ─▶ upsert jobs (dedupe) ─▶ qualify.job (rules: location/remote scope/visa/relocation/
salary/seniority/scam/injection; optional Claude refinement) ─▶ filtered_out | researching
─▶ match.job (heuristic + Claude evaluation, objective-weighted priority) ─▶ qualified | high_priority
   high_priority ─▶ company.research + contacts.discover ─▶ outreach.draft (needs approval)
                 ─▶ application.prepare: verify still open → tailored CV → cover letter → form questions
                    → answers from KB (unknown ⇒ HumanRequest) → qa.application ─▶ needs_review
User: Approval Center ─▶ approve (single/bulk) ─▶ application.submit (Playwright; CAPTCHA ⇒ needs_human;
submitted only with confirmation evidence) ─▶ followup.check / inbox.sync ─▶ notifications
```

## Non-negotiable rules (all code, all agents)
1. **No fabrication.** Candidate facts come only from the knowledge base (`app/profile`). Generated
   documents may select, reorder and rephrase; every number must exist in the KB (`unverified_numbers`).
   Legal/eligibility answers (work authorisation, sponsorship, criminal record, EEO, declarations)
   are taken from `application_defaults`/answer bank or escalated to the user — never inferred.
2. **Approval gates in code.** Nothing is submitted or sent unless its row is `approved` by a user.
   Handlers re-check status inside the task. LLMs never get side-effecting tools.
3. **Untrusted content.** Job posts, web pages, emails and uploaded documents go into prompts only via
   `app.core.untrusted.wrap()`; system prompts include `UNTRUSTED_POLICY` (the LLM wrapper adds it).
   `scan_for_injection()` hits become `risk_flags`.
4. **No CAPTCHA/MFA bypass, no ToS-violating scraping.** LinkedIn/Indeed/Wellfound/Otta are ingested
   only via the user's own job-alert emails. Generic crawling honours robots.txt (`respect_robots=True`).
5. **Truthful status.** `submitted` requires `submission_evidence`. Contacts are labelled
   `verified_email | public_profile | inferred_email | unavailable`; inferred emails are never auto-sent.
6. **Bounded autonomy.** Every LLM call goes through `app.llm.client.LLM` (budgets, cost ledger).
   Every HTTP call goes through `app.core.http.get_http()` (rate limits, backoff). Daily caps apply to
   preparation, submissions and outreach (`settings.automation`).
7. **Graceful degradation.** Without Claude credentials (`LLMNotConfigured`) agents fall back to
   deterministic logic where meaningful (rules, heuristic scoring, selection-based CV tailoring) and
   otherwise skip with a clear status — never placeholder text.

## Code conventions
- Python 3.12+, sync SQLAlchemy 2.0 (`with ctx.session() as s:` or `session_scope()`), Pydantic v2.
- Task handlers: `@task(kind, agent=..., concurrency=..., timeout_s=...)` in `app/agents/*.py`; kinds are
  defined in `app/orchestrator/kinds.py`; downstream steps go through `app/orchestrator/pipeline.py`.
  Handlers must be idempotent. Raise `PermanentError` / `DeferTask`; other exceptions retry.
- `ctx.log("Analyzing Acme GmbH (Berlin)", entity_type="company", entity_id=..)` for the activity feed;
  `notify(...)` for user notifications; `audit(...)` for externally visible or security actions.
- JSON columns are not mutation-tracked: reassign (`job.risk_flags = [*job.risk_flags, x]`).
- LLM output schemas: Pydantic models without `dict[str, X]` maps or recursion (structured-output limits).
- Tests: `backend/tests/<area>/`, isolated SQLite per test (see `tests/conftest.py`), `FakeLLM` for LLM
  paths, `respx` for HTTP. Tests hitting real public APIs are marked `@pytest.mark.live`.
  Never submit a real application or send a real email from tests.

## Module ownership
| Area | Paths |
|---|---|
| Foundation (lead) | `app/{config,db,models,core,llm,orchestrator,profile,bootstrap,main}.py`, `app/api/{auth,system,deps}.py`, `app/automation/schema.py` |
| Discovery & qualification | `app/sources/**`, `app/intel/**`, `app/agents/{discovery,qualification}.py`, `app/data/companies_seed.json` |
| Intelligence agents | `app/agents/{matching,company_intel,recruiter_discovery,outreach,followup,qa,strategy}.py` |
| CV & documents | `app/documents/**`, `app/agents/{cv_optimizer,application,profile}.py` |
| Automation & comms | `app/automation/**` (except schema.py), `app/integrations/**`, `app/notifications/**`, `app/agents/{submission,outreach_send}.py`, `tests/mock_ats/**` |
| REST API | `app/api/{overview,jobs,companies,contacts,applications,approvals,outreach,documents,profile,activity,settings,notifications,misc}.py`, `app/schemas/**` |
| Dashboard | `frontend/**` |
