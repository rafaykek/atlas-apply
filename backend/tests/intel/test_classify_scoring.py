"""Opportunity classification, heuristic match, priority and recommendation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.settings_store import CompensationPrefs, ScoringPrefs, SearchPrefs
from app.intel import fx
from app.intel.classify import classify_job, detect_employment_type
from app.intel.scoring import MatchResult, compute_priority, heuristic_match, recommendation_for
from app.models.enums import EmploymentType, JobCategory, Recommendation
from app.models.tables import Company, Job

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
SEARCH = SearchPrefs()
SCORING = ScoringPrefs()
COMP = CompensationPrefs()


def make_job(**kw) -> Job:
    fields = dict(
        title="AI Engineer", company_name="Acme", source="greenhouse", source_job_id="1", description_text="",
        location_raw=None, locations=[], countries=[], remote_type="unknown", remote_scope=None,
        pakistan_eligible="unclear", visa_sponsorship="unknown", relocation="unknown", visa_evidence=[],
        relocation_evidence=[], eligibility_evidence=[], employment_type="unknown", seniority="unknown",
        skills_required=[], skills_nice=[], scam_risk="low", risk_flags=[], is_active=True,
        posted_at=NOW - timedelta(days=1), category="unclassified",
    )
    fields.update(kw)
    return Job(**fields)


BERLIN = [{"city": "Berlin", "region": None, "country": "Germany", "country_code": "DE"}]
LONDON = [{"city": "London", "region": "England", "country": "United Kingdom", "country_code": "GB"}]
ISLAMABAD = [{"city": "Islamabad", "region": None, "country": "Pakistan", "country_code": "PK"}]


def test_relocation_visa_with_quote() -> None:
    quote = "We offer visa sponsorship and relocation support"
    job = make_job(locations=BERLIN, countries=["DE"], remote_type="onsite", visa_sponsorship="confirmed",
                   relocation="confirmed", pakistan_eligible="yes",
                   visa_evidence=[{"quote": quote, "source": "description"}], description_text=f"{quote}.")
    category, reason = classify_job(job, None)
    assert category == JobCategory.RELOCATION_VISA
    assert "Berlin (DE)" in reason and quote in reason


def test_remote_restricted_is_not_eligible() -> None:
    job = make_job(remote_type="remote", remote_scope="US only", pakistan_eligible="no",
                   eligibility_evidence=[{"quote": "Remote - US", "source": "location"}])
    category, reason = classify_job(job, None)
    assert category == JobCategory.NOT_ELIGIBLE
    assert reason.startswith("Remote limited to US only") and "Remote - US" in reason


def test_onsite_abroad_without_sponsorship_is_not_eligible() -> None:
    job = make_job(locations=LONDON, countries=["GB"], remote_type="onsite", visa_sponsorship="not_offered",
                   visa_evidence=[{"quote": "We are unable to sponsor visas", "source": "description"}])
    category, reason = classify_job(job, None)
    assert category == JobCategory.NOT_ELIGIBLE and "unable to sponsor" in reason


def test_remote_to_relocation() -> None:
    text = "Start remotely and relocate to our Amsterdam office after six months."
    job = make_job(remote_type="remote", pakistan_eligible="yes", remote_scope="worldwide", description_text=text)
    category, reason = classify_job(job, None)
    assert category == JobCategory.REMOTE_TO_RELOCATION and "relocate to our Amsterdam office" in reason


def test_contractor() -> None:
    text = "This is a 6-month contract engagement, open to contractors worldwide."
    job = make_job(remote_type="remote", pakistan_eligible="yes", remote_scope="worldwide", description_text=text,
                   employment_type="contract")
    category, reason = classify_job(job, None)
    assert category == JobCategory.CONTRACTOR and "contract" in reason.lower()


def test_remote_pk_eligible_and_unclear() -> None:
    job = make_job(remote_type="remote", pakistan_eligible="yes", remote_scope="worldwide",
                   eligibility_evidence=[{"quote": "Remote (Worldwide)", "source": "location"}])
    assert classify_job(job, None) == (JobCategory.REMOTE_PK_ELIGIBLE,
                                       "Remote (worldwide); posting says 'Remote (Worldwide)'")
    job = make_job(remote_type="remote", pakistan_eligible="unclear")
    category, reason = classify_job(job, None)
    assert category == JobCategory.REMOTE_UNCLEAR and "eligibility unclear" in reason


def test_pakistan_local_roles() -> None:
    intl = make_job(locations=ISLAMABAD, countries=["PK"], remote_type="onsite", pakistan_eligible="yes",
                    salary_currency="USD")
    category, reason = classify_job(intl, None)
    assert category == JobCategory.LOCAL_INTL_COMP and "pays in USD" in reason
    local = make_job(locations=ISLAMABAD, countries=["PK"], remote_type="onsite", pakistan_eligible="yes",
                     salary_currency="PKR")
    assert classify_job(local, None)[0] == JobCategory.UNCLASSIFIED
    hq = Company(name="Acme", normalized_name="acme", hq_country="US")
    assert classify_job(local, hq)[0] == JobCategory.LOCAL_INTL_COMP


def test_register_lifts_sponsorship() -> None:
    company = Company(name="Wayve", normalized_name="wayve",
                      sponsor_status={"GB": {"licensed": True, "routes": ["Skilled Worker"], "matched_name": "Wayve"}})
    job = make_job(locations=LONDON, countries=["GB"], remote_type="onsite", relocation="possible",
                   relocation_evidence=[{"quote": "relocation may be possible", "source": "description"}])
    category, reason = classify_job(job, company)
    assert category == JobCategory.RELOCATION_VISA and "licensed UK sponsor (Skilled Worker)" in reason
    # without relocation language the register alone is not enough
    job2 = make_job(locations=LONDON, countries=["GB"], remote_type="onsite")
    category, reason = classify_job(job2, company)
    assert category == JobCategory.UNCLASSIFIED and "licensed UK sponsor" in reason


def test_abroad_nothing_stated() -> None:
    job = make_job(locations=BERLIN, countries=["DE"], remote_type="onsite")
    assert classify_job(job, None) == (JobCategory.UNCLASSIFIED,
                                       "Berlin (DE), onsite; visa sponsorship / relocation not mentioned")


@pytest.mark.parametrize(
    ("title", "text", "raw", "expected"),
    [
        ("AI Engineer", "", {"employmentType": "FullTime"}, EmploymentType.FULL_TIME),
        ("AI Engineer", "", {"commitment": "Contract"}, EmploymentType.CONTRACT),
        ("Freelance LLM Developer", "", {}, EmploymentType.CONTRACT),
        ("AI Engineer", "This is a full-time, permanent position.", {}, EmploymentType.FULL_TIME),
        ("AI Engineer", "Engagement on a B2B contract, 40h/week.", {}, EmploymentType.CONTRACT),
        ("ML Engineering Intern", "", {}, EmploymentType.INTERNSHIP),
        ("AI Engineer", "Build agents.", {}, EmploymentType.UNKNOWN),
    ],
)
def test_detect_employment_type(title: str, text: str, raw: dict, expected: EmploymentType) -> None:
    assert detect_employment_type(title, text, raw) == expected


# ------------------------------------------------------------------------------------------- scoring

STRONG = """We are an AI-native startup building multi-agent systems for enterprise automation.
Requirements:
- 3+ years of experience with Python
- Experience with LangGraph, LLM agents and RAG
- Experience with FastAPI and PostgreSQL; Azure is a plus
"""
WEAK = """Wir suchen einen Embedded Engineer.
Requirements:
- 8+ years of C++ and embedded Linux
- Fluent German is required
- PhD in Electrical Engineering required
"""


def test_heuristic_match_strong_vs_weak(db) -> None:
    from app.profile.service import get_profile

    profile = get_profile(db)
    strong = make_job(title="AI Engineer", description_text=STRONG, skills_required=["Python", "LangGraph", "LLM",
                      "AI Agents", "RAG", "FastAPI", "PostgreSQL"], skills_nice=["Azure"], seniority="mid",
                      years_experience_min=3, remote_type="remote", pakistan_eligible="yes")
    weak = make_job(title="Senior Embedded Engineer", description_text=WEAK, skills_required=["C++", "Embedded Linux"],
                    seniority="senior", years_experience_min=8, education_requirement="PhD (required)",
                    countries=["DE"], locations=BERLIN, remote_type="onsite")
    a = heuristic_match(strong, profile, SEARCH, SCORING.match_weights)
    b = heuristic_match(weak, profile, SEARCH, SCORING.match_weights)
    assert isinstance(a, MatchResult)
    assert a.score >= 75 and b.score <= 45 and a.score > b.score
    assert {d["key"] for d in a.dimensions} == set(SCORING.match_weights)
    assert all({"key", "label", "score", "note"} <= set(d) for d in a.dimensions)
    assert "Python" in a.matched_skills and "LangGraph" in a.matched_skills
    assert "C++" in b.missing_skills
    assert a.strengths and b.concerns and a.summary


def _priority(job: Job, match: float, company: Company | None = None) -> tuple[float, dict]:
    return compute_priority(job, match, SCORING, COMP, company, search=SEARCH, now=NOW)


def test_required_ranking_relocation_beats_low_paid_remote() -> None:
    """90-match remote (PK eligible) at USD 24k/yr must rank below an 85-match relocation+visa role at EUR 75k/yr."""
    rates = fx.static_table()
    remote = make_job(category="remote_pk_eligible", remote_type="remote", pakistan_eligible="yes",
                      salary_min=24_000, salary_max=24_000, salary_currency="USD", salary_period="year",
                      salary_usd_annual_min=24_000, salary_usd_annual_max=24_000)
    eur = fx.to_usd(75_000, "EUR", rates)
    reloc = make_job(category="relocation_visa", countries=["DE"], locations=BERLIN, remote_type="onsite",
                     pakistan_eligible="yes", visa_sponsorship="confirmed", salary_min=75_000, salary_max=75_000,
                     salary_currency="EUR", salary_period="year", salary_usd_annual_min=eur, salary_usd_annual_max=eur)
    p_remote, br_remote = compute_priority(remote, 90, SCORING, COMP, None)  # exact positional interface
    p_reloc, br_reloc = compute_priority(reloc, 85, SCORING, COMP, None)
    assert p_reloc > p_remote
    for breakdown in (br_remote, br_reloc):
        assert {"match", "category", "compensation", "company", "freshness", "notes"} <= set(breakdown)
    assert br_reloc["compensation"] > br_remote["compensation"]


def test_not_eligible_and_risk_caps() -> None:
    job = make_job(category="not_eligible", pakistan_eligible="no")
    priority, breakdown = _priority(job, 98)
    assert priority <= 15
    assert recommendation_for(priority, 98, job, SCORING) == Recommendation.SKIP
    scam = make_job(category="remote_pk_eligible", scam_risk="high")
    priority, _ = _priority(scam, 95)
    assert priority <= 10 and recommendation_for(priority, 95, scam, SCORING) == Recommendation.SKIP
    inactive = make_job(category="relocation_visa", is_active=False)
    assert _priority(inactive, 95)[0] <= 5


def test_freshness_and_company_signals() -> None:
    fresh = make_job(category="relocation_visa", countries=["GB"], posted_at=NOW - timedelta(days=1))
    stale = make_job(category="relocation_visa", countries=["GB"], posted_at=NOW - timedelta(days=40))
    assert _priority(fresh, 80)[0] > _priority(stale, 80)[0]
    sponsor = Company(name="Wayve", normalized_name="wayve", quality_score=70,
                      sponsor_status={"GB": {"licensed": True}})
    p_with, br = _priority(fresh, 80, sponsor)
    assert p_with > _priority(fresh, 80)[0]
    assert any("licensed visa sponsor" in n for n in br["notes"])


def test_recommendation_thresholds() -> None:
    job = make_job(category="relocation_visa")
    hp = SCORING.high_priority_min
    assert recommendation_for(hp + 10, 85, job, SCORING) == Recommendation.APPLY_NOW
    assert recommendation_for(hp + 1, 65, job, SCORING) == Recommendation.APPLY
    assert recommendation_for(hp - 10, 60, job, SCORING) == Recommendation.CONSIDER
    assert recommendation_for(hp - 40, 40, job, SCORING) == Recommendation.SKIP
