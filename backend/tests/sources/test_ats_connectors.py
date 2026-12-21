"""ATS connector parsers against trimmed real API responses (HTTP mocked with respx)."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.sources.ats_boards import (
    AshbyConnector,
    GreenhouseConnector,
    LeverConnector,
    PersonioConnector,
    RecruiteeConnector,
    SmartRecruitersConnector,
    WorkableConnector,
    WorkdayConnector,
)
from app.sources.base import BoardNotFound
from tests.sources.conftest import load


@respx.mock
def test_greenhouse_list_hydrate_and_fetch_one():
    respx.get(host="boards-api.greenhouse.io", path="/v1/boards/anthropic/jobs").respond(json=load("greenhouse_jobs.json"))
    detail = load("greenhouse_job.json")
    respx.get(host="boards-api.greenhouse.io", path=f"/v1/boards/anthropic/jobs/{detail['id']}").respond(json=detail)
    respx.get(host="boards-api.greenhouse.io", path="/v1/boards/anthropic/jobs/1").respond(404, json={"status": 404})
    conn = GreenhouseConnector()
    jobs = conn.fetch_board("anthropic")
    assert len(jobs) == 3
    job = jobs[0]
    assert job.source == "greenhouse" and job.source_job_id.startswith("anthropic:")
    assert job.company_name == "Anthropic" and job.detail_pending and job.posted_at.tzinfo is not None
    assert job.apply_url.startswith("https://job-boards.greenhouse.io/anthropic/jobs/")
    one = conn.fetch_one("anthropic", str(detail["id"]))
    assert one is not None and not one.detail_pending
    # entity-escaped HTML content is decoded, sanitised and converted to text
    assert "<" in one.description_html and "&lt;" not in one.description_html
    assert "Anthropic" in one.description_text and "<p>" not in one.description_text
    assert one.salary_min == 190000 and one.salary_max == 230000 and one.salary_currency == "USD"
    assert one.salary_period == "year" and one.workplace_type == "onsite"
    assert conn.fetch_one("anthropic", "1") is None


@respx.mock
def test_greenhouse_board_meta_and_missing_board():
    respx.get(host="boards-api.greenhouse.io", path="/v1/boards/anthropic").respond(json=load("greenhouse_board.json"))
    respx.get(host="boards-api.greenhouse.io", path="/v1/boards/anthropic/jobs").respond(json=load("greenhouse_jobs.json"))
    respx.get(host="boards-api.greenhouse.io", path="/v1/boards/nope/jobs").respond(404, json={"status": 404})
    meta = GreenhouseConnector().board_meta("anthropic")
    assert meta.exists and meta.name == "Anthropic" and meta.job_count == 3
    with pytest.raises(BoardNotFound):
        GreenhouseConnector().fetch_board("nope")


@respx.mock
def test_lever_parses_lists_salary_and_falls_back_to_eu_host():
    respx.get(host="api.lever.co", path="/v0/postings/spotify").respond(json=load("lever_postings.json"))
    respx.get(host="api.lever.co", path="/v0/postings/euco").respond(404, json={"ok": False})
    respx.get(host="api.eu.lever.co", path="/v0/postings/euco").respond(json=load("lever_postings.json")[:1])
    jobs = LeverConnector().fetch_board("spotify", {"company_name": "Spotify"})
    assert len(jobs) == 3 and all(j.source_job_id.startswith("spotify:") for j in jobs)
    paid = jobs[0]
    assert paid.salary_min and paid.salary_currency == "USD" and paid.salary_period == "year"
    assert paid.company_name == "Spotify" and paid.workplace_type in ("hybrid", "remote", "onsite")
    assert paid.apply_url.endswith("/apply")
    assert LeverConnector().fetch_board("euco")  # served from api.eu.lever.co


@respx.mock
def test_ashby_compensation_and_workplace():
    respx.get(host="api.ashbyhq.com", path="/posting-api/job-board/openai").respond(json=load("ashby_board.json"))
    jobs = AshbyConnector().fetch_board("openai", {"company_name": "OpenAI"})
    assert len(jobs) == 3
    paid = jobs[0]
    assert paid.salary_min == 207000 and paid.salary_max == 285000 and paid.salary_period == "year"
    assert paid.workplace_type == "hybrid" and paid.company_name == "OpenAI"
    remote = jobs[1]
    assert remote.workplace_type == "remote" and remote.remote is True
    assert remote.description_text and remote.apply_url.endswith("/application")


@respx.mock
def test_workable_widget_and_detail():
    respx.get(host="apply.workable.com", path="/api/v1/widget/accounts/huggingface").respond(json=load("workable_widget.json"))
    detail = load("workable_job.json")
    respx.get(host="apply.workable.com", path=f"/api/v2/accounts/huggingface/jobs/{detail['shortcode']}").respond(json=detail)
    conn = WorkableConnector()
    jobs = conn.fetch_board("huggingface")
    assert jobs[0].company_name == "Hugging Face" and jobs[0].remote is True and jobs[0].detail_pending
    match = next(j for j in jobs if j.native_id == detail["shortcode"])
    full = conn.hydrate(match)
    assert full.description_text and not full.detail_pending and full.workplace_type == "remote"


@respx.mock
def test_smartrecruiters_pagination_and_detail():
    respx.get(host="api.smartrecruiters.com", path="/v1/companies/DeliveryHero/postings").respond(
        json=load("smartrecruiters_postings.json"))
    detail = load("smartrecruiters_posting.json")
    respx.get(host="api.smartrecruiters.com", path=f"/v1/companies/DeliveryHero/postings/{detail['id']}").respond(json=detail)
    conn = SmartRecruitersConnector()
    jobs = conn.fetch_board("DeliveryHero")
    assert len(jobs) == 3 and jobs[0].company_name == "Delivery Hero" and jobs[0].detail_pending
    full = conn.fetch_one("DeliveryHero", detail["id"])
    assert "Qualifications" in full.description_text and full.source_job_id == f"deliveryhero:{detail['id']}"


@respx.mock
def test_smartrecruiters_unknown_company_is_not_a_board():
    respx.get(host="api.smartrecruiters.com", path="/v1/companies/nobody/postings").respond(
        json={"offset": 0, "limit": 10, "totalFound": 0, "content": []})
    assert SmartRecruitersConnector().board_meta("nobody").exists is False


@respx.mock
def test_recruitee_salary_and_one():
    data = load("recruitee_offers.json")
    respx.get(host="channable.recruitee.com", path="/api/offers/").respond(json=data)
    respx.get(host="channable.recruitee.com", path="/api/offers/999").respond(404, json={"error": "Not Found"})
    conn = RecruiteeConnector()
    jobs = conn.fetch_board("channable")
    assert jobs[0].salary_min == 100000 and jobs[0].salary_currency == "EUR" and jobs[0].salary_period == "year"
    assert jobs[0].workplace_type == "hybrid" and jobs[0].company_name == "Channable"
    assert conn.fetch_one("channable", "999") is None


@respx.mock
def test_personio_xml_skips_test_postings():
    respx.get(host="personio.jobs.personio.de", path="/xml").respond(content=load("personio_feed.xml"))
    respx.get(host="nope.jobs.personio.de", path="/xml").respond(404, text="<html>Page Not Found</html>")
    jobs = PersonioConnector().fetch_board("personio")
    assert len(jobs) == 2  # the "[... - Test]" posting with placeholder text is dropped
    assert "[Sharin - Test]" not in {j.title for j in jobs}
    assert jobs[0].company_name.lower().startswith("personio") and jobs[0].apply_url.startswith("https://personio.jobs.personio.de/job/")
    with pytest.raises(BoardNotFound):
        PersonioConnector().fetch_board("nope")


@respx.mock
def test_workday_search_and_detail():
    cfg = {"host": "nvidia.wd5.myworkdayjobs.com", "tenant": "nvidia", "site": "NVIDIAExternalCareerSite",
           "search_terms": ["machine learning"], "company_name": "NVIDIA"}
    route = respx.post(host="nvidia.wd5.myworkdayjobs.com", path="/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs").respond(
        json=load("workday_jobs.json"))
    detail = load("workday_job.json")
    job_id = detail["jobPostingInfo"]["jobPostingId"]
    respx.get(host="nvidia.wd5.myworkdayjobs.com",
              path=f"/wday/cxs/nvidia/NVIDIAExternalCareerSite/job/{job_id}").respond(json=detail)
    respx.get(host="nvidia.wd5.myworkdayjobs.com",
              path="/wday/cxs/nvidia/NVIDIAExternalCareerSite/job/gone_JR1").respond(404, json={"httpStatus": 404})
    conn = WorkdayConnector()
    jobs = conn.fetch_board("nvidia", cfg)
    assert route.call_count == 1 and len(jobs) == 3 and jobs[0].detail_pending
    assert jobs[0].source_job_id == f"nvidia:{job_id}"
    full = conn.hydrate(jobs[0], cfg)
    assert full.description_text and full.posted_at.date().isoformat() == detail["jobPostingInfo"]["startDate"]
    assert conn.fetch_one("nvidia", "gone_JR1", cfg) is None
    assert conn.complete_listing is False


def test_workday_requires_config():
    from app.sources.base import SourceError

    with pytest.raises(SourceError):
        WorkdayConnector().fetch_board("acme", {})


@respx.mock
def test_network_errors_become_source_errors():
    from app.sources.base import SourceError

    respx.get(host="api.ashbyhq.com", path="/posting-api/job-board/flaky").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(SourceError):
        AshbyConnector().fetch_board("flaky")
