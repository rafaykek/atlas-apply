"""Live smoke tests against the real public endpoints (one per major source).

Skipped unless selected explicitly:  .venv/bin/python -m pytest -m live tests/sources/test_live.py
They only read public job-board APIs/feeds through app.core.http (polite, robots-aware) and never write
anywhere. Boards are real companies' public boards; if one is retired, swap the slug.
"""

from __future__ import annotations

from itertools import islice

import pytest

from app.sources.registry import get_connector

pytestmark = pytest.mark.live

OPTIONS = {"keywords": ["machine learning", "python"], "max_age_days": 45}


@pytest.fixture(autouse=True)
def _fast_http() -> None:
    """Override the package-level no-throttle fixture: live calls keep the real politeness delays/backoff."""
    from app.core import http

    http._http = None


@pytest.fixture(autouse=True)
def _only_when_selected(request: pytest.FixtureRequest) -> None:
    if "live" not in (request.config.option.markexpr or ""):
        pytest.skip("live network test: run with -m live")


def _assert_jobs(jobs, source: str, minimum: int = 1) -> None:
    assert len(jobs) >= minimum, f"{source}: expected at least {minimum} postings"
    for job in jobs:
        assert job.source == source and job.source_job_id and job.title and job.company_name
        assert (job.apply_url or job.source_url or "").startswith("http")


@pytest.mark.parametrize(("ats", "slug", "config"), [
    ("greenhouse", "anthropic", {}),
    ("lever", "spotify", {}),
    ("ashby", "openai", {}),
    ("workable", "huggingface", {}),
    ("smartrecruiters", "deliveryhero", {}),
    ("recruitee", "bunq", {}),
    ("personio", "personio", {}),
    ("workday", "nvidia", {"host": "nvidia.wd5.myworkdayjobs.com", "site": "NVIDIAExternalCareerSite",
                           "search_terms": ["machine learning"]}),
])
def test_live_ats_board(ats: str, slug: str, config: dict) -> None:
    connector = get_connector(ats)
    jobs = connector.fetch_board(slug, config)
    _assert_jobs(jobs, ats)
    assert all(j.source_job_id.startswith(f"{slug}:") for j in jobs)
    full = connector.hydrate(jobs[0], config)
    assert full.description_text or full.description_html


@pytest.mark.parametrize("source", ["remoteok", "weworkremotely", "himalayas", "remotive", "arbeitnow", "jobicy",
                                    "workingnomads", "hackernews"])
def test_live_feed(source: str) -> None:
    jobs = list(islice(get_connector(source).fetch(OPTIONS), 15))
    _assert_jobs(jobs, source)


def test_live_yc_directory() -> None:
    candidates = get_connector("yc_directory").candidates({})
    assert len(candidates) >= 20 and all(c.name for c in candidates[:20])
