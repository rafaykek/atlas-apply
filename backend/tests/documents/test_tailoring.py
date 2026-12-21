"""Tailoring rules: truthful headlines, roles that may be left out, job keywords vs the knowledge base."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.documents.tailoring import (
    droppable_role_ids,
    headline_from_job_title,
    headline_problems,
    job_values_teaching,
    kb_titles,
    keyword_coverage,
    keyword_support,
    profile_headline_terms,
    unsupported_mentions,
)
from app.documents.validation import build_kb_context
from app.profile.schema import Experience
from app.profile.service import get_profile


@pytest.fixture()
def kb_terms():
    profile = get_profile()
    return profile, profile_headline_terms(profile), kb_titles(profile.cv)


@pytest.mark.parametrize(("title", "expected"), [
    ("Software Engineer - Applied AI", "Software Engineer, Applied AI"),
    ("Senior Software Engineer (Golang) - Card Acquiring", "Software Engineer"),
    ("Senior Machine Learning Engineer: ML Recall / Search", "Machine Learning Engineer, Search"),
    ("Machine Learning Engineer II", "Machine Learning Engineer"),
    ("Backend Engineer (all genders)", "Backend Engineer"),
    ("Golang Backend Engineer", "Backend Engineer"),
    ("Full-Stack Developer", "Full-Stack Developer"),
    ("Staff AI Engineer, Remote", "AI Engineer"),
    ("Applied AI Architect, Partnerships", None),
    ("Member of Technical Staff - GPU Infrastructure", None),
    ("Research Scientist", None),
])
def test_headline_from_job_title(kb_terms, title, expected):
    _, terms, titles = kb_terms
    assert headline_from_job_title(title, allowed_terms=terms, kb_titles=titles) == expected


@pytest.mark.parametrize(("headline", "problem"), [
    ("Senior AI Engineer", "level or role"),
    ("Lead Software Engineer", "level or role"),
    ("AI Solutions Architect", "Engineer or Developer"),
    ("Go Backend Engineer", "not evidenced"),
    ("Kotlin Developer", "not evidenced"),
    ("AI Engineer | LLM | RAG | Agents", "keyword list"),
    ("Software Engineer, Applied AI, LLMs, Agents", "keyword list"),
    ("Applied AI Engineer at Acme", "employer"),
    ("Software Engineer specialising in production-grade generative AI agent platforms", "longer than"),
])
def test_headline_problems(kb_terms, headline, problem):
    _, terms, titles = kb_terms
    problems = headline_problems(headline, allowed_terms=terms, company="Acme", kb_titles=titles)
    assert any(problem in p for p in problems), problems


@pytest.mark.parametrize("headline", ["Applied AI Engineer", "Machine Learning Engineer, Search",
                                      "LangGraph Developer", "Software Engineer, AI", "AI Engineer, LLM Agents"])
def test_truthful_headlines_pass(kb_terms, headline):
    _, terms, titles = kb_terms
    assert headline_problems(headline, allowed_terms=terms, company="Acme", kb_titles=titles) == []


def test_side_role_overlapping_full_time_work_is_droppable():
    cv = get_profile().cv
    assert droppable_role_ids(cv) == {"exp-codecollective"}
    # a part-time role that does not overlap full-time work leaves a gap if removed: never droppable
    lone = cv.model_copy(update={"experience": [
        Experience(id="a", company="A", title="Engineer", start="2023-01", end="2023-12"),
        Experience(id="b", company="B", title="Instructor", start="2024-01", end="2024-06", employment_type="part_time"),
    ]})
    assert droppable_role_ids(lone) == set()


def test_job_values_teaching_only_for_teaching_or_customer_facing_work():
    def job(title, desc):
        return SimpleNamespace(title=title, description_text=desc)

    assert job_values_teaching(job("Solutions Engineer", "Help customers adopt our APIs."))
    assert job_values_teaching(job("Applied AI Engineer", "Run technical workshops and hackathons."))
    assert job_values_teaching(job("Developer Advocate", "Write tutorials."))
    assert not job_values_teaching(job("Backend Engineer", "Build services. Bachelor's degree in education or CS."))
    assert not job_values_teaching(job("ML Engineer", "Model training at scale; care about developer experience."))


def test_keyword_support_and_mentions():
    profile = get_profile()
    kb = build_kb_context(profile)
    job = SimpleNamespace(skills_required=["Go", "Python", "AI Agents", "Machine Learning", "Kotlin", "SQL",
                                           "Distributed Systems"], skills_nice=["JAX", "LLM"])
    supported, unsupported = keyword_support(job, kb.corpus)
    assert set(supported) == {"Python", "AI Agents", "Machine Learning", "SQL", "LLM"}
    assert set(unsupported) == {"Go", "Kotlin", "Distributed Systems", "JAX"}
    assert unsupported_mentions("Built services in Go on Kubernetes.", unsupported) == ["Go"]
    assert unsupported_mentions("Agents that go further.", unsupported) == []  # short keywords only as written
    assert unsupported_mentions("Built going concerns with good tooling.", unsupported) == []
    present, missing = keyword_coverage("Python services for LLM agents.", supported)
    assert set(present) == {"Python", "LLM", "AI Agents"} and set(missing) == {"Machine Learning", "SQL"}
