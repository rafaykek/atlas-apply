"""Salary parsing / USD normalisation and ECB exchange rates."""

from __future__ import annotations

import httpx
import pytest
import respx

from app.intel import fx, salary
from app.models.tables import Setting

RATES = fx.static_table()


def usd(amount: float, cur: str) -> float:
    return fx.to_usd(amount, cur, RATES)


@pytest.mark.parametrize(
    ("text", "hint", "expected"),
    [
        ("Salary: €70k–85k per year", "DE", (70_000, 85_000, "EUR", "year")),
        ("Compensation: EUR 70,000 - 85,000 gross per year", None, (70_000, 85_000, "EUR", "year")),
        ("The base salary range for this role is $120,000–$150,000 USD.", "US", (120_000, 150_000, "USD", "year")),
        ("£60-70k + equity", "GB", (60_000, 70_000, "GBP", "year")),
        ("CAD 100k+", "CA", (100_000, None, "CAD", "year")),  # open-ended: a floor only
        ("Pay: $50/hr (contract)", "US", (50, 50, "USD", "hour")),
        ("USD 4,000/month, paid via Deel", None, (4_000, 4_000, "USD", "month")),
        ("Salary: ₹25,00,000 per annum", "IN", (2_500_000, 2_500_000, "INR", "year")),
        ("PKR 500,000/month", "PK", (500_000, 500_000, "PKR", "month")),
        ("Rs. 350,000 - 450,000 per month", "PK", (350_000, 450_000, "PKR", "month")),
        ("12-18 LPA", "IN", (1_200_000, 1_800_000, "INR", "year")),
        ("CHF 120'000 – 140'000", "CH", (120_000, 140_000, "CHF", "year")),
        ("Base pay: $140,000 - $170,000", "CA", (140_000, 170_000, "CAD", "year")),
        ("€450 - €550 per day", "NL", (450, 550, "EUR", "day")),
    ],
)
def test_parse_salary(text: str, hint: str | None, expected: tuple) -> None:
    info = salary.parse_salary(text, hint, RATES)
    assert info is not None, text
    assert (info.min, info.max, info.currency, info.period) == expected
    factor = salary.PERIOD_FACTORS[info.period]
    assert info.usd_annual_min == pytest.approx(usd(expected[0] * factor, expected[2]), rel=1e-3)
    if expected[1] is None:
        assert info.usd_annual_max is None
    else:
        assert info.usd_annual_max == pytest.approx(usd(expected[1] * factor, expected[2]), rel=1e-3)


@pytest.mark.parametrize(
    "text",
    [
        "We raised $30M in Series B funding from top investors.",
        "You will manage a $2,000 monthly cloud budget.",
        "Plus a $5k signing bonus.",
        "We have 2,000 customers in 40 countries.",
        "Learning stipend of €1,000 per year.",
        "",
    ],
)
def test_parse_salary_rejects_non_salary_amounts(text: str) -> None:
    assert salary.parse_salary(text, "US", RATES) is None


def test_period_annualisation() -> None:
    assert salary.annualize(50, "hour") == 50 * 2080
    assert salary.annualize(400, "day") == 400 * 260
    assert salary.annualize(5000, "month") == 60_000
    lo, hi = salary.normalize_salary(70_000, 85_000, "EUR", "year", RATES)
    assert lo == pytest.approx(usd(70_000, "EUR"), rel=1e-3) and hi > lo
    lo, hi = salary.normalize_salary(None, 30, "USD", "hour", RATES)
    assert lo is None and hi == pytest.approx(62_400)


def test_static_table_has_required_currencies() -> None:
    for cur in ("USD", "EUR", "GBP", "PKR", "AED", "SGD", "AUD", "CAD", "CHF", "SEK", "DKK", "NOK", "INR"):
        assert RATES["rates"].get(cur), cur
    assert fx.to_usd(100, "USD", RATES) == pytest.approx(100)
    assert 0.8 < fx.to_usd(1, "EUR", RATES) < 1.4
    assert fx.to_usd(276_160, "PKR", RATES) == pytest.approx(1000, rel=0.02)
    assert fx.to_usd(100, "XYZ", RATES) is None


def test_parse_ecb_xml(fixture_path) -> None:
    as_of, rates = fx.parse_ecb_xml((fixture_path / "ecb_daily.xml").read_bytes())
    assert as_of == "2026-12-04"
    assert rates["USD"] == pytest.approx(1.0801)
    assert "GBP" in rates and "JPY" in rates
    table = fx.build_table(as_of, rates)
    assert table["base"] == "EUR" and table["rates"]["EUR"] == 1.0
    assert "PKR" in table["rates"] and "AED" in table["rates"]  # filled from the static table via EUR/USD
    assert fx.to_usd(1000, "EUR", table) == pytest.approx(1080.1, rel=1e-4)


def test_refresh_rates_stores_settings(db, fixture_path) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.get(fx.ECB_URL).mock(return_value=httpx.Response(200, content=(fixture_path / "ecb_daily.xml").read_bytes()))
        table = fx.refresh_rates(db)
        db.commit()
    assert table["as_of"] == "2026-12-04"
    stored = db.get(Setting, fx.SETTINGS_KEY).value
    assert stored["rates"]["USD"] == pytest.approx(1.0801)
    fx.clear_cache()
    assert fx.get_rates(db)["as_of"] == "2026-12-04"


def test_get_rates_falls_back_to_static(db) -> None:
    table = fx.get_rates(db)
    assert table["source"] == "static" and table["rates"]["PKR"]


def test_refresh_rates_raises_on_bad_feed(db) -> None:
    with respx.mock() as mock:
        mock.get(fx.ECB_URL).mock(return_value=httpx.Response(200, content=b"<html>maintenance</html>"))
        with pytest.raises(Exception):  # noqa: B017 - any parse/HTTP error propagates to the task (retry)
            fx.refresh_rates(db)
    assert db.get(Setting, fx.SETTINGS_KEY) is None
