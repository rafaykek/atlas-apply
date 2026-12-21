"""Location parsing, remote type/scope, timezones and Pakistan eligibility."""

from __future__ import annotations

import pytest

from app.intel import geo
from app.models.enums import Eligibility, RemoteType, SponsorshipStatus


@pytest.mark.parametrize(
    ("raw", "countries"),
    [
        ("Berlin, Germany", ["DE"]),
        ("Berlin", ["DE"]),
        ("München, Bayern, Deutschland", ["DE"]),
        ("Amsterdam, North Holland, Netherlands", ["NL"]),
        ("London, England, United Kingdom", ["GB"]),
        ("London, ON", ["CA"]),
        ("San Francisco, CA", ["US"]),
        ("New York, NY", ["US"]),
        ("Washington, D.C.", ["US"]),
        ("Toronto, Ontario, Canada", ["CA"]),
        ("Perth, WA", ["AU"]),
        ("Walldorf, DE", ["DE"]),
        ("Dubai - United Arab Emirates", ["AE"]),
        ("Islamabad, Pakistan", ["PK"]),
        ("Lahore", ["PK"]),
        ("Singapore", ["SG"]),
        ("Zürich, Switzerland", ["CH"]),
        ("Berlin; Munich; Hamburg", ["DE"]),
        ("London or Amsterdam", ["GB", "NL"]),
        ("Stockholm, SWE", ["SE"]),
    ],
)
def test_parse_location_countries(raw: str, countries: list[str]) -> None:
    assert geo.parse_location(raw).countries == countries


def test_parse_location_structure() -> None:
    info = geo.parse_location("Berlin or Remote (EU)")
    assert info.countries == ["DE"]
    assert info.remote and info.remote_regions == ["eu"]
    locs = geo.parse_locations("Berlin, Germany")
    assert locs == [{"city": "Berlin", "region": None, "country": "Germany", "country_code": "DE"}] or (
        locs[0]["city"] == "Berlin" and locs[0]["country_code"] == "DE"
    )
    dc = geo.parse_location("Washington, D.C.")
    assert len(dc.locations) == 1


def test_parse_location_remote_markers() -> None:
    assert geo.parse_location("Remote").remote
    assert geo.parse_location("Anywhere in the world").worldwide
    hybrid = geo.parse_location("Hybrid - London, UK")
    assert hybrid.hybrid and hybrid.countries == ["GB"]
    # "New York, NY or Remote": remote with no stated place
    ny = geo.parse_location("New York, NY or Remote")
    assert ny.remote and ny.remote_places == [] and ny.countries == ["US"]


@pytest.mark.parametrize(
    ("location", "description", "hints", "expected"),
    [
        ("Remote", "", {}, RemoteType.REMOTE),
        ("Berlin, Germany", "This is a hybrid role with 2 days a week in our Berlin office.", {}, RemoteType.HYBRID),
        ("London, UK", "This role is fully onsite in our London office.", {}, RemoteType.ONSITE),
        ("Lisbon, Portugal", "We are a remote-first company; you can work fully remote from anywhere in Europe.", {},
         RemoteType.REMOTE),
        ("Paris", "", {"workplace_type": "onsite"}, RemoteType.ONSITE),
        ("Amsterdam", "", {}, RemoteType.UNKNOWN),
    ],
)
def test_detect_remote_type(location: str, description: str, hints: dict, expected: RemoteType) -> None:
    remote_type, evidence = geo.detect_remote_type(location, description, hints, "AI Engineer")
    assert remote_type == expected
    for ev in evidence:
        if ev["source"] in ("location", "description"):
            assert ev["quote"] in f"{location}\n{description}"


def test_remote_hints_from_raw() -> None:
    assert geo.remote_hints_from_raw({"workplaceType": "remote"}, "ashby").get("workplace_type") == "remote"
    assert geo.remote_hints_from_raw({}, "remoteok").get("remote_only_source") is True


@pytest.mark.parametrize(
    ("location", "description", "kind_or_label"),
    [
        ("Remote - US", "", "US only"),
        ("Remote (Worldwide)", "", "worldwide"),
        ("Remote", "We hire anywhere in the world.", "worldwide"),
        ("Remote (EMEA)", "", "EMEA"),
        ("Remote", "You must be based in the European Union.", "EU"),
        ("Remote", "This role is open to candidates in the UK only.", "UK only"),
    ],
)
def test_detect_remote_scope(location: str, description: str, kind_or_label: str) -> None:
    scope = geo.detect_remote_scope(location, description, "AI Engineer")
    assert kind_or_label.lower() in (scope.label or "").lower()


def test_timezone_requirements() -> None:
    reqs = geo.detect_timezone_requirements("You must be able to work within UTC-3 to UTC+3.")
    assert reqs and reqs[0].min_offset == -3 and reqs[0].max_offset == 3
    overlap = geo.detect_timezone_requirements("We need at least 4 hours of overlap with EST.")
    assert overlap and overlap[0].kind in ("overlap", "hours")
    scope = geo.detect_remote_scope("Remote", "Candidates must be in a timezone between UTC-3 and UTC+3.", "")
    assert scope.timezone_requirement


def _elig(**kw):
    job = {"title": "AI Engineer", "location_raw": None, "countries": [], "remote_type": RemoteType.UNKNOWN,
           "visa_sponsorship": None, "relocation": None, "hires_in_pakistan": None}
    job.update(kw)
    description = kw.pop("description", "")
    job.pop("description", None)
    if job.get("scope") is None and job["remote_type"] == RemoteType.REMOTE:
        job["scope"] = geo.detect_remote_scope(job["location_raw"], description, job["title"])
    return geo.assess_pakistan_eligibility(job, description)


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"location_raw": "Remote (Worldwide)", "remote_type": RemoteType.REMOTE}, Eligibility.YES),
        ({"location_raw": "Remote", "remote_type": RemoteType.REMOTE,
          "description": "This role is open to candidates located in the United States only."}, Eligibility.NO),
        ({"location_raw": "Remote - US", "countries": ["US"], "remote_type": RemoteType.REMOTE}, Eligibility.NO),
        ({"location_raw": "Remote (APAC)", "remote_type": RemoteType.REMOTE}, Eligibility.LIKELY),
        ({"location_raw": "Remote", "remote_type": RemoteType.REMOTE,
          "description": "We hire in Pakistan, India and Bangladesh."}, Eligibility.YES),
        ({"location_raw": "Islamabad, Pakistan", "countries": ["PK"], "remote_type": RemoteType.ONSITE},
         Eligibility.YES),
        ({"location_raw": "Berlin, Germany", "countries": ["DE"], "remote_type": RemoteType.ONSITE,
          "visa_sponsorship": SponsorshipStatus.CONFIRMED}, Eligibility.YES),
        ({"location_raw": "London, UK", "countries": ["GB"], "remote_type": RemoteType.ONSITE,
          "description": "You must already have the right to work in the UK."}, Eligibility.NO),
        ({"location_raw": "Paris, France", "countries": ["FR"], "remote_type": RemoteType.ONSITE},
         Eligibility.UNCLEAR),
    ],
)
def test_assess_pakistan_eligibility(kw: dict, expected: Eligibility) -> None:
    description = kw.get("description", "")
    status, evidence = _elig(**kw)
    assert status == expected
    for ev in evidence:  # quotes are verbatim slices of the analysed text
        assert ev["quote"] in f"{kw.get('location_raw') or ''}\n{description}\n{kw.get('title', 'AI Engineer')}"


def test_location_label() -> None:
    assert geo.location_label([{"city": "Berlin", "country_code": "DE"}], "onsite") == "Berlin (DE)"
    assert geo.location_label([], "remote") == "Remote"
