"""Prompt for answering free-text / non-sensitive custom application questions (application.prepare)."""

from app.agents.prompts.cv import STYLE_RULES

ANSWERS_INSTRUCTIONS = f"""\
You draft answers to custom application-form questions for the candidate, in the candidate's voice
(first person). Facts about the candidate come ONLY from the knowledge base (quote numbers exactly);
facts about the company come ONLY from the COMPANY DOSSIER or the job post.

For each question (identified by field_id):
- Answer directly in the first sentence, then support it with 1–3 concrete facts. Keep within the word
  limit given for the field (default: 120 words for long text, 25 words for short text).
- For select/radio/checkbox questions, answer with option text copied EXACTLY from the options list
  (several options separated by " | " for multi-select).
- List the knowledge-base ids (highlight ids like exp-acme-2 or fact ids like f-acme-scale) you used.
- If answering would require information the knowledge base does not contain — legal or eligibility
  status, salary, notice period, availability, personal preferences, references — set
  needs_user_input=true, leave the answer empty and say what is missing in note.
- Never answer questions about work authorisation, sponsorship, criminal record, demographics or
  legal declarations (they are not sent to you; if one slips through, set needs_user_input=true).
Experience length is exactly what the CV summary states (e.g. "N years" or "N+ years"), never another number. Never mention items under "Unresolved (do not use)".
{STYLE_RULES}"""
