"""Aggregator / feed / directory connectors against trimmed real responses."""

from __future__ import annotations

import respx

from app.sources.aggregators import (
    ArbeitnowConnector,
    HimalayasConnector,
    JobicyConnector,
    RemoteOKConnector,
    RemotiveConnector,
    WeWorkRemotelyConnector,
    WorkingNomadsConnector,
)
from app.sources.hackernews import HackerNewsConnector, parse_comment
from app.sources.yc_directory import YCDirectoryConnector, score_company
from tests.sources.conftest import load


@respx.mock
def test_remoteok_skips_legal_notice_and_keeps_attribution():
    respx.get("https://remoteok.com/api").respond(json=load("remoteok.json"))
    jobs = list(RemoteOKConnector().fetch({}))
    assert len(jobs) == 3  # first element is the legal notice
    for job in jobs:
        assert job.source_url.lower().startswith("https://remoteok.com/remote-jobs/")
        assert job.remote is True and job.raw["attribution"] == "Remote OK"
    paid = jobs[0]
    assert paid.salary_min and paid.salary_currency == "USD" and paid.salary_period == "year"


@respx.mock
def test_weworkremotely_rss():
    respx.get(host="weworkremotely.com").respond(content=load("weworkremotely.rss"))
    jobs = list(WeWorkRemotelyConnector().fetch({"categories": ["remote-back-end-programming-jobs"]}))
    assert len(jobs) == 3
    job = jobs[0]
    assert job.company_name == "Sezzle" and job.title.startswith("Senior Payments Engineer")
    assert "utm_" not in job.apply_url and job.source_job_id in job.apply_url
    assert job.location_raw == "Anywhere in the World" and job.posted_at is not None


@respx.mock
def test_himalayas_search_keeps_location_restrictions():
    route = respx.get(host="himalayas.app", path="/jobs/api/search").respond(json=load("himalayas_search.json"))
    jobs = list(HimalayasConnector().fetch({"queries": ["python"], "pages": 1}))
    assert route.calls[0].request.url.params["country"] == "Pakistan"
    assert len(jobs) == 3
    restricted = next(j for j in jobs if j.raw.get("locationRestrictions"))
    assert restricted.locations == restricted.raw["locationRestrictions"]
    worldwide = next(j for j in jobs if not j.raw.get("locationRestrictions"))
    assert worldwide.location_raw == "Worldwide"


@respx.mock
def test_remotive_filters_irrelevant_categories():
    respx.get(host="remotive.com", path="/api/remote-jobs").respond(json=load("remotive.json"))
    jobs = list(RemotiveConnector().fetch({}))
    assert jobs and all(j.raw["category"] == "Software Development" for j in jobs)
    assert jobs[0].source_url.startswith("https://remotive.com/")


@respx.mock
def test_arbeitnow_visa_pass_tags_postings():
    respx.get(host="www.arbeitnow.com", path="/api/job-board-api").respond(json=load("arbeitnow.json"))
    jobs = list(ArbeitnowConnector().fetch({"passes": [{"visa_sponsorship": "true", "pages": 1}]}))
    assert len(jobs) == 3
    assert all("visa-sponsorship" in j.tags and j.raw["visa_sponsorship_flag"] for j in jobs)
    assert jobs[0].source_url.startswith("https://www.arbeitnow.com/")


@respx.mock
def test_jobicy_salary_fields():
    respx.get(host="jobicy.com", path="/api/jobs").respond(json=load("jobicy.json"))
    jobs = list(JobicyConnector().fetch({"tags": ["python"]}))
    assert len(jobs) == 4
    paid = next(j for j in jobs if j.salary_min)
    assert paid.salary_currency and paid.salary_period in ("year", "month", "hour")
    assert jobs[0].apply_url == jobs[0].source_url  # Jobicy wants apply buttons to point at its listing


@respx.mock
def test_workingnomads_development_only():
    respx.get(host="www.workingnomads.com").respond(json=load("workingnomads.json"))
    jobs = list(WorkingNomadsConnector().fetch({}))
    assert jobs and all(j.source_job_id.isdigit() for j in jobs)


@respx.mock
def test_hackernews_latest_thread_and_parsing():
    respx.get(host="hn.algolia.com", path="/api/v1/search_by_date").respond(json=load("hn_search.json"))
    item = load("hn_item.json")
    respx.get(host="hn.algolia.com", path=f"/api/v1/items/{item['id']}").respond(json=item)
    jobs = list(HackerNewsConnector().fetch({"include_previous": False}))
    assert jobs and all(j.source == "hackernews" for j in jobs)
    by_company = {j.company_name: j for j in jobs}
    flywheel = by_company["We The Flywheel"]
    assert flywheel.title == "Agentic QA Engineer" and flywheel.remote is True
    assert flywheel.source_url == f"https://news.ycombinator.com/item?id={flywheel.source_job_id}"
    wire = by_company["WireScreen"]
    assert wire.contact_emails == ["hiring@wirescreen.example"]
    assert wire.ats_type == "ashby" and wire.ats_slug == "wirescreen"  # links to its Ashby posting


def test_hackernews_comment_heuristics():
    comment = {
        "id": 1, "created_at": "2026-12-01T16:00:00Z",
        "text": "Acme AI (YC W24) | Senior Backend Engineer | Berlin, Germany | ONSITE | VISA<p>We build agents."
                " Email jobs [at] acme [dot] ai or apply at https://jobs.lever.co/acme/0b6c3e2a-1111-2222-3333-444455556666",
    }
    raw = parse_comment(comment)
    assert raw.company_name == "Acme AI" and raw.title == "Senior Backend Engineer"
    assert raw.remote is False and "visa-mentioned" in raw.tags
    assert raw.contact_emails == ["jobs@acme.ai"]
    assert raw.ats_type == "lever" and raw.apply_url.startswith("https://jobs.lever.co/acme/")
    assert parse_comment({"id": 2, "text": "Great thread, thanks!"}) is None
    sales = {"id": 3, "text": "Acme | Account Executive | NYC | ONSITE<p>Sell things."}
    assert parse_comment(sales) is None


@respx.mock
def test_yc_directory_scores_relevant_hiring_companies():
    respx.get("https://yc-oss.github.io/api/companies/hiring.json").respond(json=load("yc_hiring.json"))
    cands = YCDirectoryConnector().candidates({})
    names = [c.name for c in cands]
    assert "CircuitHub" not in names  # hardware/manufacturing is not a target industry
    assert cands and all("yc" in c.tags and c.website for c in cands)
    assert list(YCDirectoryConnector().fetch({})) == []
    assert score_company({"name": "X", "isHiring": False, "status": "Active", "tags": ["AI"]}) is None
