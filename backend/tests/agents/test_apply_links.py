"""Aggregator listings are resolved to the employer's application page — never treated as a form."""

from __future__ import annotations

import httpx
import respx

from app.agents.application import detect_method, looks_like_application_form
from app.automation.schema import FormField, FormSchema
from app.sources.apply_links import is_listing_only, resolve_apply_url, strip_tracking

LISTING = "https://www.arbeitnow.com/jobs/companies/openai/applied-ai-engineer-munich-469558"
ASHBY = "https://jobs.ashbyhq.com/openai/d039c0ef-ab36-4d40-bc5e-5c70295b2eb7/application"


def test_listing_hosts_are_never_application_methods() -> None:
    for url in (LISTING, "https://himalayas.app/companies/x/jobs/y", "https://www.linkedin.com/jobs/view/1",
                "https://jobicy.com/jobs/1-x", "https://www.workingnomads.com/jobs/x"):
        assert is_listing_only(url)
        assert detect_method(url, "arbeitnow") == "manual"
    assert detect_method(ASHBY, "arbeitnow") == "ashby"


def test_aggregator_country_domains_are_listings() -> None:
    for url in ("https://www.arbeitnow.co.uk/jobs/companies/nebius/senior-ml-engineer-agentic-search-123",
                "https://www.arbeitnow.de/jobs/x", "https://uk.glassdoor.co.uk/job-listing/x"):
        assert is_listing_only(url), url
        assert detect_method(url, "arbeitnow") == "manual"
    # Label boundary: a different site that merely contains the name is not an aggregator.
    assert not is_listing_only("https://notarbeitnow.example/jobs/1")


@respx.mock
def test_apply_button_redirect_is_followed_to_the_ats() -> None:
    respx.get("https://www.arbeitnow.com/robots.txt").mock(return_value=httpx.Response(200, text="User-agent: *\n"))
    respx.get(LISTING).mock(return_value=httpx.Response(200, html=(
        '<a href="/blog/applying-for-german-citizenship">Applying for citizenship</a>'
        f'<a href="{LISTING}/apply" title="Apply for Applied AI Engineer">Apply Now</a>'
        '<form><input type="email" name="emailAddress"></form>')))
    respx.get(f"{LISTING}/apply").mock(return_value=httpx.Response(302, headers={
        "location": f"{ASHBY}?utm_source=arbeitnow.com&ref=arbeitnow.com"}))
    respx.get("https://jobs.ashbyhq.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(url__startswith=ASHBY).mock(return_value=httpx.Response(200, html="<h1>Apply</h1>"))
    url, note = resolve_apply_url(LISTING)
    assert url == ASHBY and "jobs.ashbyhq.com" in note


def test_terms_restricted_sites_are_not_fetched() -> None:
    url, note = resolve_apply_url("https://www.linkedin.com/jobs/view/123")  # no HTTP mock: must not be called
    assert url is None and "site terms" in note


def test_tracking_parameters_are_removed() -> None:
    assert strip_tracking(f"{ASHBY}?utm_source=x&ref=y&id=3") == f"{ASHBY}?id=3"


def _form(*fields: FormField) -> FormSchema:
    return FormSchema(url="https://example.com/careers/1", method="generic_form", fields=list(fields))


def test_newsletter_box_is_not_an_application_form() -> None:
    assert not looks_like_application_form(_form(FormField(id="emailAddress", label="Email address", type="email",
                                                           standard_key="email")))
    assert looks_like_application_form(_form(FormField(id="cv", label="Resume/CV", type="file", standard_key="resume")))
    assert looks_like_application_form(_form(FormField(id="n", label="Full name", standard_key="full_name"),
                                             FormField(id="e", label="Email", type="email", standard_key="email")))


def test_blocked_listing_falls_back_to_the_same_job_on_the_employers_board(monkeypatch) -> None:
    """Himalayas / Jobicy answer 403: the job is taken from the employer's own ATS board, exact title only."""
    from types import SimpleNamespace

    import app.intel.ats_detect as ats_detect
    import app.sources.registry as registry
    from app.intel.ats_detect import AtsMatch
    from app.sources.apply_links import find_on_employer_board

    def job(title: str, url: str) -> SimpleNamespace:
        return SimpleNamespace(title=title, apply_url=url, source_url=None)

    board = [job("Software Engineer", "https://job-boards.greenhouse.io/acme/jobs/1"),
             job("Senior Software Engineer, Agentic AI", "https://job-boards.greenhouse.io/acme/jobs/2?gh_src=x"),
             job("Data Engineer", "https://job-boards.greenhouse.io/acme/jobs/3"),
             job("Data Engineer", "https://job-boards.greenhouse.io/acme/jobs/4")]
    monkeypatch.setattr(ats_detect, "probe_ats_details", lambda name, website=None, db=None: AtsMatch("greenhouse", "acme"))
    monkeypatch.setattr(registry, "get_connector", lambda ats: SimpleNamespace(fetch_board=lambda slug, cfg=None: board))

    url, note = find_on_employer_board("Acme", "Senior Software Engineer,  Agentic AI")
    assert url == "https://job-boards.greenhouse.io/acme/jobs/2" and "greenhouse board" in note  # tracking stripped
    # A title that merely contains a board title is a different job
    assert find_on_employer_board("Acme", "Senior Software Engineer – Go (LLM Evaluation)")[0] is None
    # Two postings with the same title (several cities): ambiguous, left to the user
    url, note = find_on_employer_board("Acme", "Data Engineer")
    assert url is None and "ambiguous" in note
    monkeypatch.setattr(ats_detect, "probe_ats_details", lambda name, website=None, db=None: None)
    assert find_on_employer_board("Acme", "Data Engineer") == (None, "no public ATS board found for Acme")
