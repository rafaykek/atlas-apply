"""Country names, aliases and default currencies used for answer keys and letter logistics."""

from __future__ import annotations

import re

COUNTRY_NAMES = {
    "US": "the United States", "GB": "the United Kingdom", "DE": "Germany", "NL": "the Netherlands",
    "CA": "Canada", "IE": "Ireland", "FR": "France", "ES": "Spain", "PT": "Portugal", "SE": "Sweden",
    "DK": "Denmark", "FI": "Finland", "NO": "Norway", "CH": "Switzerland", "AT": "Austria", "BE": "Belgium",
    "PL": "Poland", "CZ": "Czechia", "EE": "Estonia", "IT": "Italy", "LU": "Luxembourg", "AU": "Australia",
    "NZ": "New Zealand", "SG": "Singapore", "AE": "the United Arab Emirates", "SA": "Saudi Arabia",
    "QA": "Qatar", "JP": "Japan", "PK": "Pakistan", "IN": "India", "IL": "Israel", "EU": "the European Union",
    "REMOTE": "international remote roles",
}

# (regex, code) — checked in order; first match wins.
COUNTRY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.I), code)
    for p, code in [
        (r"\bunited states\b|\bu\.s\.a?\.?(?![a-z])|(?-i:\bUSA?\b)|\bamerica\b", "US"),
        (r"\bunited kingdom\b|\bu\.k\.(?![a-z])|\bUK\b|\bgreat britain\b|\bbritain\b|\bengland\b|\bscotland\b", "GB"),
        (r"\bgermany\b|\bdeutschland\b|\bgerman\b", "DE"),
        (r"\bnetherlands\b|\bholland\b|\bdutch\b", "NL"),
        (r"\bcanada\b|\bcanadian\b", "CA"),
        (r"\bireland\b|\birish\b", "IE"),
        (r"\bfrance\b|\bfrench\b", "FR"),
        (r"\bspain\b", "ES"),
        (r"\bportugal\b", "PT"),
        (r"\bsweden\b|\bswedish\b", "SE"),
        (r"\bdenmark\b|\bdanish\b", "DK"),
        (r"\bfinland\b", "FI"),
        (r"\bnorway\b", "NO"),
        (r"\bswitzerland\b|\bswiss\b", "CH"),
        (r"\baustria\b", "AT"),
        (r"\bbelgium\b", "BE"),
        (r"\bpoland\b", "PL"),
        (r"\bczech", "CZ"),
        (r"\bestonia\b", "EE"),
        (r"\bitaly\b", "IT"),
        (r"\bluxembourg\b", "LU"),
        (r"\baustralia\b", "AU"),
        (r"\bnew zealand\b", "NZ"),
        (r"\bsingapore\b", "SG"),
        (r"\bunited arab emirates\b|(?-i:\bUAE\b)|\bdubai\b|\babu dhabi\b", "AE"),
        (r"\bsaudi\b", "SA"),
        (r"\bqatar\b", "QA"),
        (r"\bjapan\b", "JP"),
        (r"\bpakistan\b", "PK"),
        (r"\bindia\b", "IN"),
        (r"\bisrael\b", "IL"),
        (r"\beuropean union\b|\bthe eu\b|(?-i:\bEU\b|\bEEA\b)|\beurope\b", "EU"),
    ]
]

DEFAULT_CURRENCY = {
    "US": "USD", "GB": "GBP", "CA": "CAD", "AU": "AUD", "NZ": "NZD", "CH": "CHF", "SE": "SEK", "DK": "DKK",
    "NO": "NOK", "PL": "PLN", "CZ": "CZK", "SG": "SGD", "AE": "AED", "SA": "SAR", "QA": "QAR", "JP": "JPY",
    "PK": "PKR", "IN": "INR", "IL": "ILS", "REMOTE": "USD",
}
EURO = {"DE", "NL", "IE", "FR", "ES", "PT", "FI", "AT", "BE", "EE", "IT", "LU", "EU"}

CURRENCY_PATTERNS = [
    (re.compile(r"\bEUR\b|€|\beuros?\b", re.I), "EUR"),
    (re.compile(r"\bGBP\b|£|\bpounds?\b", re.I), "GBP"),
    (re.compile(r"\bCAD\b|\bC\$", re.I), "CAD"),
    (re.compile(r"\bAUD\b|\bA\$", re.I), "AUD"),
    (re.compile(r"\bCHF\b", re.I), "CHF"),
    (re.compile(r"\bSEK\b", re.I), "SEK"),
    (re.compile(r"\bUSD\b|US\$|\$", re.I), "USD"),
    (re.compile(r"\bPKR\b|\brupees?\b", re.I), "PKR"),
]


def country_in_text(text: str | None) -> str | None:
    for pat, code in COUNTRY_PATTERNS:
        if pat.search(text or ""):
            return code
    return None


def currency_in_text(text: str | None) -> str | None:
    for pat, code in CURRENCY_PATTERNS:
        if pat.search(text or ""):
            return code
    return None


def default_currency(country: str | None) -> str:
    if not country:
        return "USD"
    if country in EURO:
        return "EUR"
    return DEFAULT_CURRENCY.get(country, "USD")


def country_name(code: str | None) -> str:
    if not code:
        return "the job's country"
    return COUNTRY_NAMES.get(code.upper(), code.upper())
