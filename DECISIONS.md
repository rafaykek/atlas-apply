# Architecture Decision Records

Short records of decisions that shape Atlas Apply. Newest decisions are appended at the end.

---
### ADR-001 — Modular monolith: one API process + one worker process
**Decision.** A single Python codebase deployed as two processes (`uvicorn app.main:app` and `python -m app.worker`) sharing one database. Agents are modules that register task handlers.
**Why.** Single user, modest throughput. Microservices would add deployment and debugging cost with no benefit. Two processes keep the dashboard responsive while long agent work (browsing, LLM calls) runs elsewhere, and the worker keeps running when the dashboard is closed.
**Consequence.** `EMBEDDED_WORKER=true` can collapse both into one process on small hosts.

### ADR-002 — Vite + React SPA served by FastAPI (instead of Next.js)
**Decision.** The dashboard is a static SPA (Vite, React 19, TypeScript, Tailwind v4, TanStack Query) built into `frontend/dist` and served by FastAPI from the same origin.
**Why.** This is a private, authenticated dashboard, so SSR and SEO give nothing. A single origin makes HttpOnly cookie auth and CSRF simple, removes CORS, and production needs no Node server. Development still uses the Vite dev server with an `/api` proxy.

### ADR-003 — Database-backed durable task queue (instead of Celery/Redis, Temporal or LangGraph)
**Decision.** A `tasks` table is the queue. Claims are atomic optimistic updates. Leases with heartbeats recover crashed work, and a fencing token (`worker_id` + attempt) stops a late worker from overwriting a retried task. Retries use exponential backoff with jitter. `DeferTask` handles budget or rate-limit postponement without consuming an attempt. A partial unique index on `dedupe_key` (for queued/running rows) makes duplicate active work impossible. Periodic work comes from a durable `schedules` table.
**Why.** The brief asks for durability, restart safety, no duplicate execution, retries, observability and recovery. A DB queue provides all of these with zero extra infrastructure (no Redis). Every task is visible in the Agent Activity page for free. The pipeline is a code-defined state machine over job and application rows, so LangGraph checkpoints would duplicate state already held in the DB. Temporal is overkill for one user.
**Trade-off.** Throughput is far below a broker's, which is irrelevant at this scale (hundreds of tasks per day).

### ADR-004 — Synchronous SQLAlchemy 2.0 with a thread-pool worker
**Decision.** API endpoints are sync `def` (FastAPI threadpool). The worker runs handlers in a `ThreadPoolExecutor` with per-task-kind concurrency limits. Timeouts are cooperative (HTTP, LLM and Playwright timeouts, plus lease expiry with fencing).
**Why.** Async SQLAlchemy's lazy-loading and greenlet pitfalls are a common source of production bugs when many authors share a codebase. Concurrency needs are I/O bound and small.

### ADR-005 — PostgreSQL in production, SQLite as zero-config fallback
**Decision.** Docker and cloud use PostgreSQL 17. Locally, `scripts/pg-local.sh` runs a project-local cluster from the installed Homebrew binaries, listening only on a Unix socket inside `data/`. If `DATABASE_URL` is unset, Atlas Apply uses SQLite (WAL mode). Tests use per-test SQLite. Schema changes go through Alembic.
**Why.** Production parity and concurrency with PG, a frictionless first run with SQLite, and fast isolated tests. All SQL is portable (no PG-only features in queries; the partial index is expressed for both dialects).

### ADR-006 — Claude via the Messages API (not Managed Agents); per-agent model and effort
**Decision.** Every LLM call goes through `app/llm/client.py`:
- Streaming `client.beta.messages.stream` with structured outputs (`output_format=PydanticModel`).
- Server-side refusal fallbacks (`fallbacks="default"`, beta `server-side-fallback-2026-07-01`).
- Prompt caching of the stable system prefix (security policy + candidate knowledge base).
- Adaptive thinking via `output_config.effort` per agent.
- Web research through Anthropic's server-side `web_search`/`web_fetch` tools in a two-phase flow: investigate with tools, then structure the notes with a schema.

The default model is `claude-opus-5-5` for every agent. Model and effort are configurable per agent in Settings → Budgets & models; the cheaper Sonnet 5.5 and Haiku 5.5 are offered there, with prices.
**Why.** Agent steps here are code-orchestrated workflows, not open-ended model-driven loops. Application submission must run locally (browser profile, file uploads, a human for CAPTCHAs), and personal data should stay on the user's machine. Managed Agents would add session-runtime cost and a hosted sandbox we don't need.

### ADR-007 — Bounded autonomy: budgets, caps and a deterministic pre-filter
**Decision.**
- Hard USD budgets (daily, monthly, per agent) and a daily web-search cap. Exceeding one defers work to the next reset instead of failing it.
- Daily caps on applications prepared, submissions, outreach drafts and sends.
- A cost ledger (`llm_calls`).
- Rule-based qualification and heuristic scoring run on every job; only jobs above `llm_eval_min_heuristic` reach Claude.
**Why.** The brief explicitly forbids uncontrolled agent loops that burn money.

### ADR-008 — Compliance-first job sourcing
**Decision.** Sources are:
- Official or public machine-readable APIs and feeds: Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee and Personio board APIs; Remote OK, Himalayas, Remotive, Arbeitnow and Jobicy APIs; WWR RSS; HN "Who is hiring" via Algolia; YC directory JSON.
- schema.org JobPosting extraction from career pages, honouring robots.txt.

LinkedIn, Indeed, Wellfound and Otta are not scraped, because their terms prohibit it. They are ingested from the user's own job-alert emails via IMAP. All HTTP goes through one client with per-host rate limits and backoff.
**Why.** Scrapers that depend on one site's HTML break and get blocked. Structured APIs are robust and legitimate.

### ADR-009 — Prompt-injection containment
**Decision.**
- External text enters prompts only inside a randomised `<untrusted_content>` envelope, after neutralising spoofed tags and zero-width characters.
- Every system prompt carries the untrusted-content policy.
- Models never receive side-effecting tools. Send, submit and pay are code paths behind user approval.
- A scanner flags injection attempts as job `risk_flags`.
- Quotes returned by the model as "evidence" are verified to be literal substrings of the source.
**Why.** Job posts, emails and web pages are attacker-controlled input.

### ADR-010 — Approval gates enforced in code; truthful submission status
**Decision.** Applications and outreach have explicit states, and only `approved` rows can be acted on. Handlers re-check this inside the task, so the UI is not the gate. `submitted` requires captured evidence: the confirmation page text and URL, a screenshot, or a user attestation. CAPTCHA, MFA, sign-in walls and legal declarations move the item to `needs_human` with a notification. Nothing bypasses them. `SUBMISSION_DRY_RUN=true` fills forms but never clicks submit.

### ADR-011 — Candidate knowledge base with provenance and anti-fabrication checks
**Decision.**
- The master CV is immutable and versioned. The knowledge base is a structured CV plus extra facts, each tagged with its source (`cv:vN`, `user_brief`, `user_confirmed`).
- Discrepancies between the CV and the candidate's notes (an employer missing from the CV, two spellings of a company name, unknown citizenship and salary) become one-time confirmation requests, never assumptions.
- Tailored documents may only select, reorder and rephrase. Employers, titles and dates are copied from the master by construction.
- A fact index rejects numbers, employers or skills that aren't in the knowledge base.
- Legal and eligibility answers come only from user-provided defaults or the answer bank.
- An answer given once (keyed by `answer_key`) is reused across all pending applications.

### ADR-012 — Encryption at rest for secrets and personal data
**Decision.** Integration credentials and the candidate profile (including the answer bank) are Fernet-encrypted in the database with `ENCRYPTION_KEY`, which `scripts/setup.sh` generates. Environment variables override dashboard-stored credentials. Generated documents on disk rely on OS disk encryption (FileVault), which is documented.

### ADR-013 — Contact discovery from public sources with an explicit verification taxonomy
**Decision.** Contacts come from public pages (team and about pages, careers-page mailto links), "Who is hiring" posts and LLM web research with source URLs. LinkedIn profile URLs may be recorded from search results but are never fetched. Each contact is labelled `verified_email` (the string appears on a cited public page), `public_profile`, `inferred_email` (pattern or Hunter, never auto-sent) or `unavailable`.

### ADR-014 — Official sponsor registers as sponsorship evidence
**Decision.** The UK Home Office *Register of licensed sponsors: workers* and the Dutch IND *public register of recognised sponsors* are loaded weekly and matched to companies. A licensed sponsor plus relocation language is "likely" sponsorship. Only an explicit statement in the posting is "confirmed".

### ADR-015 — Authentication
**Decision.**
- Server-side sessions: random 256-bit token in an HttpOnly, SameSite=Lax cookie, stored as an HMAC hash.
- Argon2id password hashing and an account lockout after repeated failures.
- CSRF protection via a required custom header on state-changing requests.
- Roles: `owner` and `viewer` (read-only).
- First-run account creation needs `SETUP_TOKEN` unless the request comes straight from a browser on the same
  computer (loopback peer, loopback Host, no proxy headers), so an exposed instance can't be claimed by its first visitor.
- Outbound fetches and browser navigations only reach public internet addresses (`app/core/netguard.py`);
  links in job posts can't reach this computer, the local network or cloud metadata endpoints.
- Security headers and a strict CSP for the SPA.

### ADR-016 — Documents rendered from structured data
**Decision.** Tailored CVs are stored as structured `CVData` plus a change log, then rendered with Jinja2 → HTML → PDF (Playwright Chromium, which is already required for automation), DOCX (python-docx) and Markdown. The output is ATS-friendly: a single column with real text.

### ADR-017 — Notifications
**Decision.** In-app notifications are always on. Telegram and email-to-self are delivered by a worker task according to preferences (minimum severity, quiet hours in Asia/Karachi, daily digest). Dedupe keys prevent repeats.

### ADR-018 — Claude through Claude Code when there's no API key
**Context.** The AI steps should run on the Claude Code already signed in on the user's machine, with nothing
to set up.
**Decision.** A second LLM backend runs `claude -p --output-format json` (`app/llm/claude_code.py`).
`LLM_BACKEND=auto` (the default) uses an API key or `ant auth login` profile if one exists, otherwise Claude
Code. Each call is isolated:
- **Tools.** Structured calls get no tools (`--tools ""`) and use `--json-schema` (the SDK's
  `transform_schema` of the Pydantic model). Research gets only WebSearch and WebFetch. Sites whose terms
  forbid automated access are denied with `WebFetch(domain:x)` *and* `WebFetch(domain:*.x)`: a bare
  domain rule did not block subdomains when tested.
- **Isolation.** `--restricted --safe-mode --strict-mcp-config --disable-slash-commands --permission-prompts
  none`: no user settings, hooks, plugins, MCP servers, CLAUDE.md or memory. Calls run in an empty working
  directory under `data/`.
- **Prompts.** The system prompt (policy, profile, instructions) goes in a mode-600 file that is deleted
  after the call. The prompt goes on stdin, so neither appears in the process list.
- **History and limits.** `--no-session-persistence` keeps calls out of the user's history. At most 2 calls run at
  once.

**Usage and budgets.** Each call's reported `total_cost_usd` (an API-price equivalent) goes into the cost
ledger, so the existing daily, monthly and per-agent budgets cap plan usage. A plan usage limit defers work
until the reported reset time. A signed-out Claude Code shows as "not configured" with a `/login` hint.
**Trade-offs.**
- Atlas Apply's usage shares the user's Claude plan limits with their own Claude Code use.
- Prompt caching and server-side refusal fallbacks are whatever Claude Code does.
- Documents and images can't be sent; no current caller sends them.

### ADR-019 — Rank for lower competition; spread applications across employers
**Context.** Ranking favoured the most famous employers, partly because big employers post the most roles, so
high-priority lists and prepared applications clustered on a few household names where competition is
heaviest. Those employers should stay in the list, but the focus should move to ones with less competition.
**Decision.**
- **Competition score.** A `competition` dimension (0–100, higher = fewer applicants; `app/intel/competition.py`)
  joins the priority formula at 18%. Applicant counts aren't published, so it is an explainable estimate built
  from: household-name or widely-known employer (two editable lists in Settings → Scoring), company size,
  remote-worldwide roles, postings on public job boards or several sites, and entry-level titles.
- **Effect.** At equal fit, a famous name ranks about 9 points below a lesser-known employer. Nothing is
  filtered out.
- **Rebalanced weights.** match 35, category 26, competition 18, compensation 12, company quality 4, freshness 5.
  Company quality dropped from 7 because research scores tend to favour well-known companies.
- **Per-company limit.** Auto-prepare stops at `max_auto_prepare_per_company` (default 2) open applications per
  employer, counting queued preparations. More can still be prepared by hand.
- **Daily quota.** Auto-prepare picks jobs as they are scored, not by rank, so ranking alone wouldn't stop
  famous names filling the day. At most `max_high_competition_per_day` (default 5) of the 15 daily drafts may be
  high or very-high competition jobs; the rest go to employers with fewer applicants.
- **Re-ranking.** A change to the scoring or compensation settings re-ranks every scored job from its stored match
  score (`jobs.reprioritize`, no Claude calls). Jobs that newly clear the auto-prepare bar go through the
  normal pipeline, best first.
- **Dashboard.** Shows the level with its reasons, a Competition filter and a sort.
**Trade-offs.** The brand lists are judgement calls and are editable. Size is often unknown, so the brand
lists carry most of the signal.

### ADR-020 — Reserve budget for preparing applications
**Context.** Through Claude Code every step uses Claude. Background work (qualifying, matching, research)
could spend the whole daily budget before any application was prepared, and the application agent's own cap
was too small for more than a couple of Claude-prepared applications.
**Decision.**
- **Reserve.** The application agent's per-agent cap is reserved for application work: preparing applications
  plus the CVs and letters written for them. Background agents pause once spending would eat into the part not
  yet used today.
- **New defaults.** Daily $10, monthly $250, application $5 (about ten Claude-prepared applications).
- **Units.** With Claude Code these are API-equivalent estimates; the plan's own usage limit still applies.
**Trade-offs.** On days with many new postings, background qualification stops sooner. (Superseded in part by
ADR-021: Atlas Apply no longer uses API keys, so these figures are never real dollars.)


### ADR-021 — Never spend real money on Claude
**Context.** The dashboard shows LLM spend in dollars. With Claude Code on a Claude subscription nothing is
charged. But under `LLM_BACKEND=auto`, an API key (env or Settings → Integrations) or an
`ant auth login` profile would have taken precedence and switched to paid API billing without warning.
**Decision.** Atlas Apply runs only through Claude Code signed in with a Claude subscription. A hard rule in code
(`PAID_API_ALLOWED = False` in `app/llm/client.py`) enforces this:
- `credential_source()` only ever returns `claude_code`, whatever `LLM_BACKEND` says. API keys and `ant`
  profiles are ignored.
- The API code path (`LLM._stream`) refuses to run.
- Before calls, `claude_code.require_subscription()` checks `claude auth status`. It refuses unless
  `authMethod` is `claude.ai` and the provider is first-party, so a Console or API-key sign-in can't bill. The
  check fails closed and is cached for 10 minutes.
- Environment variables that switch Claude Code's billing (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
  `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK` / `_VERTEX` / `_FOUNDRY`) are never passed to it.
- Settings → Integrations no longer accepts an Anthropic API key.
**Trade-offs.** No API-only features: documents and images can't be sent, and there are no server-side refusal
fallbacks. Work stops at the plan's usage limits instead of paying past them. Extra usage on the Claude plan is
outside Atlas Apply's control; keep it off. Changing this rule is a deliberate project decision, not a fix.


### ADR-022 — Tailored CVs written for the job, fitted to the page
**Context.** Tailored CVs were near-copies of the master. Claude could only rephrase bullets by id and add
at most two facts, and the headline and every role were copied unchanged. The PDF step only switched between
two spacings. The typical result was a full page 1 and a page 2 about 25% used.
**Decision.**
- **Claude writes the CV from cited sources** (`CVDraft`, prompt `CV_TAILOR_INSTRUCTIONS`). It produces:
  - a headline for the job;
  - a 3–4 sentence summary;
  - bullets for each role and project, each citing the highlight or fact ids of that same item, with a
    priority (1 = core, 2 = supporting, 3 = optional);
  - up to three education bullets from verified facts;
  - a skill selection drawn only from existing groups.
- **Every line is validated in code** (`tailor_with_llm`):
  - sources must belong to the item;
  - numbers must come from the cited sources;
  - technologies must already appear for that role;
  - ranged and percentage metrics must stay verbatim;
  - no job keyword the knowledge base doesn't support (`keyword_support`); for example, "Go" is never claimed;
  - no buzzwords, no first person, no unresolved confirmations.

  A bullet that fails is dropped and the master wording of what it covered is restored. Employers, titles,
  dates, education and certifications are always copied from the master.
- **Headline guard** (`app/documents/tailoring.py`). The headline must name an Engineer or Developer role, be
  at most 60 characters, and use no seniority or level words (Senior, Staff, Lead, II, …). It may not change
  profession (Architect, Scientist, Manager, …), name the employer, or include words the knowledge base
  doesn't evidence. If Claude's headline fails, the job title is adapted deterministically; if that fails,
  the master headline is used. QA applies the same guard.
- **Side roles.** A part-time or teaching role that overlaps full-time work (e.g. evening teaching) is left out unless the
  job values teaching, enablement or customer-facing work (workshops, solutions engineering, developer
  relations, forward-deployed roles). Full-time roles are never dropped, so the history has no gaps.
- **Layout fitting** (`app/documents/fit.py`).
  - One design at four spacings (compact, normal, relaxed, spacious), defined in `render.DENSITIES`.
  - Fill is measured from the real PDF: the position of the last line of text on the last page.
  - The fitter keeps everything when it fits. If the CV overflows two pages, it cuts the lowest-priority
    lines first.
  - It loosens the spacing towards a full last page while the page count holds.
  - It moves to one page only when the second page would stay under half full and only optional lines need
    to go.
  - Roles may continue across a page break between bullets; a role's title never ends a page.
- **Deterministic fallback.** When Claude isn't available, the fallback adapts the headline, drops the side
  role and adds verified facts as optional bullets. It reorders but never rewrites.
**Trade-offs.**
- Page 2 can only be filled with verified material. With today's knowledge base, a CV runs about 1.3 pages at
  normal spacing and is shown on two pages with the last page 55–70% full. More facts in the profile fill it
  further.
- The prompt is longer (about 14k characters plus the job description).
