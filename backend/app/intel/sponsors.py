"""Official visa-sponsor registers → table ``sponsor_register``.

* GB — Home Office "Register of licensed sponsors: workers": the GOV.UK publication links a CSV attachment
  (~140k rows, ~11 MB). The current link is found via the GOV.UK Content API (fallback: parse the HTML page);
  the CSV is streamed to a temp file and parsed row by row.
* NL — IND public register of recognised sponsors, "Work" register (regular labour + highly skilled migrants):
  a single HTML table (organisation, KvK number) on ind.nl.

``refresh_registers`` replaces each country's rows inside one transaction (download first, so the database is
never locked while waiting on the network). ``lookup_sponsor`` matches conservatively: legal suffixes are
stripped, exact normalised matches win, then "core" names (geographic/descriptor suffixes removed, only when
unambiguous), then a strict fuzzy match.
"""

from __future__ import annotations

import csv
import html as html_lib
import io
import logging
import os
import re
import tempfile
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.intel.text import fold
from app.models import Company, SponsorRegisterEntry

log = logging.getLogger("atlas.intel.sponsors")

UK_PAGE_URL = "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"
UK_CONTENT_API = "https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers"
NL_REGISTER_URL = "https://ind.nl/en/public-register-recognised-sponsors/public-register-work"
NL_ROUTE = "Work (regular labour and highly skilled migrants)"
MIN_ROWS = {"GB": 50_000, "NL": 5_000}  # sanity floor for a full live download
SUPPORTED = ("GB", "NL")
_BATCH = 5000

_LEGAL_SUFFIXES = {
    "ltd", "limited", "plc", "llp", "lp", "llc", "inc", "incorporated", "corp", "corporation", "co", "company", "gmbh",
    "ag", "kg", "se", "sa", "sas", "sarl", "srl", "spa", "bv", "nv", "ab", "as", "asa", "oy", "oyj", "aps", "pty",
    "pvt", "private", "pte", "ug", "cv", "vof", "ev", "mbh", "kgaa", "sl", "slu", "lda", "sp", "zoo", "doo", "kft",
    "holding", "holdings", "uk", "the", "cic", "cio", "ltda", "and",
}
_GEO_QUALIFIERS = {"uk", "gb", "united", "kingdom", "england", "london", "europe", "european", "eu", "emea",
                   "international", "intl", "global", "worldwide", "netherlands", "nederland", "nl", "holland",
                   "benelux", "group", "operations", "services", "branch", "dutch"}
_DESCRIPTORS = {"technologies", "technology", "tech", "labs", "lab", "software", "systems", "solutions", "ai",
                "digital", "platforms", "platform", "io", "hq", "studio", "studios", "app", "apps", "data", "bank",
                "group", "international", "global"}


def normalize_company_name(name: str | None) -> str:
    """Lower-case, accent-free, punctuation-free name without trailing legal suffixes or "t/a" part."""
    if not name:
        return ""
    s = fold(name)
    s = re.split(r"\s+(?:t/a|t\.a\.|trading\s+as)\s+", s)[0]
    s = re.sub(r"\([^)]*\)", " ", s)  # "(UK)", "(Dutch branch)"
    s = s.replace("&", " and ").replace("+", " and ")
    s = re.sub(r"['’`\".]", "", s)  # B.V. → bv, Booking.com → bookingcom
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    words = s.split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    while len(words) > 1 and words[0] == "the":
        words.pop(0)
    # "b v" / "n v" written with spaces
    while len(words) > 2 and " ".join(words[-2:]) in ("b v", "n v", "s a", "s l", "p l c"):
        words = words[:-2]
    return " ".join(words)


def trading_name(name: str) -> str | None:
    parts = re.split(r"\s+(?:t/a|T/A|T/a|t\.a\.|trading\s+as)\s+", name, maxsplit=1, flags=re.I)
    return normalize_company_name(parts[1]) if len(parts) == 2 else None


def core_name(normalized: str, *, descriptors: bool = False) -> str:
    words = normalized.split()
    strip = _GEO_QUALIFIERS | (_DESCRIPTORS if descriptors else set())
    while len(words) > 1 and words[-1] in strip | _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


# --------------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------------


def parse_uk_csv(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Stream-parse the Home Office CSV (header: Organisation Name, Town/City, County, Type & Rating, Route)."""
    reader = csv.reader(lines)
    header = next(reader, None)
    if not header:
        return
    cols = {h.strip().lower(): i for i, h in enumerate(header)}

    def col(*names: str) -> int | None:
        for n in names:
            for h, i in cols.items():
                if h.startswith(n):
                    return i
        return None

    i_org, i_town, i_county = col("organisation", "organization"), col("town"), col("county")
    i_rating, i_route = col("type & rating", "type and rating", "type"), col("route")
    if i_org is None:
        raise ValueError(f"unexpected UK register header: {header}")
    for row in reader:
        if not row or len(row) <= i_org:
            continue
        org = re.sub(r"\s+", " ", row[i_org]).strip()
        if not org:
            continue

        def get(i: int | None, row: list[str] = row) -> str | None:
            return re.sub(r"\s+", " ", row[i]).strip() or None if i is not None and i < len(row) else None

        town = get(i_town)
        county = get(i_county)
        yield {
            "organisation": org[:400],
            "town": (", ".join(x for x in (town, county) if x) or None),
            "rating": get(i_rating),
            "route": get(i_route),
        }


def parse_nl_html(page: str) -> tuple[list[dict[str, Any]], str | None]:
    """Rows of the IND "Work" register table + the "last updated" date (ISO) if present."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page, "lxml")
    updated = None
    m = re.search(r"last\s+updated\s+on\s+(\d{1,2}\s+\w+\s+\d{4})", soup.get_text(" "), re.I)
    if m:
        try:
            updated = datetime.strptime(m.group(1), "%d %B %Y").date().isoformat()
        except ValueError:
            updated = m.group(1)
    rows: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th")]
        if headers and not any("organisation" in h or "organization" in h for h in headers):
            continue
        for tr in table.select("tbody tr"):
            cells = tr.find_all(["th", "td"])
            if not cells:
                continue
            org = html_lib.unescape(cells[0].get_text(" ", strip=True))
            kvk = cells[1].get_text(strip=True) if len(cells) > 1 else None
            if org:
                rows.append({"organisation": org[:400], "kvk": kvk})
    return rows, updated


# --------------------------------------------------------------------------------------------------
# Download + refresh
# --------------------------------------------------------------------------------------------------


def find_uk_csv_url() -> tuple[str, str | None]:
    """Current CSV attachment URL (+ publication date) of the GOV.UK sponsor register."""
    from app.core.http import get_http

    http = get_http()
    try:
        data = http.get_json(UK_CONTENT_API)
        for att in (data.get("details") or {}).get("attachments") or []:
            url = att.get("url") or ""
            if url.lower().endswith(".csv") and "worker" in (att.get("title", "") + url).lower():
                return url, (data.get("public_updated_at") or "")[:10] or None
    except Exception:  # noqa: BLE001 - fall back to the HTML page
        log.warning("GOV.UK content API lookup failed; parsing the publication page", exc_info=True)
    page = http.get(UK_PAGE_URL).text
    links = re.findall(r'href="(https://assets\.publishing\.service\.gov\.uk/[^"]+?\.csv)"', page)
    if not links:
        raise ValueError("no CSV attachment found on the GOV.UK sponsor register page")
    url = next((u for u in links if "worker" in u.lower()), links[0])
    m = re.search(r"(\d{4}-\d{2}-\d{2})\.csv$", url)
    return url, m.group(1) if m else None


def download_to_file(url: str, path: str, attempts: int = 3) -> int:
    """Stream ``url`` to ``path`` through the shared HTTP client (UA, pooling) with simple retries."""
    from app.core.http import HttpError, get_http

    client = get_http().client
    last: Exception | None = None
    for _ in range(attempts):
        try:
            size = 0
            with client.stream("GET", url, timeout=120.0) as resp:
                if resp.status_code != 200:
                    raise HttpError(f"GET {url} -> HTTP {resp.status_code}", status=resp.status_code)
                with open(path, "wb") as fh:
                    for chunk in resp.iter_bytes(65536):
                        fh.write(chunk)
                        size += len(chunk)
            return size
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("download of %s failed: %s", url, exc)
    raise HttpError(f"download failed after {attempts} attempts: {last}")


def _rows_for_db(country: str, rows: Iterable[dict[str, Any]], register_date: str | None,
                 loaded_at: datetime) -> Iterator[dict[str, Any]]:
    for r in rows:
        base = {
            "country": country,
            "organisation": r["organisation"],
            "town": r.get("town"),
            "route": (r.get("route") or (NL_ROUTE if country == "NL" else None)),
            "rating": r.get("rating") or ("Recognised sponsor" if country == "NL" else None),
            "register_date": register_date,
            "loaded_at": loaded_at,
        }
        norm = normalize_company_name(r["organisation"])
        if norm:
            yield {**base, "normalized_name": norm[:400]}
        ta = trading_name(r["organisation"])
        if ta and ta != norm:
            yield {**base, "normalized_name": ta[:400]}


def replace_country(db: Session, country: str, rows: Iterable[dict[str, Any]], register_date: str | None) -> int:
    """Atomically replace all rows for ``country`` (savepoint; the caller commits)."""
    loaded_at = datetime.now(UTC)
    count = 0
    table = SponsorRegisterEntry.__table__
    with db.begin_nested():
        db.execute(delete(SponsorRegisterEntry).where(SponsorRegisterEntry.country == country))
        batch: list[dict[str, Any]] = []
        for row in _rows_for_db(country, rows, register_date, loaded_at):
            batch.append(row)
            if len(batch) >= _BATCH:
                db.execute(insert(table), batch)
                count += len(batch)
                batch = []
        if batch:
            db.execute(insert(table), batch)
            count += len(batch)
    lookup_cache_clear()
    return count


def refresh_uk(db: Session, *, min_rows: int | None = None) -> dict[str, Any]:
    url, published = find_uk_csv_url()
    fd, path = tempfile.mkstemp(prefix="uk_sponsors_", suffix=".csv")
    os.close(fd)
    try:
        size = download_to_file(url, path)
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
            parsed = list(parse_uk_csv(fh))
        floor = MIN_ROWS["GB"] if min_rows is None else min_rows
        if len(parsed) < floor:
            raise ValueError(f"UK register looks truncated ({len(parsed)} rows < {floor})")
        date = published or (re.search(r"(\d{4}-\d{2}-\d{2})", url) or [None])[0]  # type: ignore[index]
        stored = replace_country(db, "GB", parsed, date)
        return {"country": "GB", "rows": len(parsed), "stored": stored, "bytes": size, "url": url,
                "register_date": date}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def refresh_nl(db: Session, *, min_rows: int | None = None) -> dict[str, Any]:
    from app.core.http import get_http

    page = get_http().get(NL_REGISTER_URL).text
    rows, updated = parse_nl_html(page)
    floor = MIN_ROWS["NL"] if min_rows is None else min_rows
    if len(rows) < floor:
        raise ValueError(f"NL register looks truncated ({len(rows)} rows < {floor})")
    stored = replace_country(db, "NL", rows, updated)
    return {"country": "NL", "rows": len(rows), "stored": stored, "url": NL_REGISTER_URL, "register_date": updated}


def refresh_registers(db: Session, countries: Iterable[str] = SUPPORTED) -> dict[str, Any]:
    """Refresh each register independently (one failing source doesn't block the other); commits per country."""
    result: dict[str, Any] = {"ok": [], "errors": {}}
    for country in countries:
        fn = {"GB": refresh_uk, "NL": refresh_nl}.get(country)
        if fn is None:
            continue
        try:
            info = fn(db)
            db.commit()
            result[country] = info
            result["ok"].append(country)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            log.exception("sponsor register refresh failed for %s", country)
            result["errors"][country] = str(exc)[:500]
    lookup_cache_clear()
    return result


# --------------------------------------------------------------------------------------------------
# Lookup
# --------------------------------------------------------------------------------------------------

_lookup_cache: dict[tuple[str, str], tuple[str, str] | None] = {}


def lookup_cache_clear() -> None:
    _lookup_cache.clear()


def register_loaded(db: Session, country: str) -> bool:
    return bool(db.scalar(select(SponsorRegisterEntry.id).where(SponsorRegisterEntry.country == country).limit(1)))


def register_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(SponsorRegisterEntry.country, func.count()).group_by(SponsorRegisterEntry.country)).all()
    return {c: int(n) for c, n in rows}


def _match(db: Session, company_name: str, country: str) -> tuple[str, str] | None:
    """(matched normalized_name, match_type) or None. match_type: exact | core | descriptor | fuzzy."""
    key = normalize_company_name(company_name)
    if len(key) < 2:
        return None
    cache_key = (country, key)
    if cache_key in _lookup_cache:
        return _lookup_cache[cache_key]
    result: tuple[str, str] | None = None
    exact = db.scalar(select(SponsorRegisterEntry.normalized_name).where(
        SponsorRegisterEntry.country == country, SponsorRegisterEntry.normalized_name == key).limit(1))
    if exact:
        result = (exact, "exact")
    else:
        first = key.split()[0]
        candidates = db.scalars(
            select(SponsorRegisterEntry.normalized_name).where(
                SponsorRegisterEntry.country == country,
                SponsorRegisterEntry.normalized_name >= first,
                SponsorRegisterEntry.normalized_name < first + "\x7f",
            ).distinct().limit(5000)
        ).all()
        candidates = [c for c in candidates if c == first or c.startswith(first + " ") or c.startswith(first)]
        kcore = core_name(key)
        core_hits = sorted({c for c in candidates if core_name(c) == kcore and len(kcore) >= 3})
        if core_hits:
            result = (min(core_hits, key=len), "core")
        else:
            kdesc = core_name(key, descriptors=True)
            desc_hits = {c for c in candidates if core_name(c, descriptors=True) == kdesc}
            distinct_orgs = {core_name(c) for c in desc_hits}
            if desc_hits and len(kdesc) >= 4 and len(distinct_orgs) == 1:
                result = (min(desc_hits, key=len), "descriptor")
            else:
                scored = sorted(((fuzz.ratio(key, c), c) for c in candidates if abs(len(c) - len(key)) <= 4),
                                reverse=True)
                if scored and scored[0][0] >= 93 and len(key) >= 6 and (len(scored) == 1 or scored[1][0] < scored[0][0]
                                                                         or core_name(scored[1][1]) == core_name(
                            scored[0][1])):
                    result = (scored[0][1], "fuzzy")
    _lookup_cache[cache_key] = result
    return result


def lookup_sponsor(db: Session, company_name: str, country: str) -> SponsorRegisterEntry | None:
    """Best register entry for ``company_name`` in ``country`` (GB/NL) or None (conservative matching)."""
    country = country.upper()
    m = _match(db, company_name, country)
    if m is None:
        return None
    rows = db.scalars(select(SponsorRegisterEntry).where(
        SponsorRegisterEntry.country == country, SponsorRegisterEntry.normalized_name == m[0])).all()
    if not rows:
        return None
    rows.sort(key=lambda r: (0 if (r.route or "").startswith(("Skilled Worker", "Work")) else 1,
                             0 if "A rating" in (r.rating or "") or country == "NL" else 1))
    return rows[0]


def sponsor_status_for(db: Session, company: Company | str, countries: Iterable[str] = SUPPORTED) -> dict[str, Any]:
    """``{"GB": {licensed, routes, rating, matched_name, match, town, register_date, checked_at}, "NL": {...}}``.

    Countries whose register has never been loaded are omitted (unknown ≠ not licensed).
    """
    names: list[str] = []
    if isinstance(company, Company):
        names = [company.name]
    else:
        names = [company]
    now = datetime.now(UTC).isoformat()
    out: dict[str, Any] = {}
    for country in countries:
        country = country.upper()
        if not register_loaded(db, country):
            continue
        match = None
        for n in names:
            match = _match(db, n, country)
            if match:
                break
        if match is None:
            out[country] = {"licensed": False, "matched_name": None, "checked_at": now}
            continue
        rows = db.scalars(select(SponsorRegisterEntry).where(
            SponsorRegisterEntry.country == country, SponsorRegisterEntry.normalized_name == match[0])).all()
        routes = sorted({r.route for r in rows if r.route})
        ratings = sorted({r.rating for r in rows if r.rating})
        out[country] = {
            "licensed": True,
            "routes": routes,
            "rating": "; ".join(ratings) or None,
            "matched_name": rows[0].organisation if rows else None,
            "match": match[1],
            "town": rows[0].town if rows else None,
            "register_date": rows[0].register_date if rows else None,
            "checked_at": now,
            "source_url": UK_PAGE_URL if country == "GB" else NL_REGISTER_URL,
        }
    return out


def iter_uk_rows_from_text(text: str) -> list[dict[str, Any]]:
    """Helper for tests/scripts: parse CSV text already in memory."""
    return list(parse_uk_csv(io.StringIO(text)))
