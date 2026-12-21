"""Currency conversion: ECB daily reference rates (EUR base) + a static fallback table.

The ECB publishes ~30 currencies; PKR, AED, SAR, QAR, EGP, NGN, KES, BDT, LKR ... are not among them, so they
come from ``STATIC_PER_USD`` (approximate mid-market rates, December 2026) converted through the ECB USD rate.
Rates are stored in the ``settings`` table under key ``"_fx"`` as ``{base, rates, as_of, source, fetched_at}``.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any
from xml.etree import ElementTree

from sqlalchemy.orm import Session

from app.models import Setting

log = logging.getLogger("atlas.intel.fx")

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
SETTINGS_KEY = "_fx"
STATIC_AS_OF = "2026-12-06"

# Units of currency per 1 USD (approximate mid-market, used when no live rate is available)
STATIC_PER_USD: dict[str, float] = {
    "USD": 1.0, "EUR": 0.9239, "GBP": 0.7708, "CAD": 1.4229, "AUD": 1.5193, "NZD": 1.8587, "CHF": 0.8524,
    "SEK": 10.377, "DKK": 6.915, "NOK": 9.926, "ISK": 126.8, "PLN": 4.108, "CZK": 22.53, "HUF": 341.3,
    "RON": 4.943, "BGN": 1.807, "TRY": 50.97, "INR": 93.10, "PKR": 276.16, "BDT": 124.74, "LKR": 332.8,
    "NPR": 149.0, "AED": 3.6725, "SAR": 3.75, "QAR": 3.64, "KWD": 0.307, "BHD": 0.376, "OMR": 0.3845,
    "JOD": 0.709, "EGP": 53.92, "ILS": 3.284, "SGD": 1.2953, "HKD": 7.834, "JPY": 160.74, "KRW": 1318.9,
    "CNY": 6.686, "TWD": 33.01, "MYR": 4.185, "THB": 33.99, "IDR": 18413.0, "PHP": 64.10, "VND": 26074.0,
    "ZAR": 17.41, "NGN": 1365.6, "KES": 130.2, "GHS": 11.9, "MAD": 9.1, "BRL": 5.678, "MXN": 19.77,
    "ARS": 1619.1, "CLP": 1028.2, "COP": 3466.8, "PEN": 3.48, "UYU": 39.5, "UAH": 45.16,
}

_cache: dict[str, Any] = {"table": None, "loaded": 0.0}
_lock = threading.Lock()
_CACHE_TTL = 3600.0


def static_table() -> dict[str, Any]:
    usd_per_eur = 1 / STATIC_PER_USD["EUR"]
    rates = {cur: round(per_usd * usd_per_eur, 6) for cur, per_usd in STATIC_PER_USD.items()}
    rates["EUR"] = 1.0
    return {"base": "EUR", "rates": rates, "as_of": STATIC_AS_OF, "source": "static"}


def parse_ecb_xml(xml: bytes | str) -> tuple[str, dict[str, float]]:
    """Parse the ECB daily feed → (date, {currency: units per 1 EUR})."""
    root = ElementTree.fromstring(xml)
    as_of = ""
    rates: dict[str, float] = {}
    for el in root.iter():
        if not el.tag.endswith("Cube"):
            continue
        if "time" in el.attrib:
            as_of = el.attrib["time"]
        if "currency" in el.attrib and "rate" in el.attrib:
            rates[el.attrib["currency"].upper()] = float(el.attrib["rate"])
    if "USD" not in rates or not as_of:
        raise ValueError("ECB feed did not contain a dated USD rate")
    return as_of, rates


def build_table(as_of: str, ecb_rates: dict[str, float]) -> dict[str, Any]:
    """EUR-based table: ECB rates + static currencies converted through the live EUR/USD rate."""
    rates = {"EUR": 1.0, **ecb_rates}
    usd = ecb_rates["USD"]
    static_added = []
    for cur, per_usd in STATIC_PER_USD.items():
        if cur not in rates:
            rates[cur] = round(per_usd * usd, 6)
            static_added.append(cur)
    return {"base": "EUR", "rates": rates, "as_of": as_of, "source": "ecb", "static_currencies": static_added,
            "fetched_at": datetime.now(UTC).isoformat()}


def _fetch_ecb() -> bytes:
    """ECB feed via the shared polite client. www.ecb.europa.eu chains to a Sectigo root that some certifi
    bundles cannot verify (the server omits the cross-signed intermediate); in that case retry once with the
    operating system's trust store (``truststore``, when installed). Verification is never disabled."""
    from app.core.http import get_http

    http = get_http()
    try:
        return http.get(ECB_URL).content
    except Exception as exc:
        if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            raise
        try:
            import ssl

            import httpx
            import truststore
        except ImportError:
            raise exc from None
        log.warning("ECB certificate chain not verifiable with the bundled CA set; retrying with the OS trust store")
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        headers = {"User-Agent": http.client.headers.get("User-Agent", "Atlas Apply")}
        from app.core.http import GUARD_HOOKS

        with httpx.Client(verify=ctx, timeout=30.0, headers=headers, follow_redirects=True,
                          event_hooks=GUARD_HOOKS) as client:
            resp = client.get(ECB_URL)
            resp.raise_for_status()
            return resp.content


def refresh_rates(db: Session) -> dict[str, Any]:
    """Download the ECB feed and store it under settings["_fx"]. Raises on network/parse errors."""
    as_of, ecb = parse_ecb_xml(_fetch_ecb())
    table = build_table(as_of, ecb)
    row = db.get(Setting, SETTINGS_KEY)
    if row is None:
        db.add(Setting(key=SETTINGS_KEY, value=table))
    else:
        row.value = table
    db.flush()
    with _lock:
        _cache.update(table=table, loaded=time.monotonic())
    return table


def get_rates(db: Session | None = None) -> dict[str, Any]:
    """Current table (stored ECB rates if present, else the static fallback). Cached in-process for 1h."""
    with _lock:
        if _cache["table"] is not None and time.monotonic() - _cache["loaded"] < _CACHE_TTL:
            return _cache["table"]
    table: dict[str, Any] | None = None
    try:
        if db is not None:
            row = db.get(Setting, SETTINGS_KEY)
            table = dict(row.value) if row and row.value.get("rates") else None
        else:
            from app.db import session_scope

            with session_scope() as s:
                row = s.get(Setting, SETTINGS_KEY)
                table = dict(row.value) if row and row.value.get("rates") else None
    except Exception:  # pragma: no cover - DB not initialised (scripts) → static
        log.debug("fx rates unavailable from DB; using static table", exc_info=True)
    if table is None:
        table = static_table()
    else:
        # currencies missing from the stored table fall back to static rates
        static = static_table()["rates"]
        usd = table["rates"].get("USD") or static["USD"]
        for cur, per_usd in STATIC_PER_USD.items():
            table["rates"].setdefault(cur, round(per_usd * usd, 6))
    with _lock:
        _cache.update(table=table, loaded=time.monotonic())
    return table


def clear_cache() -> None:
    with _lock:
        _cache.update(table=None, loaded=0.0)


def convert(amount: float | None, from_cur: str | None, to_cur: str, table: dict[str, Any] | None = None) -> float | None:
    if amount is None or not from_cur:
        return None
    table = table or get_rates()
    rates = table["rates"]
    f, t = from_cur.upper(), to_cur.upper()
    if f == t:
        return float(amount)
    if f not in rates or t not in rates or not rates[f]:
        return None
    return float(amount) / rates[f] * rates[t]


def to_usd(amount: float | None, currency: str | None, rates: dict[str, Any] | None = None) -> float | None:
    """Convert ``amount`` in ``currency`` to USD (None when the currency is unknown)."""
    return convert(amount, currency, "USD", rates)
