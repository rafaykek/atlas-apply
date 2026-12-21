"""Pure helpers: HTML/text, emails, URLs, dates, ATS detection, JSON-LD careers pages."""

from __future__ import annotations

from datetime import UTC, datetime

import respx

from app.intel.ats_detect import (
    candidate_slugs,
    detect_ats,
    detect_ats_details,
    name_matches,
    parse_ats_job_url,
    verify_board_identity,
)
from app.sources.base import BoardMeta
from app.sources.careers_page import CareersPageConnector, iter_jsonld_jobpostings, jobposting_to_raw
from app.sources.text import (
    extract_emails,
    html_to_text,
    parse_datetime,
    parse_relative_posted,
    sanitize_html,
    strip_tracking,
    trim_raw,
)


def test_html_to_text_and_sanitize():
    html = "<h2>About</h2><p>We&nbsp;build <b>agents</b>.</p><ul><li>Python</li><li>LLMs</li></ul><script>x()</script>"
    text = html_to_text(html)
    assert "About" in text and "• Python" in text and "x()" not in text
    clean = sanitize_html('<p onclick="evil()">Hi <a href="javascript:alert(1)">x</a><img src=x><iframe></iframe></p>')
    assert "onclick" not in clean and "javascript" not in clean and "<img" not in clean and "<iframe" not in clean


def test_emails_including_obfuscated():
    text = "Write to Jobs [at] Acme [dot] io or hiring@acme.ai; not foo@example.com. ceo at startup dot dev"
    assert extract_emails(text) == ["hiring@acme.ai", "jobs@acme.io", "ceo@startup.dev"]


def test_strip_tracking_keeps_identifying_params():
    url = "https://www.indeed.com/viewjob?jk=abc123&from=ja&utm_source=x&tk=1#frag"
    assert strip_tracking(url) == "https://www.indeed.com/viewjob?jk=abc123"
    assert strip_tracking("https://acme.com/careers?gh_jid=42&gh_src=li") == "https://acme.com/careers?gh_jid=42"


def test_dates():
    assert parse_datetime(1796072328947) == parse_datetime(1796072328.947)
    assert parse_datetime("2026-11-25 13:20:12 UTC").tzinfo is not None
    assert parse_datetime("Sat, 05 Dec 2026 18:31:39 +0000") == datetime(2026, 12, 5, 18, 31, 39, tzinfo=UTC)
    now = datetime(2026, 12, 6, tzinfo=UTC)
    assert parse_relative_posted("Posted 30+ Days Ago", now) == datetime(2026, 11, 6, tzinfo=UTC)
    assert parse_relative_posted("Posted Yesterday", now).day == 5


def test_trim_raw_bounds_size():
    raw = {"id": 1, "description": "x" * 50000, "items": [{"a": "y" * 3000}] * 100}
    trimmed = trim_raw(raw, 20000)
    assert "description" not in trimmed and len(str(trimmed)) <= 21000


def test_detect_ats_from_urls_and_html():
    assert detect_ats("https://boards.greenhouse.io/acme/jobs/123") == ("greenhouse", "acme")
    assert detect_ats("https://job-boards.greenhouse.io/acme") == ("greenhouse", "acme")
    assert detect_ats("https://jobs.lever.co/acme") == ("lever", "acme")
    assert detect_ats("https://jobs.ashbyhq.com/acme/uuid") == ("ashby", "acme")
    assert detect_ats("https://apply.workable.com/acme/") == ("workable", "acme")
    assert detect_ats("https://acme.recruitee.com/o/backend") == ("recruitee", "acme")
    assert detect_ats("https://acme.jobs.personio.de/job/1") == ("personio", "acme")
    assert detect_ats("https://jobs.smartrecruiters.com/AcmeCorp/123") == ("smartrecruiters", "AcmeCorp")
    wd = detect_ats_details("https://acme.wd3.myworkdayjobs.com/en-US/External/job/Berlin/AI-Engineer_R1")
    assert wd.ats_type == "workday" and wd.config == {"host": "acme.wd3.myworkdayjobs.com", "tenant": "acme",
                                                       "site": "External"}
    html = ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'
            '<a href="https://boards.greenhouse.io/acme/jobs/1">x</a><a href="https://jobs.lever.co/other">y</a>')
    assert detect_ats(html) == ("greenhouse", "acme")
    assert detect_ats("https://example.com/careers") is None


def test_parse_ats_job_url():
    ref = parse_ats_job_url("https://jobs.lever.co/acme/0b6c3e2a-1111-2222-3333-444455556666/apply?lever-source=hn")
    assert (ref.ats_type, ref.slug, ref.job_id) == ("lever", "acme", "0b6c3e2a-1111-2222-3333-444455556666")
    assert parse_ats_job_url("https://acme.com/careers?gh_jid=4321").job_id == "4321"
    assert parse_ats_job_url("https://boards.greenhouse.io/acme/jobs/987?gh_src=x").key == "acme:987"


def test_candidate_slugs():
    assert candidate_slugs("Mistral AI", "https://mistral.ai") == ["mistralai", "mistral-ai", "mistral"]
    assert candidate_slugs("dbt Labs", "https://www.getdbt.com")[:3] == ["dbtlabs", "dbt-labs", "getdbt"]


JSONLD_PAGE = """<html><head><script type="application/ld+json">
{"@context": "https://schema.org", "@graph": [{"@type": "Organization", "name": "Acme"},
 {"@type": "JobPosting", "title": "AI Engineer", "description": "<p>Build LLM agents.</p>",
  "datePosted": "2026-11-30", "employmentType": ["FULL_TIME"], "identifier": {"value": "ai-1"},
  "hiringOrganization": {"@type": "Organization", "name": "Acme GmbH", "sameAs": "https://acme.example"},
  "jobLocation": {"@type": "Place", "address": {"addressLocality": "Berlin", "addressCountry": "DE"}},
  "baseSalary": {"currency": "EUR", "value": {"minValue": 70000, "maxValue": 90000, "unitText": "YEAR"}},
  "url": "/jobs/ai-engineer"}]}
</script><script type="application/ld+json">[{"@type": "JobPosting", "title": "Backend Engineer",
 "jobLocationType": "TELECOMMUTE", "applicantLocationRequirements": {"@type": "Country", "name": "Pakistan"},}]
</script></head><body></body></html>"""


def test_jsonld_extraction():
    nodes = iter_jsonld_jobpostings(JSONLD_PAGE)
    assert [n["title"] for n in nodes] == ["AI Engineer", "Backend Engineer"]
    raw = jobposting_to_raw(nodes[0], "https://acme.example/careers")
    assert raw.company_name == "Acme GmbH" and raw.location_raw == "Berlin, DE"
    assert raw.salary_min == 70000 and raw.salary_currency == "EUR" and raw.salary_period == "year"
    assert raw.apply_url == "https://acme.example/jobs/ai-engineer" and raw.employment_type == "full_time"
    remote = jobposting_to_raw(nodes[1], "https://acme.example/careers")
    assert remote.remote is True and "Pakistan" in remote.locations


@respx.mock
def test_careers_page_detects_embedded_ats_and_respects_robots():
    respx.get("https://acme.example/robots.txt").respond(200, text="User-agent: *\nDisallow: /private\n")
    respx.get("https://acme.example/careers").respond(
        200, html='<a href="https://jobs.ashbyhq.com/acme">Open roles</a>' + JSONLD_PAGE)
    result = CareersPageConnector().inspect("https://acme.example/careers")
    assert result.detected_ats.ats_type == "ashby" and result.detected_ats.slug == "acme"
    assert len(result.jobs) == 2
    from app.sources.base import SourceError

    try:
        CareersPageConnector().inspect("https://acme.example/private/jobs")
    except SourceError as exc:
        assert "robots" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("robots.txt must be honoured")


def test_board_identity_rejects_namesakes():
    assert name_matches("Hugging Face", "Hugging Face, Inc.") and name_matches("Mistral AI", "Mistral")
    assert name_matches("Bolt", "Bolt Technology OÜ") and name_matches("Personio", "Personio SE & Co. KG")
    assert not name_matches("Lindy", "Lindy-Elektronik GmbH") and not name_matches("Close", "Close Brothers")
    named = BoardMeta(ats_type="recruitee", slug="lindy", exists=True, name="Lindy-Elektronik GmbH", job_count=9)
    assert verify_board_identity(named, "Lindy", "https://lindy.ai")[0] is False
    text = "Join Ghost and help us build the future. Apply at ghost.example."
    anon = BoardMeta(ats_type="ashby", slug="ghost", exists=True, job_count=4, sample_text=text)
    assert verify_board_identity(anon, "Ghost", "https://ghost.org")[0] is False  # generic word, no domain
    assert verify_board_identity(anon, "Ghost", "https://ghost.example")[0] is True  # own domain mentioned
    distinctive = BoardMeta(ats_type="ashby", slug="x", exists=True, job_count=2, sample_text="About Langfuse: ...")
    assert verify_board_identity(distinctive, "Langfuse", None)[0] is True


def test_tidy_title_removes_stray_spaces_around_punctuation():
    from app.sources.text import tidy_title

    assert tidy_title("AI Product Engineer , Acumen Academy ( 12 month contract )") == \
        "AI Product Engineer, Acumen Academy (12 month contract)"
    assert tidy_title("  Senior  ML Engineer : Search  ") == "Senior ML Engineer: Search"
    assert tidy_title("Backend Engineer (all genders)") == "Backend Engineer (all genders)"
