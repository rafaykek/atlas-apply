"""Request bodies. Optional members distinguish "not sent" from ``null`` via ``model_fields_set``."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.profile.schema import ProfileData


class StrictBody(BaseModel):
    # Unknown members are ignored (the SPA may echo whole objects back); known ones are validated.
    model_config = ConfigDict(extra="ignore")


class JobPatch(StrictBody):
    stage: Literal["skipped", "qualified", "high_priority"] | None = None
    notes: str | None = Field(default=None, max_length=20000)
    user_rating: Literal[-1, 0, 1] | None = None


class CompanyCreate(StrictBody):
    name: str | None = Field(default=None, max_length=300)
    website: str | None = Field(default=None, max_length=500)
    careers_url: str | None = Field(default=None, max_length=500)
    ats_type: str | None = Field(default=None, max_length=40)
    ats_slug: str | None = Field(default=None, max_length=200)


class CompanyPatch(StrictBody):
    track_jobs: bool | None = None
    notes: str | None = Field(default=None, max_length=20000)
    ats_type: str | None = Field(default=None, max_length=40)
    ats_slug: str | None = Field(default=None, max_length=200)


class ContactCreate(StrictBody):
    company_id: int
    name: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=300)
    role_category: str | None = None
    linkedin_url: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=320)  # validated in the endpoint ("" = none)
    notes: str | None = Field(default=None, max_length=20000)


class ContactPatch(StrictBody):
    crm_stage: str | None = None
    do_not_contact: bool | None = None
    notes: str | None = Field(default=None, max_length=20000)
    email: str | None = Field(default=None, max_length=320)  # validated in the endpoint ("" = clear)
    title: str | None = Field(default=None, max_length=300)


class DraftOutreachIn(StrictBody):
    job_id: int | None = None
    kind: str | None = None


class AnswerEdit(BaseModel):
    id: str
    answer: str | list[str]


class ApplicationPatch(StrictBody):
    status: str | None = None
    notes: str | None = Field(default=None, max_length=20000)
    outcome_notes: str | None = Field(default=None, max_length=20000)
    answers: list[AnswerEdit] | None = None


class ReasonIn(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


class RegenerateIn(StrictBody):
    what: Literal["cv", "cover_letter", "answers", "all"]
    instructions: str | None = Field(default=None, max_length=4000)


class MarkSubmittedIn(StrictBody):
    note: str = Field(min_length=1, max_length=4000)
    confirmation_url: str | None = Field(default=None, max_length=1000)


class BulkIn(StrictBody):
    application_ids: list[int] | None = None
    outreach_ids: list[int] | None = None
    action: Literal["approve", "reject", "pause"]


class AnswerIn(StrictBody):
    answer: str = Field(min_length=1, max_length=10000)
    remember: bool | None = None


class OutreachPatch(StrictBody):
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=50000)
    to_address: str | None = Field(default=None, max_length=320)  # validated in the endpoint


class DocumentPatch(StrictBody):
    text: str | None = None
    content: dict[str, Any] | None = None
    status: Literal["draft", "approved", "rejected"] | None = None


class ProfilePut(StrictBody):
    data: ProfileData
    reason: str = Field(min_length=1, max_length=1000)


class AnswerBankIn(StrictBody):
    key: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=10000)


class EnabledIn(StrictBody):
    enabled: bool


class IntegrationPut(StrictBody):
    values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    enabled: bool | None = None
