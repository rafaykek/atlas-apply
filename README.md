# Atlas Apply — autonomous job search, built for relocation

Atlas Apply finds international roles that can get you relocated with visa sponsorship, or paid internationally while
remote. It checks whether each job is actually open to you and ranks jobs by what you care about. It researches
companies and the people who hire, prepares a tailored CV, cover letter and form answers for every application,
and keeps the whole pipeline moving. It works on its own and stops only for the decisions that are yours:
**nothing is submitted or sent without your approval.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB.svg)
![React 19](https://img.shields.io/badge/react-19-61DAFB.svg)
![Runs on Claude Code](https://img.shields.io/badge/LLM-Claude%20Code%20subscription-D97757.svg)

![Atlas Apply overview: jobs discovered, relocation roles, applications awaiting approval, discovery chart](docs/screenshots/01-overview.png)

- **Design decisions:** [DECISIONS.md](DECISIONS.md).
  **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). **REST API:** [docs/API.md](docs/API.md).

## Quick start (macOS, Apple Silicon)

Requirements: Python ≥ 3.12, Node ≥ 20 with pnpm (or npm), Homebrew `postgresql@17` (optional; SQLite works
without it).

```bash
make setup-pg     # or: make setup   (SQLite). Creates .env with generated secrets, installs Chromium, migrates
make run          # → http://localhost:8000        (development with hot reload: make dev → http://localhost:5173)
```

On first visit, create your account. The one-time `SETUP_TOKEN` is printed by setup and stored in `.env`. The
dashboard opens on **Overview**. A fresh install starts with a fictional example candidate (Zainab Hashmi) so you
can look around. To use your own profile, upload your CV in the dashboard, or put your knowledge base in
`data/candidate/profile.json` and your CV in `data/candidate/master_cv_v1.pdf` before the first run. Everything
in `data/` stays on your machine and is ignored by git. Questions about details Atlas Apply can't confirm from your CV
wait in the **Approval Center**. Atlas Apply never guesses those.

### Claude

Nothing to set up if Claude Code is installed and signed in on this machine: Atlas Apply uses it automatically
(`claude -p`, the same sign-in). Each call runs with no tools, except web search and fetch for research.
Calls are isolated from your Claude Code settings, hooks, plugins and memory, and don't appear in your session
history. Usage counts against your Claude plan and shares its limits with your own Claude Code use. The budgets
in **Settings → Budgets & models** cap it ($10/day API-equivalent by default, half of it kept for preparing
applications so background research can't use it up). If a plan limit is reached, work pauses until it resets. If Claude Code signs out, the dashboard says so; run `/login` in Claude Code.

**Atlas Apply never spends real money on Claude.** It runs only through Claude Code signed in with a Claude
subscription. Before calls it checks `claude auth status` and refuses to run if Claude Code is signed in with a
Console account, an API key or a cloud provider. API keys (`ANTHROPIC_API_KEY`, Settings → Integrations) and
`ant auth login` are ignored. The dollar figures in the budgets are API-price equivalents, not charges. One thing
code can't control: if extra usage is turned on for your Claude plan, use beyond the plan's limits may be billed,
so keep it off in your claude.ai settings. See ADR-021.

All agents use `claude-opus-5-5` by default. Model, effort and spending
caps (daily, monthly, per agent, web searches) are set in **Settings → Budgets & models**. Without Claude,
discovery, eligibility rules, heuristic ranking and selection-based CV tailoring still run. AI-only steps
(company research, written explanations, cover letters, custom answers) show "not configured" rather than
producing filler.

### Optional integrations

| Integration | Where | Unlocks |
|---|---|---|
| Gmail IMAP + SMTP (app password) | `.env` or Settings → Integrations | LinkedIn / Indeed / Wellfound / Otta via your own job-alert emails; reply detection; sending approved follow-ups |
| Telegram bot | Settings → Integrations | push notifications (approval needed, interview, offer, CAPTCHA) |
| Hunter.io | Settings → Integrations | email pattern lookup; results are labelled *inferred* and never auto-sent |

## Screenshots

The screenshots come from a demo instance seeded with the fictional example candidate and invented companies.

| | |
|---|---|
| ![Relocation list with sponsorship status and sponsor-register badges](docs/screenshots/02-relocation.png) | ![Job page explaining the match score with evidence](docs/screenshots/03-job.png) |
| **Every role checked for visa sponsorship**: read from the posting and cross-checked against public sponsor registers. | **Know why a job fits**: matched skills, gaps and eligibility, quoted from the posting and your CV. |
| ![Tailored CV next to the list of changes and their reasons](docs/screenshots/04-tailored-cv.png) | ![Approval Center with the application queue and readiness checklist](docs/screenshots/05-approvals.png) |
| **A tailored CV with every change explained**: selected and reordered from your real experience, never invented. | **Nothing is sent until you approve it**: CV, cover letter, answers and a readiness check in one place. |

## How it works

```
discover (APIs, feeds, career pages, job-alert email) → dedupe → qualify (eligibility, sponsorship, salary, scam
and injection checks) → score (fit + objective-weighted priority) → research company + contacts → prepare
application (tailored CV, cover letter, form answers, QA) → Approval Center → submit (browser; CAPTCHA/MFA → you)
→ follow-ups after 5 and 10 business days → replies and interviews tracked
```

- **Ranking follows your goals.** Category (relocation with visa → remote-to-relocation → international remote
  open to Pakistan → contractor → …), compensation in USD terms, fit, company quality and freshness are weighted
  and editable in Settings → Scoring. A remote role paying USD 2k does not outrank a relocation role paying EUR 75k.
- **Lower competition ranks higher.** Each job gets an estimated competition level with its reasons
  (household-name employer, worldwide remote, posted on public job boards, entry-level title). Lesser-known
  employers rank above famous names at the same fit. Famous names stay in the list, just lower; the lists of
  famous employers are editable, and the Jobs page can filter and sort by competition.
- **Fit gates the ranking.** A role-fit dimension compares the role family in the title with your AI-engineering
  track, so sales, design, hardware or flight-software roles at a sponsor don't rise just because the
  sponsorship is good. A weak match (below 56) can't be lifted to high priority by category alone.
- **Automatic drafting is bounded.** Applications are prepared automatically only when priority ≥ 72 *and* match
  ≥ 75. There are at most 15 per day, of which at most 5 may be high-competition roles, and at most 2 open
  applications per company (Settings → Scoring / Automation). You can prepare any other job by hand.
  Job alerts are limited to 8 urgent pushes a day; the rest wait quietly in Notifications.
- **Apply where the employer takes applications.** Listings from aggregators (Arbeitnow, Himalayas, Remotive, …)
  are followed to the employer's ATS page (Ashby, Greenhouse, Lever, …). If that can't be found, or the page
  isn't a real application form, the application is marked *apply manually* and never filled in.
- **No fabrication.** Each tailored CV is written for its job (headline, summary, bullets, skill order) from
  your master CV and knowledge base. Every line cites its source and is checked in code: numbers, technologies
  per role, verbatim metrics, and no job keyword your profile doesn't support. Employers, titles and dates are
  copied from the master. The PDF is fitted so the last page isn't left mostly empty (ADR-022). Legal and eligibility answers (work authorisation, sponsorship, declarations, EEO)
  come only from answers you gave once in the answer bank.
- **Approval gates are in code, not just the UI.** A submission or email is only possible for an item you
  approved. `submitted` is shown only with captured evidence (confirmation page, screenshot or your attestation).
- **Compliance.** Official APIs and feeds first, robots.txt respected, per-host rate limits. Sites whose terms
  forbid scraping (LinkedIn, Indeed, Wellfound, Otta) are read only from alert emails you receive. Nothing tries
  to get past a CAPTCHA, MFA or sign-in wall; those become tasks for you.
- **Bounded cost.** Hard budgets defer work instead of overspending, and every model call is in the cost ledger
  (Agent Activity → Costs).

## Operations

| Command | |
|---|---|
| `make dev` / `make run` | development (API reload + Vite) / production-style single URL |
| `make test` | offline test suite (no network; never submits or sends anything) |
| `make test-live` | read-only tests against real public job APIs |
| `make backup` | database dump + candidate files + documents → `data/backups/` (keeps 14) |
| `make pg-start` / `make pg-stop` | project-local PostgreSQL (unix socket in `data/pg/run`, no TCP port) |
| `make migration m="…"` | new Alembic migration after a model change |
| `make service-install` / `make service-uninstall` | start PostgreSQL, API and worker at login (launchd, macOS); logs in `data/logs/` |
| `caffeinate -i make run` | keep the Mac from idle-sleeping while Atlas Apply runs. Atlas Apply only works while the Mac is awake; on battery, macOS sleeps within minutes and work pauses until it wakes |

**Safety switch:** `SUBMISSION_DRY_RUN=true` makes the application agent fill forms and capture a screenshot but
never click the final submit.

### Docker / cloud

```bash
cp .env.example .env     # set SECRET_KEY, ENCRYPTION_KEY, SETUP_TOKEN (scripts/setup.sh can generate them)
docker compose up -d --build     # API + worker + PostgreSQL → http://localhost:8000
```

The app binds to `127.0.0.1`. For remote access, put a TLS reverse proxy (Caddy or nginx) in front and set
`COOKIE_SECURE=true` and `BASE_URL`. `./data` is bind-mounted, so your CV and generated documents stay on the
host. On Linux hosts, make `./data` writable for UID 10001 or add `user:` to the compose services.

### Security notes

- Secrets live only in `.env` (mode 600) or encrypted in the database (Fernet, `ENCRYPTION_KEY`). **Back up
  `ENCRYPTION_KEY`** in a password manager; without it, stored credentials and the profile can't be decrypted.
  Backups deliberately exclude it.
- Generated documents in `data/` are plain files. Keep FileVault on.
- Job posts, web pages and emails are treated as untrusted input. They can't change agent instructions, and the
  models have no tools that send, submit or pay.
- Links in job posts, pages and emails can only reach public internet addresses. Atlas Apply won't fetch or open
  anything on this computer or your local network (`ALLOW_PRIVATE_NETWORK` turns this off, on purpose only).
- Without `SETUP_TOKEN`, the first account can only be created from a browser on the same computer. Set the token
  for Docker, a server or access through a reverse proxy.

## Project layout

```
backend/app/     api/ (REST) · agents/ (task handlers) · orchestrator/ (queue, worker, scheduler, pipeline)
                 sources/ (job sources) · intel/ (eligibility, scoring, sponsor registers, FX) · llm/ (Claude)
                 documents/ (CV/cover letter rendering) · automation/ (browser forms) · integrations/ · profile/
backend/tests/   offline tests (+ `live` marker), mock ATS for submission tests
frontend/        Vite + React dashboard
scripts/         setup · dev · run · pg-local · backup
data/            your data (git-ignored): CV versions, documents, database, browser profile, logs, backups
```

## License

[MIT](LICENSE). Atlas Apply is provided as is. You're responsible for how you use it and for
following the terms of the job sites and employers it contacts on your behalf.
