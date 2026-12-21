"""UK Home Office / Dutch IND sponsor registers: parsing (trimmed real fixtures), storage, matching, live check.

Live test (downloads the real registers; skipped unless selected):
    .venv/bin/python -m pytest -m live tests/intel/test_sponsors.py
Set ATLAS_LIVE_FULL_REGISTERS=1 to also run a full GB+NL refresh into the test database.
"""

from __future__ import annotations

import io
import json
import os
from itertools import islice

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.intel import sponsors
from app.models.tables import Company, SponsorRegisterEntry

CSV_URL = ("https://assets.publishing.service.gov.uk/media/6b127d53aff8a57535c6979b/"
           "SP_-_Worker_and_Temporary_Worker_Web_Register_-_2026-12-04.csv")


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Anthropic Limited", "anthropic"),
        ("Wayve Technologies Ltd", "wayve technologies"),
        ("F-Secure (UK) Limited", "f secure"),
        ("Palantir Technologies UK Limited", "palantir technologies"),
        ("Booking.com B.V.", "bookingcom"),
        ("Personio SE & Co. KG", "personio"),
        ("Everest Kitchen Ltd T/A Gurkha Swindon", "everest kitchen"),
        ("  CAKE GLORY LTD LTD ", "cake glory"),
    ],
)
def test_normalize_company_name(raw: str, normalized: str) -> None:
    assert sponsors.normalize_company_name(raw) == normalized


def test_trading_name() -> None:
    assert sponsors.trading_name("Everest Kitchen Ltd T/A Gurkha Swindon") == "gurkha swindon"
    assert sponsors.trading_name("Anthropic Limited") is None


def test_parse_uk_csv(fixture_path) -> None:
    with open(fixture_path / "uk_register_sample.csv", encoding="utf-8-sig", newline="") as fh:
        rows = list(sponsors.parse_uk_csv(fh))
    assert len(rows) == 22
    anthropic = [r for r in rows if r["organisation"] == "Anthropic Limited"]
    assert {r["route"] for r in anthropic} == {"Skilled Worker", "Global Business Mobility: Senior or Specialist Worker"}
    assert anthropic[0]["town"] == "London" and anthropic[0]["rating"] == "Worker (A rating)"
    emerge = next(r for r in rows if r["organisation"].startswith("Emerge"))
    assert emerge["organisation"] == "Emerge Management & Communications Limited"  # whitespace trimmed
    assert emerge["town"] == "London, Westminster"
    with pytest.raises(ValueError):
        list(sponsors.parse_uk_csv(io.StringIO("Foo,Bar\n1,2\n")))


def test_parse_nl_html(fixture_path) -> None:
    rows, updated = sponsors.parse_nl_html((fixture_path / "nl_register_sample.html").read_text())
    assert updated == "2026-12-01"
    assert len(rows) == 27
    names = {r["organisation"] for r in rows}
    assert {"Booking.com B.V.", "Adyen N.V.", "Picnic Technologies B.V.", "A&S System Integrators B.V."} <= names
    assert all(r.get("kvk") for r in rows)


@pytest.fixture
def loaded(db, fixture_path):
    with open(fixture_path / "uk_register_sample.csv", encoding="utf-8-sig", newline="") as fh:
        sponsors.replace_country(db, "GB", list(sponsors.parse_uk_csv(fh)), "2026-12-04")
    rows, updated = sponsors.parse_nl_html((fixture_path / "nl_register_sample.html").read_text())
    sponsors.replace_country(db, "NL", rows, updated)
    db.commit()
    sponsors.lookup_cache_clear()
    return db


def test_replace_country_is_idempotent(loaded, fixture_path) -> None:
    counts = sponsors.register_counts(loaded)
    assert counts["NL"] == 27 and counts["GB"] >= 22  # T/A rows add a trading-name alias
    with open(fixture_path / "uk_register_sample.csv", encoding="utf-8-sig", newline="") as fh:
        sponsors.replace_country(loaded, "GB", list(sponsors.parse_uk_csv(fh)), "2026-12-04")
    loaded.commit()
    assert sponsors.register_counts(loaded) == counts
    assert sponsors.register_loaded(loaded, "GB") and not sponsors.register_loaded(loaded, "IE")


@pytest.mark.parametrize(
    ("name", "country", "expected"),
    [
        ("Anthropic", "GB", "Anthropic Limited"),  # exact after normalisation
        ("Wayve", "GB", "Wayve Technologies Ltd"),  # descriptor ("technologies") dropped, unambiguous
        ("Palantir Technologies", "GB", "Palantir Technologies UK Limited"),
        ("Monzo", "GB", "Monzo Bank Ltd"),
        ("Synthesia Ltd.", "GB", "Synthesia Limited"),
        ("Gurkha Swindon", "GB", "Everest Kitchen Ltd T/A Gurkha Swindon"),  # trading name
        ("Revolut", "GB", "Revolut Ltd"),  # not "Revolution Oil" / "REVOLUTION CLOTHING"
        ("Booking.com", "NL", "Booking.com B.V."),
        ("Adyen", "NL", "Adyen N.V."),
        ("Picnic", "NL", "Picnic Technologies B.V."),
        ("Revolution", "GB", None),  # ambiguous prefix of two different companies: no match
        ("Cohere", "GB", None),
        ("Anthropic", "NL", None),
    ],
)
def test_lookup_sponsor(loaded, name: str, country: str, expected: str | None) -> None:
    entry = sponsors.lookup_sponsor(loaded, name, country)
    assert (entry.organisation if entry else None) == expected


def test_sponsor_status_for(loaded) -> None:
    company = Company(name="Anthropic", normalized_name="anthropic")
    status = sponsors.sponsor_status_for(loaded, company)
    gb = status["GB"]
    assert gb["licensed"] is True and gb["matched_name"] == "Anthropic Limited"
    assert "Skilled Worker" in gb["routes"] and gb["rating"] == "Worker (A rating)"
    assert gb["checked_at"] and status["NL"] == {"licensed": False, "matched_name": None,
                                                 "checked_at": status["NL"]["checked_at"]}
    json.dumps(status)  # stored in a JSON column


def test_status_omits_unloaded_registers(db) -> None:
    assert sponsors.sponsor_status_for(db, "Anthropic") == {}


def test_refresh_registers_with_mocked_sources(db, fixture_path) -> None:
    csv_bytes = (fixture_path / "uk_register_sample.csv").read_bytes()
    with respx.mock(assert_all_called=False) as mock:
        mock.get(sponsors.UK_CONTENT_API).mock(
            return_value=httpx.Response(200, json=json.loads((fixture_path / "govuk_content_api.json").read_text())))
        mock.get(CSV_URL).mock(return_value=httpx.Response(200, content=csv_bytes))
        mock.get(sponsors.NL_REGISTER_URL).mock(
            return_value=httpx.Response(200, text=(fixture_path / "nl_register_sample.html").read_text()))
        url, date = sponsors.find_uk_csv_url()
        assert (url, date) == (CSV_URL, "2026-12-04")
        # production floors reject a truncated download and keep the previous data
        result = sponsors.refresh_registers(db)
        assert result["ok"] == [] and set(result["errors"]) == {"GB", "NL"}
        assert "truncated" in result["errors"]["GB"]
        assert sponsors.register_counts(db) == {}
        # with the floor lowered the fixtures load
        gb = sponsors.refresh_uk(db, min_rows=0)
        nl = sponsors.refresh_nl(db, min_rows=0)
        db.commit()
    assert gb["rows"] == 22 and gb["register_date"] == "2026-12-04"
    assert nl["rows"] == 27 and nl["register_date"] == "2026-12-01"
    n = db.scalar(select(func.count()).select_from(SponsorRegisterEntry).where(SponsorRegisterEntry.country == "NL"))
    assert n == 27


def test_find_uk_csv_url_falls_back_to_html(fixture_path) -> None:
    with respx.mock() as mock:
        mock.get(sponsors.UK_CONTENT_API).mock(return_value=httpx.Response(404))
        mock.get(sponsors.UK_PAGE_URL).mock(
            return_value=httpx.Response(200, text=(fixture_path / "govuk_page_snippet.html").read_text()))
        url, date = sponsors.find_uk_csv_url()
    assert url == CSV_URL and date == "2026-12-04"


# ------------------------------------------------------------------------------------------- live


@pytest.mark.live
def test_live_registers(request: pytest.FixtureRequest, db, tmp_path) -> None:
    if "live" not in (request.config.option.markexpr or ""):
        pytest.skip("live network test: run with -m live")
    try:
        url, date = sponsors.find_uk_csv_url()
        assert url.endswith(".csv") and "assets.publishing.service.gov.uk" in url
        # first ~2,000 rows of the real CSV are enough to validate the format
        from app.core.http import get_http

        with get_http().client.stream("GET", url, timeout=60.0) as resp:
            assert resp.status_code == 200
            head = "".join(islice((line + "\n" for line in resp.iter_lines()), 2000))
        rows = sponsors.iter_uk_rows_from_text(head.lstrip("﻿"))
        assert len(rows) > 1500 and all(r["organisation"] for r in rows)
        assert any(r["route"] == "Skilled Worker" for r in rows)
        nl_rows, updated = sponsors.parse_nl_html(get_http().get(sponsors.NL_REGISTER_URL).text)
        assert len(nl_rows) >= sponsors.MIN_ROWS["NL"] and updated
    except httpx.HTTPError as exc:  # pragma: no cover - network unavailable
        pytest.skip(f"network unavailable: {exc}")
    if os.environ.get("ATLAS_LIVE_FULL_REGISTERS") == "1":
        result = sponsors.refresh_registers(db)
        assert result["ok"] == ["GB", "NL"], result["errors"]
        counts = sponsors.register_counts(db)
        assert counts["GB"] >= sponsors.MIN_ROWS["GB"] and counts["NL"] >= sponsors.MIN_ROWS["NL"]
        assert sponsors.lookup_sponsor(db, "Anthropic", "GB") is not None
        assert sponsors.lookup_sponsor(db, "Booking.com", "NL") is not None
