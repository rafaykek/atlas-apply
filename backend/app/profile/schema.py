"""Candidate knowledge-base schema.

``CVData`` is the canonical structured CV (one per master CV version). ``ProfileData`` is the verified
knowledge base used by every agent: the current CV plus additional *sourced* facts, application
defaults, a reusable answer bank and outstanding confirmations.

Provenance values (``source``):
* ``cv:v<N>``        — stated on master CV version N
* ``user_brief``     — stated by the user directly (setup brief or profile import)
* ``user_confirmed`` — answered/confirmed by the user in the dashboard
Nothing else is allowed into the knowledge base; agents may only rephrase/select these facts.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class Link(BaseModel):
    label: str
    url: str


class Basics(BaseModel):
    name: str
    headline: str = ""
    city: str = ""
    country: str = ""
    email: str = ""
    phone: str = ""
    links: list[Link] = Field(default_factory=list)


class Highlight(BaseModel):
    id: str
    text: str
    skills: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)  # verbatim metric strings, e.g. "300 seconds to 50–70 seconds"
    source: str = "cv:v1"


class Experience(BaseModel):
    id: str
    company: str
    company_aliases: list[str] = Field(default_factory=list)
    title: str
    location: str = ""
    start: str  # YYYY-MM
    end: str | None = None  # YYYY-MM, None = present
    employment_type: str = "full_time"
    context: str = ""  # one-line description of the employer/product (sourced)
    highlights: list[Highlight] = Field(default_factory=list)
    tech: list[str] = Field(default_factory=list)
    source: str = "cv:v1"


class Education(BaseModel):
    id: str
    institution: str
    degree: str
    location: str = ""
    start: str = ""
    end: str = ""
    gpa: str | None = None
    honors: list[str] = Field(default_factory=list)
    highlights: list[Highlight] = Field(default_factory=list)
    source: str = "cv:v1"


class Project(BaseModel):
    id: str
    name: str
    context: str = ""  # e.g. "Final-year project", "Personal project", "Hackathon"
    url: str | None = None
    highlights: list[Highlight] = Field(default_factory=list)
    tech: list[str] = Field(default_factory=list)
    source: str = "cv:v1"


class SkillGroup(BaseModel):
    name: str
    skills: list[str]


class Certification(BaseModel):
    name: str
    issuer: str
    date: str = ""
    credential_id: str | None = None
    url: str | None = None


class CVData(BaseModel):
    basics: Basics
    summary: str = ""
    skills: list[SkillGroup] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    section_order: list[str] = Field(
        default_factory=lambda: ["summary", "skills", "experience", "projects", "education", "certifications"]
    )


class Fact(BaseModel):
    """A verified statement not (fully) present on the CV, usable by agents with its source."""

    id: str
    text: str
    relates_to: str | None = None  # experience/project/education id
    tags: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    source: str = "user_brief"
    usable_in_documents: bool = True


class Confirmation(BaseModel):
    """Inconsistency or gap the user should resolve once (surfaced as a HumanRequest)."""

    id: str
    question: str
    why: str
    blocking: bool = False  # True -> agents must not use the related fact until resolved
    answer: str | None = None


class ApplicationDefaults(BaseModel):
    """Answers to standard application questions. ``None`` means unknown: the application agent must
    ask the user instead of guessing (legal/eligibility answers are never inferred)."""

    citizenships: list[str] | None = None
    current_country: str = "Pakistan"
    current_city: str = ""
    work_authorizations: list[str] | None = None  # countries where the candidate already has work rights
    requires_sponsorship_outside_pakistan: bool | None = None
    willing_to_relocate: bool | None = True  # stated objective in the brief
    relocation_countries: list[str] = Field(default_factory=list)
    open_to_remote: bool = True
    notice_period: str | None = None
    earliest_start_date: str | None = None
    salary_expectation_notes: str | None = None
    # EEO / demographic questions: always "Prefer not to say" unless the user sets otherwise
    eeo_default: str = "Decline to self-identify"
    pronouns: str | None = None
    how_did_you_hear_default: str = "Company careers page"


class AnswerBankEntry(BaseModel):
    key: str  # normalised question key, e.g. "salary_expectation:DE" or "why_relocate"
    question: str
    answer: str
    source: str = "user_confirmed"
    updated_at: str | None = None


class ProfileData(BaseModel):
    cv: CVData
    facts: list[Fact] = Field(default_factory=list)
    application_defaults: ApplicationDefaults = Field(default_factory=ApplicationDefaults)
    answer_bank: list[AnswerBankEntry] = Field(default_factory=list)
    confirmations: list[Confirmation] = Field(default_factory=list)
    positioning: dict[str, Any] = Field(default_factory=dict)  # target roles / interests (from brief)
