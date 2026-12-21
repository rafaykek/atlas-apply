"""Role fit: keyword overlap alone must not put off-track roles at the top of the ranking."""

from __future__ import annotations

import pytest

from app.core.settings_store import CompensationPrefs, ScoringPrefs, SearchPrefs
from app.intel.roles import is_relevant_title
from app.intel.scoring import WEAK_FIT_GATE, compute_priority, role_fit
from app.models import Job


@pytest.mark.parametrize("title", [
    "Senior Value Engineer - Supply Chain", "HIL Engineer — Huracan Rocket Engine", "Design Engineer (f/m/x)",
    "Salesforce Developer (UI/UX) 12 Month FTC", "Technical Support Engineer", "GTM Engineer",
    "IT Operations Engineer",
])
def test_off_track_roles_score_low(title: str) -> None:
    assert role_fit(title)[0] <= 30


@pytest.mark.parametrize("title,minimum", [
    ("Applied AI Engineer", 100), ("AI Engineer", 100), ("LLM Engineer", 100),
    ("Senior Platform Engineer, Agentic Infrastructure", 85), ("Member of Technical Staff, Machine Learning", 90),
    ("Internal Context Engineer", 85), ("Backend Engineer (all genders)", 75), ("Software Engineer", 70),
    ("Lead Solutions Architect - Generative AI", 85),
])
def test_on_track_roles_score_high(title: str, minimum: float) -> None:
    assert role_fit(title)[0] >= minimum


def test_placeholder_postings_are_filtered() -> None:
    assert is_relevant_title("TEST Software Engineer - Front End - L5", SearchPrefs()) == (
        False, "frontend", "placeholder / test posting")
    assert is_relevant_title("AI Engineer (do not apply)", SearchPrefs())[0] is False
    assert is_relevant_title("Applied AI Engineer", SearchPrefs())[0] is True


def test_weak_fit_cannot_reach_high_priority_through_category() -> None:
    scoring = ScoringPrefs()
    job = Job(title="GTM Engineer", category="relocation_visa", is_active=True, scam_risk="low",
              salary_usd_annual_min=150_000, countries=["DE"])
    priority, breakdown = compute_priority(job, WEAK_FIT_GATE - 6, scoring, CompensationPrefs(), None)
    assert priority < scoring.high_priority_min
    assert any("weak fit" in n for n in breakdown["notes"])


def test_space_and_flight_software_roles_are_off_track() -> None:
    for title in ("Lead Flight Software Engineer", "GNC Senior Engineer-Lander", "Spacecraft Software Engineer"):
        score, _ = role_fit(title)
        assert score < 40, (title, score)
    assert role_fit("Senior Software Engineer (Agentic Search)")[0] >= 85
