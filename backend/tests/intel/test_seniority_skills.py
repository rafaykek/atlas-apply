"""Seniority, years-of-experience, education and skill extraction."""

from __future__ import annotations

import pytest

from app.intel import seniority, skills
from app.models.enums import Seniority


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior AI Engineer", Seniority.SENIOR),
        ("Sr. Machine Learning Engineer", Seniority.SENIOR),
        ("Junior Python Developer", Seniority.JUNIOR),
        ("Software Engineer I", Seniority.JUNIOR),
        ("Software Engineer II", Seniority.MID),
        ("Mid-level Backend Engineer", Seniority.MID),
        ("Staff ML Engineer", Seniority.STAFF),
        ("Principal Engineer, AI Platform", Seniority.PRINCIPAL),
        ("Lead AI Engineer", Seniority.LEAD),
        ("Head of AI", Seniority.MANAGER),
        ("Engineering Manager, LLM Platform", Seniority.MANAGER),
        ("Machine Learning Intern", Seniority.INTERN),
        ("AI/ML Engineer", Seniority.UNKNOWN),
        ("Applied AI Engineer", Seniority.UNKNOWN),
    ],
)
def test_seniority_from_title(title: str, expected: Seniority) -> None:
    assert seniority.seniority_from_title(title) == expected


def test_detect_seniority_falls_back_to_years() -> None:
    assert seniority.detect_seniority("AI Engineer", "", 7) in (Seniority.SENIOR, Seniority.STAFF)
    assert seniority.detect_seniority("AI Engineer", "", 2) in (Seniority.JUNIOR, Seniority.MID)
    assert seniority.detect_seniority("Senior AI Engineer", "", 1) == Seniority.SENIOR  # title wins


@pytest.mark.parametrize(
    ("text", "minimum", "maximum"),
    [
        ("3+ years of experience building production ML systems", 3, None),
        ("You have 2-4 years of professional Python experience.", 2, 4),
        ("Minimum of 5 years experience in backend development", 5, None),
        ("At least three years of hands-on experience with LLMs", 3, None),
        ("5–7 yrs of software engineering experience", 5, 7),
        ("Founded 10 years ago, we now serve 2M users.", None, None),
        ("Equity vests over 4 years.", None, None),
        ("", None, None),
    ],
)
def test_extract_years(text: str, minimum: float | None, maximum: float | None) -> None:
    req = seniority.extract_years_experience(text)
    assert req.min == minimum and req.max == maximum
    if minimum is not None:
        assert req.quote and req.quote in text


@pytest.mark.parametrize(
    ("text", "level", "required"),
    [
        ("PhD in Computer Science or a related field is required.", "phd", True),
        ("A PhD in machine learning is a plus.", "phd", False),
        ("BS, MS or PhD in Computer Science", "bachelors", True),
        ("Master's degree in CS or equivalent experience", "masters", False),  # equivalent experience accepted
        ("We care about skills, not degrees.", None, False),
    ],
)
def test_extract_education(text: str, level: str | None, required: bool) -> None:
    edu = seniority.extract_education(text)
    assert edu.level == level
    if level:
        assert edu.required == required


DESCRIPTION = """About the role
You will build LLM agents and retrieval pipelines for enterprise customers.

Requirements:
- 3+ years of experience with Python
- Experience with LangGraph or LangChain and the OpenAI / Anthropic APIs
- Experience with PostgreSQL and Docker
- Familiarity with RAG and vector databases (pgvector, Pinecone)

Nice to have:
- Kubernetes
- Experience with Go or Rust
- Terraform
"""


def test_extract_skills_sections() -> None:
    required, nice = skills.extract_skills(DESCRIPTION)
    for s in ("Python", "LangGraph", "LangChain", "PostgreSQL", "Docker", "RAG"):
        assert s in required, s
    for s in ("Kubernetes", "Go", "Rust", "Terraform"):
        assert s in nice, s
    assert not set(required) & set(nice)


def test_extract_skills_inline_bonus_and_case_sensitivity() -> None:
    required, nice = skills.extract_skills("Requirements: Python, FastAPI. Bonus: GraphQL")
    assert "Python" in required and "FastAPI" in required and "GraphQL" in nice
    # "go" as a verb and "react" as a verb are not skills
    found = skills.find_skills("We go fast and react quickly to customer feedback.")
    assert "Go" not in found and "React" not in found
    assert "React" in skills.find_skills("Frontend in React and TypeScript.")


def test_candidate_skills_and_credit(db) -> None:
    from app.profile.service import get_profile

    have = skills.candidate_skills(get_profile(db))
    assert "Python" in have
    assert {"LangGraph", "MCP"} & have
    assert skills.skill_credit("Python", have) == 1.0
    assert skills.skill_credit("Haskell", have) == 0.0
