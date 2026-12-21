"""Job-alert email parsing. The HTML below is SYNTHETIC (written for these tests) but mirrors the structure of
real alert emails: card tables, tracking-wrapped links, logo + title + "View job" anchors per posting."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.sources.base import SourceUnavailable
from app.sources.email_alerts import EmailAlertsConnector, parse_alert_email

LINKEDIN = """
<html><body><table>
<tr><td><table class="job-card">
  <tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc%3D%3D&refId=xyz&lipi=urn%3Ali&midToken=AQ&trk=eml-email_job_alert_digest_01-job_card-0-view_job"><img alt="Acme AI logo" src="https://media.licdn.com/logo.png"></a></td>
      <td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc%3D%3D&refId=xyz&trk=eml-email_job_alert_digest_01-job_card-0-jobcard_body">Senior AI Engineer</a>
          <p>Acme AI · Berlin, Germany (Hybrid)</p><p>Actively recruiting</p></td></tr>
</table></td></tr>
<tr><td><table class="job-card">
  <tr><td><a href="https://www.linkedin.com/comm/jobs/view/4087654321/?trackingId=def&trk=eml-email_job_alert">Machine Learning Engineer, LLM Platform</a>
          <p>Globex · Remote</p><p>Be an early applicant</p></td></tr>
</table></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=ai%20engineer">See all jobs</a></td></tr>
</table></body></html>"""

INDEED = """
<html><body>
<table><tr><td>
  <a href="https://www.indeed.com/rc/clk/dl?jk=1a2b3c4d5e6f7a8b&from=ja&qd=xyz&rd=abc&tk=1hx&alid=55"><b>Python Backend Developer</b></a><br>
  <span>Initech</span> - <span>Remote</span><br><span>$90,000 - $120,000 a year</span>
</td></tr></table>
<table><tr><td>
  <a href="https://www.indeed.com/rc/clk/dl?jk=9f8e7d6c5b4a3210&from=ja"><b>Senior Full Stack Engineer</b></a><br>
  <span>Hooli</span> - <span>Toronto, ON</span>
</td></tr></table>
</body></html>"""

GLASSDOOR = """<html><body><div>
<a href="https://www.glassdoor.com/partner/jobListing.htm?pos=101&ao=1136043&s=224&guid=0000&src=GD_JOB_AD&t=ESR&jobListingId=1009512345678&ea=1&vt=e">
 <div>Applied Scientist, Generative AI</div></a>
<div>Umbrella Labs</div><div>Dublin, Ireland</div></div></body></html>"""

WELLFOUND = """<html><body>
<div><a href="https://wellfound.com/jobs/3123456-founding-ai-engineer?utm_source=email">Founding AI Engineer</a>
<p>Stealth Startup • Remote (Worldwide)</p></div></body></html>"""

OTTA = """<html><body>
<div><a href="https://app.welcometothejungle.com/jobs/AbC123xYz?utm_campaign=digest">LLM Engineer</a>
<span>Vector Co</span><span>London, UK</span></div></body></html>"""


def test_linkedin_alert():
    jobs = parse_alert_email("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "Senior AI Engineer: Acme AI",
                             LINKEDIN, None)
    assert [j.source_job_id for j in jobs] == ["4012345678", "4087654321"]
    first = jobs[0]
    assert first.source == "linkedin" and first.title == "Senior AI Engineer"
    assert first.company_name == "Acme AI" and first.location_raw == "Berlin, Germany (Hybrid)"
    assert first.apply_url == "https://www.linkedin.com/jobs/view/4012345678/"  # tracking stripped
    assert jobs[1].remote is True and jobs[1].company_name == "Globex"


def test_indeed_alert():
    jobs = parse_alert_email("Indeed <alert@indeed.com>", "Python Developer jobs", INDEED, None)
    assert [(j.title, j.company_name, j.location_raw) for j in jobs] == [
        ("Python Backend Developer", "Initech", "Remote"), ("Senior Full Stack Engineer", "Hooli", "Toronto, ON")]
    assert jobs[0].apply_url == "https://www.indeed.com/viewjob?jk=1a2b3c4d5e6f7a8b"


def test_glassdoor_wellfound_otta_alerts():
    gd = parse_alert_email("Glassdoor Jobs <noreply@glassdoor.com>", "New jobs", GLASSDOOR, None)
    assert gd[0].title == "Applied Scientist, Generative AI" and gd[0].company_name == "Umbrella Labs"
    assert gd[0].source_job_id == "1009512345678"
    wf = parse_alert_email("Wellfound <team@hi.wellfound.com>", "Jobs for you", WELLFOUND, None)
    assert wf[0].title == "Founding AI Engineer" and wf[0].company_name == "Stealth Startup" and wf[0].remote
    assert "utm_" not in wf[0].apply_url
    ot = parse_alert_email("Welcome to the Jungle <hello@welcometothejungle.com>", "Matches", OTTA, None)
    assert ot[0].source == "otta" and ot[0].title == "LLM Engineer" and ot[0].company_name == "Vector Co"


def test_plain_text_alert_and_unknown_sender():
    text = ("Senior AI Engineer\nAcme AI · Berlin, Germany\nhttps://www.linkedin.com/comm/jobs/view/4012345678/?trk=x\n")
    jobs = parse_alert_email("jobalerts-noreply@linkedin.com", "alert", None, text)
    assert jobs[0].title == "Senior AI Engineer" and jobs[0].company_name == "Acme AI"
    assert parse_alert_email("newsletter@example.com", "hi", "<p>no jobs</p>", None) == []


def test_connector_requires_imap(monkeypatch):
    monkeypatch.setattr(EmailAlertsConnector, "requirement_status", lambda self: (False, "requires IMAP"))
    with pytest.raises(SourceUnavailable):
        list(EmailAlertsConnector().fetch({}))


def test_connector_reads_mailbox(monkeypatch):
    import sys
    import types

    class Msg:
        def __init__(self, sender, html):
            self.message_id, self.from_address, self.to_address = "<m1@x>", sender, "me@example.com"
            self.subject, self.date, self.text, self.html = "alert", datetime(2026, 12, 5, tzinfo=UTC), None, html

    calls = {}

    def fetch_messages(folder="INBOX", since=None, search=None, limit=200):
        calls.update(folder=folder, since=since)
        return [Msg("jobalerts-noreply@linkedin.com", LINKEDIN), Msg("friend@example.com", "<p>hi</p>")]

    module = types.ModuleType("app.integrations.email_imap")
    module.fetch_messages = fetch_messages
    monkeypatch.setitem(sys.modules, "app.integrations.email_imap", module)
    monkeypatch.setattr(EmailAlertsConnector, "requirement_status", lambda self: (True, None))
    jobs = list(EmailAlertsConnector().fetch({"platforms": ["linkedin"]}))
    assert len(jobs) == 2 and calls["folder"] == "INBOX" and calls["since"] is not None
    assert jobs[0].posted_at == datetime(2026, 12, 5, tzinfo=UTC) and jobs[0].raw["message_id"] == "<m1@x>"
