"""Prompts for cover letters and other supporting documents (documents.generate)."""

from app.agents.prompts.cv import STYLE_RULES

COMMON_RULES = f"""\
Facts about the candidate come ONLY from the knowledge base; quote numbers exactly as written there.
Facts about the company come ONLY from the COMPANY DOSSIER or the job post — never from memory; if the
dossier is empty, anchor on what the job post says. Experience length is exactly what the CV summary states (e.g. "N years" or "N+ years"). Never mention items
under "Unresolved (do not use)". Do not claim timezone overlap, availability, start dates, salary, visa
status or work authorisation unless LOGISTICS states it. No flattery, no generic openers ("I am writing
to express my interest"), no "perfect fit", no "excited to apply", no "hit the ground running".
{STYLE_RULES}
Return the paragraphs only (no salutation or sign-off inside them), plus the knowledge-base ids
(highlight/fact ids) and dossier points you used."""

KIND_INSTRUCTIONS = {
    "cover_letter": """\
Write a cover letter in the candidate's voice (first person).
Length: 220–330 words in 3–4 short paragraphs.
1) Why this role at this company: one specific, evidenced point about their product, customers or
   engineering direction.
2) The 2–3 achievements most relevant to the job, with metrics quoted exactly.
3) How that experience maps to the team's stated problems or requirements.
4) Logistics from LOGISTICS (honest location / relocation / remote statement) and a one-line close.""",
    "motivation_letter": """\
Write a motivation letter (European style) in the candidate's voice (first person).
Length: 300–450 words in 4–5 paragraphs: motivation for the field and this company (evidenced), the most
relevant experience with exact metrics, what the candidate wants to build there, the relocation plan from
LOGISTICS (honest, no promises about visas), and a short close.""",
    "technical_intro": """\
Write a short technical introduction the candidate can send to an engineer or hiring manager (first person).
Length: 120–200 words, 2–3 paragraphs: what the candidate builds today (concrete systems, stack), one or
two results with exact metrics, and one sentence on why this team's work is relevant (from the dossier/job).""",
    "bio": """\
Write a professional bio in the third person ("<first name> builds ...").
Length: 60–110 words, one paragraph: current role and product, focus areas, 1–2 concrete results with
exact metrics, education in one clause.""",
    "questionnaire": """\
Answer each question in the candidate's voice (first person), using only the knowledge base.
Respect any word/character limit stated in the question; otherwise max 150 words per answer. If a question
needs information the knowledge base does not contain (legal status, salary, availability, personal
preferences), set needs_user_input=true and leave the answer empty.""",
    "salary_response": """\
Write a brief, polite reply (2–4 sentences, first person) stating the candidate's salary expectation.
Use ONLY the figure(s) given under APPROVED SALARY ANSWER, verbatim. Do not add ranges, numbers,
benefits demands or justifications that are not in that answer.""",
}

LENGTH_LIMITS = {
    "cover_letter": (220, 330),
    "motivation_letter": (300, 450),
    "technical_intro": (120, 200),
    "bio": (60, 110),
    "salary_response": (15, 90),
}
