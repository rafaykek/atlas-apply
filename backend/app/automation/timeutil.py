"""Calendar helpers for automation: business days, approximate recipient time zones, send windows and
quiet hours. All inputs/outputs are timezone-aware datetimes; results are returned in UTC."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

PKT = ZoneInfo("Asia/Karachi")

# ISO 3166-1 alpha-2 -> representative business time zone (approximate for multi-zone countries).
COUNTRY_TZ: dict[str, str] = {
    "US": "America/New_York", "CA": "America/Toronto", "MX": "America/Mexico_City", "BR": "America/Sao_Paulo",
    "AR": "America/Argentina/Buenos_Aires", "CL": "America/Santiago", "CO": "America/Bogota",
    "GB": "Europe/London", "IE": "Europe/Dublin", "DE": "Europe/Berlin", "NL": "Europe/Amsterdam",
    "FR": "Europe/Paris", "ES": "Europe/Madrid", "PT": "Europe/Lisbon", "IT": "Europe/Rome",
    "CH": "Europe/Zurich", "AT": "Europe/Vienna", "BE": "Europe/Brussels", "LU": "Europe/Luxembourg",
    "SE": "Europe/Stockholm", "NO": "Europe/Oslo", "DK": "Europe/Copenhagen", "FI": "Europe/Helsinki",
    "IS": "Atlantic/Reykjavik", "PL": "Europe/Warsaw", "CZ": "Europe/Prague", "SK": "Europe/Bratislava",
    "HU": "Europe/Budapest", "RO": "Europe/Bucharest", "BG": "Europe/Sofia", "GR": "Europe/Athens",
    "EE": "Europe/Tallinn", "LV": "Europe/Riga", "LT": "Europe/Vilnius", "UA": "Europe/Kyiv",
    "HR": "Europe/Zagreb", "SI": "Europe/Ljubljana", "RS": "Europe/Belgrade", "CY": "Asia/Nicosia",
    "MT": "Europe/Malta", "TR": "Europe/Istanbul", "IL": "Asia/Jerusalem", "AE": "Asia/Dubai",
    "SA": "Asia/Riyadh", "QA": "Asia/Qatar", "BH": "Asia/Bahrain", "KW": "Asia/Kuwait", "OM": "Asia/Muscat",
    "EG": "Africa/Cairo", "MA": "Africa/Casablanca", "NG": "Africa/Lagos", "KE": "Africa/Nairobi",
    "ZA": "Africa/Johannesburg", "PK": "Asia/Karachi", "IN": "Asia/Kolkata", "BD": "Asia/Dhaka",
    "LK": "Asia/Colombo", "SG": "Asia/Singapore", "MY": "Asia/Kuala_Lumpur", "ID": "Asia/Jakarta",
    "TH": "Asia/Bangkok", "VN": "Asia/Ho_Chi_Minh", "PH": "Asia/Manila", "HK": "Asia/Hong_Kong",
    "TW": "Asia/Taipei", "CN": "Asia/Shanghai", "JP": "Asia/Tokyo", "KR": "Asia/Seoul",
    "AU": "Australia/Sydney", "NZ": "Pacific/Auckland",
}

COUNTRY_ALIASES: dict[str, str] = {
    "united states": "US", "united states of america": "US", "usa": "US", "u.s.": "US", "u.s.a.": "US",
    "america": "US", "canada": "CA", "mexico": "MX", "brazil": "BR", "argentina": "AR", "chile": "CL",
    "colombia": "CO", "united kingdom": "GB", "uk": "GB", "u.k.": "GB", "great britain": "GB",
    "britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "ireland": "IE", "germany": "DE", "deutschland": "DE", "netherlands": "NL", "the netherlands": "NL",
    "holland": "NL", "france": "FR", "spain": "ES", "portugal": "PT", "italy": "IT", "switzerland": "CH",
    "austria": "AT", "belgium": "BE", "luxembourg": "LU", "sweden": "SE", "norway": "NO", "denmark": "DK",
    "finland": "FI", "iceland": "IS", "poland": "PL", "czech republic": "CZ", "czechia": "CZ",
    "slovakia": "SK", "hungary": "HU", "romania": "RO", "bulgaria": "BG", "greece": "GR", "estonia": "EE",
    "latvia": "LV", "lithuania": "LT", "ukraine": "UA", "croatia": "HR", "slovenia": "SI", "serbia": "RS",
    "cyprus": "CY", "malta": "MT", "turkey": "TR", "türkiye": "TR", "israel": "IL",
    "united arab emirates": "AE", "uae": "AE", "dubai": "AE", "saudi arabia": "SA", "qatar": "QA",
    "bahrain": "BH", "kuwait": "KW", "oman": "OM", "egypt": "EG", "morocco": "MA", "nigeria": "NG",
    "kenya": "KE", "south africa": "ZA", "pakistan": "PK", "india": "IN", "bangladesh": "BD",
    "sri lanka": "LK", "singapore": "SG", "malaysia": "MY", "indonesia": "ID", "thailand": "TH",
    "vietnam": "VN", "viet nam": "VN", "philippines": "PH", "hong kong": "HK", "taiwan": "TW", "china": "CN",
    "japan": "JP", "south korea": "KR", "korea": "KR", "australia": "AU", "new zealand": "NZ",
}


def country_code(country: str | None) -> str | None:
    if not country:
        return None
    raw = country.strip()
    if len(raw) == 2 and raw.upper() in COUNTRY_TZ:
        return raw.upper()
    key = raw.lower().strip(" .")
    if key in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[key]
    # "Berlin, Germany" / "Remote (UK)" -> try the last comma/paren separated token
    for token in reversed([t.strip(" .()") for t in raw.replace("(", ",").replace(")", ",").split(",")]):
        if not token:
            continue
        if len(token) == 2 and token.upper() in COUNTRY_TZ:
            return token.upper()
        if token.lower() in COUNTRY_ALIASES:
            return COUNTRY_ALIASES[token.lower()]
    return None


def tz_for_country(country: str | None) -> tzinfo:
    """Approximate business time zone for a country name/ISO code; UTC when unknown."""
    code = country_code(country)
    if code and code in COUNTRY_TZ:
        return ZoneInfo(COUNTRY_TZ[code])
    return UTC


def add_business_days(start: datetime, days: int) -> datetime:
    """``start`` + ``days`` working days (Mon–Fri), keeping the time of day."""
    current = start
    remaining = max(0, int(days))
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def next_window_start(
    now: datetime, tz: tzinfo, start_hour: int = 9, end_hour: int = 17, *, jitter_minutes: int = 0
) -> datetime | None:
    """None when ``now`` is inside the recipient's business window (weekday, start ≤ hour < end); otherwise
    the UTC datetime when the next window opens (+ optional random jitter so sends look human)."""
    local = now.astimezone(tz)
    if local.weekday() < 5 and start_hour <= local.hour < end_hour:
        return None
    candidate = local.replace(hour=start_hour, minute=0, second=0, microsecond=0)
    if candidate <= local:  # today's window already opened (and, since we are outside it, closed)
        candidate += timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    # Re-anchor on the wall clock in ``tz`` (DST-safe) before converting.
    candidate = datetime(candidate.year, candidate.month, candidate.day, start_hour, tzinfo=tz)
    if jitter_minutes > 0:
        candidate += timedelta(minutes=random.randint(0, jitter_minutes))
    return candidate.astimezone(UTC)


def in_quiet_hours(now: datetime, quiet: tuple[int, int] | list[int] | None, tz: tzinfo = PKT) -> bool:
    if not quiet:
        return False
    start, end = int(quiet[0]) % 24, int(quiet[1]) % 24
    if start == end:
        return False
    hour = now.astimezone(tz).hour
    return start <= hour < end if start < end else (hour >= start or hour < end)


def quiet_hours_end(now: datetime, quiet: tuple[int, int] | list[int], tz: tzinfo = PKT) -> datetime:
    """UTC datetime when the current quiet period ends (call only when ``in_quiet_hours``)."""
    end = int(quiet[1]) % 24
    local = now.astimezone(tz)
    candidate = datetime(local.year, local.month, local.day, end, tzinfo=tz)
    if candidate <= local:
        nxt = local + timedelta(days=1)
        candidate = datetime(nxt.year, nxt.month, nxt.day, end, tzinfo=tz)
    return candidate.astimezone(UTC)


def next_utc_midnight(now: datetime, minutes_after: int = 5) -> datetime:
    base = now.astimezone(UTC) + timedelta(days=1)
    return base.replace(hour=0, minute=minutes_after, second=0, microsecond=0)


def start_of_utc_day(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
