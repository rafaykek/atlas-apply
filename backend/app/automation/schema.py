"""Shared contract between application *preparation* (CV/answers) and *submission* (browser automation).

``Application.questions`` stores a list of ``PreparedAnswer.model_dump(mode="json")``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

FieldType = Literal[
    "text", "textarea", "email", "tel", "url", "select", "multiselect", "radio", "checkbox", "file", "date",
    "number", "hidden", "unknown",
]

# Keys for well-known fields that are answered deterministically from the profile.
STANDARD_KEYS = {
    "first_name", "last_name", "full_name", "preferred_name", "email", "phone", "location", "city", "country",
    "linkedin", "github", "website", "portfolio", "resume", "cover_letter", "current_company", "current_title",
    "years_experience", "salary_expectation", "work_authorization", "requires_sponsorship", "willing_to_relocate",
    "start_date", "notice_period", "how_did_you_hear", "pronouns", "gender", "race_ethnicity", "veteran_status",
    "disability_status", "privacy_consent", "education_degree", "education_school", "referral",
}


class FormField(BaseModel):
    id: str  # stable within the form (ATS question id / input name / label slug)
    label: str
    type: FieldType = "text"
    required: bool = False
    options: list[str] = Field(default_factory=list)
    description: str | None = None
    kind: Literal["standard", "custom", "eeo", "document", "consent"] = "custom"
    standard_key: str | None = None  # one of STANDARD_KEYS when recognised
    # How the submitter locates the control: any of {"name", "css", "label", "ats_question_id", "xpath"}
    field_ref: dict[str, Any] = Field(default_factory=dict)


class PreparedAnswer(FormField):
    answer: str | list[str] | None = None
    answer_source: Literal["profile", "answer_bank", "llm", "document", "user", "default"] | None = None
    provenance: str | None = None  # e.g. "cv:v1 basics.email", "answer_bank:salary_expectation:DE"
    confidence: float | None = None  # 0-1
    needs_user_input: bool = False  # True -> blocks approval until the user answers
    sensitive: bool = False  # legal declaration, EEO, salary, work authorisation
    note: str | None = None  # why the agent answered this way / what it needs
    # Normalised, cross-application key for the answer bank (e.g. "salary_expectation:DE:EUR",
    # "work_authorization:GB", "why_company"). Unanswered questions with the same key are asked ONCE:
    # HumanRequest.dedupe_key = f"answer:{answer_key}", HumanRequest.answer_target = f"bank:{answer_key}".
    # One-off questions use answer_target = f"application:{application_id}:field:{field_id}".
    answer_key: str | None = None


class FormSchema(BaseModel):
    """Result of inspecting an application form (API or browser)."""

    url: str
    method: str  # SubmissionMethod value
    fields: list[FormField]
    accepts_cover_letter: bool = False
    requires_account: bool = False  # e.g. Workday: candidate account needed -> human step
    has_captcha: bool = False
    notes: list[str] = Field(default_factory=list)
