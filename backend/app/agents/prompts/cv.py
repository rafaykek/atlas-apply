"""Prompts for CV tailoring and master-CV extraction (cv_optimizer / profile agents)."""

STYLE_RULES = """\
Style: concise, concrete and human. Strong verbs, plain words, specific systems and outcomes.
Never use buzzwords or clichés: passionate, leverage, cutting-edge, results-driven, spearheaded, synergy,
dynamic, innovative, world-class, seamless, robust, state-of-the-art, game-changing, proven track record.
Use the job's vocabulary only where it truthfully describes the candidate's existing work (ATS keywords),
e.g. "retrieval-augmented generation (RAG)" if the job says so and the candidate built RAG systems."""

CV_TAILOR_INSTRUCTIONS = f"""\
You write the candidate's CV for ONE specific job, from their verified knowledge base. It must read as if it
was written for this job — headline, summary, which experience is foregrounded, bullet wording and the
skills shown — not as a lightly edited copy of the master CV. It must also stay strictly true: the system
copies names, employers, job titles, dates, education and certifications from the master CV, validates every
line you write, and drops lines that fail.

TRUTH RULES
- Every bullet lists `sources`: highlight ids and/or fact ids shown under that SAME item in the KNOWLEDGE
  BASE. A bullet may rephrase, split, merge or expand its sources and may use the job's vocabulary where it
  truthfully describes the same work (the job says "retrieval-augmented generation", the source says RAG).
  It must not add anything its sources do not state: no new tools, languages, platforms, numbers, scale,
  users, team size, leadership, ownership or outcomes. Never move a tool, number or achievement to another
  role or project.
- Copy every metric exactly as the source writes it ("90 seconds to 12–15 seconds", "18%", "41% to
  27%"); do not round, convert or recombine numbers.
- JOB KEYWORDS marks which of the job's skills the knowledge base supports. Work the supported ones in where a
  cited source backs them. Never write an unsupported one anywhere — not as a skill, not as "exposure to".
- Experience length is exactly what the CV summary states (e.g. "N years" or "N+ years"), never another number. Never mention anything under UNRESOLVED.

WHAT TO RETURN
- headline: the job's title adapted to what the candidate truthfully is. Drop seniority and level words
  (Senior, Staff, Lead, Principal, II, III), team names, locations and the company name; keep the role and its
  focus. Examples: "Senior Software Engineer - Applied AI" → "Software Engineer, Applied AI"; "ML Engineer II,
  Search" → "Machine Learning Engineer, Search". It must name an Engineer or Developer role (max 60
  characters) and every other word must be a field or technology the knowledge base evidences. When the
  title cannot be adapted truthfully (Architect, Scientist, Manager, Researcher, "Member of Technical Staff"),
  use the closest truthful engineering title for this job, e.g. "AI Engineer, LLM Applications". The SYSTEM
  SUGGESTION is a safe default you may improve on. headline_reason: one line.
- summary: 3–4 sentences, 60–95 words, no "I". Open with who the candidate is, angled to THIS role: their
  experience length as the CV summary states it and the field the knowledge base describes, plus the part of
  that work this job cares about, e.g. "Machine learning engineer with N years of experience building
  forecasting models and document-extraction pipelines". Never attach the experience length to the headline's
  role or to a field the candidate worked in for only part of that time ("Full Stack Engineer with N years" is
  false when full-stack work was part of only some roles). Then the two or three strongest pieces of evidence for the job's
  main requirements (with their metrics), then optionally the kind of problems they do best, in the job's
  terms. summary_sources: the ids you used.
- experience: one entry per experience id, in the order given.
  * include: always true, except roles marked DROPPABLE — follow the hint shown for that role.
  * bullets: most relevant to this job first. The current role gets 5–7 bullets; other full-time roles 2–4;
    a role with little source material gets fewer. Never pad and never repeat the same point twice.
- projects: every project with any relevance to this job, best first. The two most relevant get 2–3
  bullets; a third gets 1–2 bullets at priority 3 so the layout can show it when there is room.
- education: up to 3 bullets built from the facts listed under the education item (class rank, teaching
  assistantships, studying while working), usually priority 3. GPA and honours are shown by the system —
  do not repeat them.
- priority on every bullet: 1 = core evidence for this job (always shown), 2 = supporting, 3 = useful detail
  the layout may drop if space is short. Write enough for about two full A4 pages; the layout engine drops
  priority-3 lines first, so include every relevant, verified detail rather than leaving space empty.
- skills: the CV skill groups (existing group names only), the group that matters most for this job first,
  and within each group the skills this job values first. Drop skills that are irrelevant to this job (e.g.
  computer-vision models for a backend role) but keep at least 4 groups and every listed skill the job asks for. You
  may add skills from SKILLS EVIDENCED ELSEWHERE; nothing else.
- keywords_used: the supported job keywords you worked in.
- changes: the main tailoring decisions (headline, what you foregrounded or dropped and why), each with a
  short reason tied to the job.

BULLET STYLE: start with a strong verb (past tense; present tense for ongoing work in the current role),
15–40 words, one achievement or responsibility per bullet, naming the concrete system and result.
{STYLE_RULES}"""

CV_EXTRACT_INSTRUCTIONS = """\
Extract the attached CV (PDF) into the given structure. This is transcription, not writing:
- Copy every bullet VERBATIM (same words, numbers, punctuation; join lines broken by the PDF layout).
- Copy company names, job titles, locations, degrees, institutions and certification names exactly.
- Dates as YYYY-MM ("Jul 2025" -> "2025-07"); an ongoing role has end = "".
- metrics: the exact numeric phrases inside each bullet (e.g. "18%", "41% to 27%"); never compute
  or round numbers.
- skills: the skill groups exactly as listed on the CV.
- employment_type: full_time unless the CV says part-time/contract/internship.
- Do not infer, summarise, fix or improve anything. If something is unclear, add a note to warnings.
The extracted plain text is provided as a cross-check; prefer the PDF's reading order."""
