"""Competition estimate: famous employers, worldwide-remote roles and job-board postings rank lower."""

from __future__ import annotations

from types import SimpleNamespace as NS

from app.core.settings_store import CompensationPrefs, ScoringPrefs, SearchPrefs
from app.intel.competition import brand_tier, company_size, estimate_competition, level_for
from app.intel.scoring import compute_priority


def _job(**kw):
    base = dict(company_name="Acme", title="AI Engineer", remote_type="onsite", remote_scope=None,
                source="greenhouse", also_seen_on=[], seniority="mid", category="relocation_visa",
                salary_usd_annual_min=None, salary_usd_annual_max=None, salary_currency=None, posted_at=None,
                discovered_at=None, scam_risk="low", is_active=True, countries=["DE"])
    base.update(kw)
    return NS(**base)


def _company(name="Acme", size=None):
    return NS(name=name, size=size, quality_score=None, sponsor_status={}, tags=[])


def test_brand_tiers_match_spelling_variants():
    famous, known = ["NVIDIA", "Mistral AI", "Google DeepMind"], ["MongoDB"]
    assert brand_tier(["NVIDIA Corporation"], famous, known) == "famous"
    assert brand_tier(["Mistral.ai"], famous, known) == "famous"
    assert brand_tier(["MongoDB, Inc."], famous, known) == "well_known"
    assert brand_tier(["Nvidiana Robotics GmbH"], famous, known) is None  # prefix of a word is not a match
    assert brand_tier(["Acme"], famous, known) is None


def test_company_size_parsing():
    assert company_size("1000+") == 1000 and company_size("201-500") == 500 and company_size("20") == 20
    assert company_size(None) is None and company_size("unknown") is None


def test_household_names_are_very_high_competition():
    c = estimate_competition(_job(company_name="Anthropic"), _company("Anthropic"))
    assert c.level == "very_high" and "household name" in c.reasons[0]
    known = estimate_competition(_job(company_name="MongoDB"), _company("MongoDB"))
    assert known.level == "high"


def test_unknown_small_company_on_its_own_careers_page_is_low():
    c = estimate_competition(_job(), _company(size="11-50"))
    assert c.level == "low" and c.score > 85
    assert any("small team" in r for r in c.reasons)


def test_worldwide_remote_on_job_boards_is_crowded():
    job = _job(remote_type="remote", remote_scope="Worldwide", source="himalayas", title="Junior AI Engineer",
               also_seen_on=[{"source": "remoteok"}, {"source": "jobicy"}])
    c = estimate_competition(job, _company())
    assert c.level in ("high", "very_high")
    text = " ".join(c.reasons)
    assert "open worldwide" in text and "job boards" in text and "entry-level" in text
    assert level_for(c.score) == c.level


def test_lower_competition_ranks_above_a_famous_name_with_the_same_fit():
    prefs, comp = ScoringPrefs(), CompensationPrefs()
    famous, fb = compute_priority(_job(company_name="OpenAI"), 85, prefs, comp, _company("OpenAI"),
                                  search=SearchPrefs())
    quiet, qb = compute_priority(_job(company_name="Quietco"), 85, prefs, comp, _company("Quietco"),
                                 search=SearchPrefs())
    assert quiet - famous >= 8
    assert fb["competition_level"] == "very_high" and qb["competition_level"] == "low"
    assert fb["competition"] < qb["competition"]
    assert any("competition" in n for n in fb["notes"])
    # the famous role is kept, not filtered: still a strong priority
    assert famous >= 70


def test_settings_saved_before_competition_still_count_it():
    prefs = ScoringPrefs(priority_weights={"match": 0.42, "category": 0.30, "compensation": 0.15, "company": 0.07,
                                           "freshness": 0.06})
    _, b = compute_priority(_job(company_name="OpenAI"), 85, prefs, CompensationPrefs(), _company("OpenAI"),
                            search=SearchPrefs())
    assert b["weights"]["competition"] > 0


def test_your_own_lists_replace_the_defaults():
    prefs = ScoringPrefs(competition_famous_companies=["Quietco"], competition_well_known_companies=[])
    _, b = compute_priority(_job(company_name="Quietco"), 85, prefs, CompensationPrefs(), _company("Quietco"),
                            search=SearchPrefs())
    assert b["competition_level"] == "very_high"
    _, b = compute_priority(_job(company_name="OpenAI"), 85, prefs, CompensationPrefs(), _company("OpenAI"),
                            search=SearchPrefs())
    assert b["competition_level"] == "low"
