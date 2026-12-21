"""Salary parsing: "€70k–85k", "EUR 70,000 - 85,000", "$120,000 – $150,000 USD", "£60-70k", "CAD 100k+",
"$50/hr", "USD 4,000/month", "₹25,00,000", "12-18 LPA", "PKR 500,000/month" → min/max/currency/period, normalised
to USD per year (hour × 2080, day × 260, week × 52, month × 12).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from app.intel import fx
from app.intel.text import clause_start, sentence_bounds

PERIOD_FACTORS = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}

_SYMBOLS = [
    ("US$", "USD"), ("USD$", "USD"), ("CA$", "CAD"), ("CAD$", "CAD"), ("C$", "CAD"), ("AU$", "AUD"), ("AUD$", "AUD"),
    ("A$", "AUD"), ("NZ$", "NZD"), ("SG$", "SGD"), ("S$", "SGD"), ("HK$", "HKD"), ("R$", "BRL"), ("MX$", "MXN"),
    ("€", "EUR"), ("£", "GBP"), ("₹", "INR"), ("₨", "PKR"), ("¥", "JPY"), ("₺", "TRY"), ("₩", "KRW"), ("₱", "PHP"),
    ("₦", "NGN"), ("₪", "ILS"), ("zł", "PLN"), ("Rs.", "RS"), ("Rs", "RS"), ("$", "$"), ("kr", "KR"), ("Fr.", "CHF"),
    ("CHF", "CHF"),
]
_CODES = sorted({c for c in fx.STATIC_PER_USD} | {"RMB"}, key=len, reverse=True)
_SYM_RE = "|".join(re.escape(s) for s, _ in sorted(_SYMBOLS, key=lambda x: len(x[0]), reverse=True))
_CUR = rf"(?:\b(?:{'|'.join(_CODES)})\b|{_SYM_RE})"
_NUM = (r"(?:\d{1,2}(?:,\d{2})+,\d{3}"  # Indian lakh grouping 25,00,000
        r"|\d{1,3}(?:[,.'’   ]\d{3})+(?:[.,]\d{1,2})?"
        r"|\d+(?:[.,]\d+)?)")
_MULT = r"(?:k|K|thousand|mn|million|lakhs?|lacs?|LPA|crores?|cr|M)\b"


def _amt(p: str) -> str:
    return (rf"(?:(?P<{p}pre>{_CUR})\s?)?(?P<{p}num>{_NUM})(?:\s?(?P<{p}mult>{_MULT}))?(?!\d)"
            rf"(?:\s?(?P<{p}post>{_CUR}))?")


_RANGE_RE = re.compile(_amt("a") + r"\s*(?:-|–|—|to|and|until|bis|~)\s*" + _amt("b"))
_SINGLE_RE = re.compile(_amt("s") + r"(?P<plus>\s?\+)?")

_PERIOD_PATTERNS = [
    ("hour", r"(?:/\s?(?:hr|hour|h)\b|per\s+hour|an\s+hour|hourly|p/?h\b|/\s?hora)"),
    ("day", r"(?:/\s?(?:day|d)\b|per\s+day|a\s+day|daily|day\s+rate|p/?d\b)"),
    ("week", r"(?:/\s?(?:wk|week)\b|per\s+week|a\s+week|weekly)"),
    ("month", r"(?:/\s?(?:mo|month|mth|m)\b|per\s+month|a\s+month|monthly|p\.?\s?m\.?\b|per\s+mensem|/mês)"),
    ("year", r"(?:/\s?(?:yr|year|y|annum|a)\b|per\s+(?:year|annum)|a\s+year|annual(?:ly)?|yearly|p\.?\s?a\.?\b|"
             r"\bLPA\b|per\s+yr)"),
]
_PERIOD_AFTER = [(p, re.compile(r"^\s*(?:\w+\s+){0,3}?" + rx, re.I)) for p, rx in _PERIOD_PATTERNS]
_PERIOD_BEFORE = [
    ("hour", re.compile(r"\b(?:hourly|per\s+hour|hour(?:ly)?\s+rate)\b", re.I)),
    ("day", re.compile(r"\b(?:daily\s+rate|day\s+rate|per\s+day)\b", re.I)),
    ("month", re.compile(r"\b(?:monthly|per\s+month|month(?:ly)?\s+(?:salary|pay|compensation|rate))\b", re.I)),
    ("year", re.compile(r"\b(?:annual|annually|yearly|per\s+(?:year|annum)|base\s+salary|ote)\b", re.I)),
]
_SALARY_KW = re.compile(r"\b(?:salary|salaries|compensation|pay|paid|base|range|ote|wage|remuneration|earn|rate|"
                        r"package|gross|net|ctc|stipend\s+of|comp)\b", re.I)
_NEGATIVE_CTX = re.compile(r"\b(?:raised|funding|funded|valuation|valued|revenue|arr|budget|allowance|bonus|stipend|"
                           r"reimburs\w*|equipment|learning|insurance|customers|grant|prize|fund|investment|"
                           r"series\s+[a-e]|seed|spend|savings|transactions?|volume|gmv|assets|insured|loan|"
                           r"donat\w*|fee|fees|deposit|cost|costs|price|worth|million|billion)\b", re.I)


@dataclass
class SalaryInfo:
    min: float | None
    max: float | None
    currency: str
    period: str
    raw: str
    usd_annual_min: float | None = None
    usd_annual_max: float | None = None
    source: str = "posting"
    score: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _currency(token: str | None, country_hint: str | None) -> str | None:
    if not token:
        return None
    t = token.strip()
    for sym, code in _SYMBOLS:
        if t == sym:
            if code == "$":
                return {"CA": "CAD", "AU": "AUD", "NZ": "NZD", "SG": "SGD", "HK": "HKD", "MX": "MXN"}.get(
                    country_hint or "", "USD")
            if code == "RS":
                return {"IN": "INR", "LK": "LKR", "NP": "NPR"}.get(country_hint or "", "PKR")
            if code == "KR":
                return {"NO": "NOK", "DK": "DKK", "IS": "ISK"}.get(country_hint or "", "SEK")
            return code
    up = t.upper()
    if up == "RMB":
        return "CNY"
    return up if up in fx.STATIC_PER_USD else None


def _number(num: str, mult: str | None) -> float | None:
    s = num.replace(" ", "").replace(" ", "").replace("’", "'").replace(" ", "").replace("'", "")
    if re.fullmatch(r"\d{1,2}(?:,\d{2})+,\d{3}", s):
        value = float(s.replace(",", ""))
    elif re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?", s):
        # thousands separators; a final group of 1-2 digits is the decimal part
        m = re.fullmatch(r"(.+?)(?:[.,](\d{1,2}))?", s)
        assert m is not None
        whole = re.sub(r"[.,]", "", m.group(1))
        value = float(whole + ("." + m.group(2) if m.group(2) else ""))
    else:
        value = float(s.replace(",", "."))
    if mult:
        ml = mult.lower()
        if ml in ("k", "thousand"):
            value *= 1_000
        elif ml in ("m", "mn", "million"):
            value *= 1_000_000
        elif ml.startswith(("lakh", "lac")) or ml == "lpa":
            value *= 100_000
        elif ml.startswith(("crore", "cr")):
            value *= 10_000_000
    return value


def _period(text: str, start: int, end: int, mults: list[str | None]) -> str | None:
    if any(m and m.upper() == "LPA" for m in mults):
        return "year"
    after = text[end : end + 40]
    for period, rx in _PERIOD_AFTER:
        if rx.match(after):
            return period
    before = text[max(clause_start(text, start, 80), start - 60) : start]
    for period, rx in _PERIOD_BEFORE:
        if rx.search(before):
            return period
    return None


def _infer_period(value_usd: float) -> str:
    if value_usd < 250:
        return "hour"
    if value_usd < 1_000:
        return "day"
    if value_usd < 20_000:
        return "month"
    return "year"


def annualize(amount: float | None, period: str) -> float | None:
    if amount is None:
        return None
    return amount * PERIOD_FACTORS.get(period, 1)


def find_salaries(text: str | None, country_hint: str | None = None,
                  rates: dict[str, Any] | None = None) -> list[SalaryInfo]:
    if not text:
        return []
    rates = rates or fx.get_rates()
    out: list[SalaryInfo] = []
    used: list[tuple[int, int]] = []
    candidates: list[tuple[re.Match[str], bool]] = [(m, True) for m in _RANGE_RE.finditer(text)]
    candidates += [(m, False) for m in _SINGLE_RE.finditer(text)]
    for m, is_range in candidates:
        s, e = m.start(), m.end()
        if any(s < ue and e > us for us, ue in used):
            continue
        g = m.groupdict()
        if is_range:
            cur_tok = g["apre"] or g["apost"] or g["bpre"] or g["bpost"]
            mults = [g["amult"], g["bmult"]]
            nums = [g["anum"], g["bnum"]]
        else:
            cur_tok = g["spre"] or g["spost"]
            mults = [g["smult"]]
            nums = [g["snum"]]
        currency = _currency(cur_tok, country_hint)
        if any(m_ and m_.upper() == "LPA" for m_ in mults):
            currency = currency or "INR"
        if currency is None:
            continue
        # "70–85k": share the multiplier
        if is_range and bool(mults[0]) != bool(mults[1]):
            shared = mults[0] or mults[1]
            mults = [shared, shared]
        try:
            values = [_number(n, mu) for n, mu in zip(nums, mults, strict=True)]
        except ValueError:
            continue
        if any(v is None or v <= 0 for v in values):
            continue
        if any(mu and mu.lower() in ("m", "mn", "million") for mu in mults) and currency not in (
                "INR", "PKR", "JPY", "KRW", "IDR", "VND", "NGN", "CLP", "COP", "HUF"):
            continue  # "$10M" is funding, not pay
        after = text[e : e + 12]
        if re.match(r"\s*(?:million|billion|bn|m\b|b\b|\+?\s*(?:users|customers|employees|downloads))", after, re.I):
            continue
        sb, se = sentence_bounds(text, s, e)
        sentence = text[sb:se]
        pre = text[max(clause_start(text, s, 80), s - 50) : s]
        if _NEGATIVE_CTX.search(pre) and not re.search(r"\b(?:salary|compensation|base|pay\s+range)\b", pre, re.I):
            continue
        has_kw = bool(_SALARY_KW.search(sentence))
        period = _period(text, s, e, mults)
        lo, hi = (values[0], values[1]) if is_range else (values[0], values[0])
        if lo > hi:
            lo, hi = hi, lo
        if re.match(r"\s*(?:\w+\s+){0,2}?(?:signing\s+|sign-on\s+)?(?:bonus|budget|stipend|allowance|grant|fund|"
                    r"reimbursement|equity|credits?|voucher)", text[e : e + 40], re.I):
            continue
        k_shorthand = bool(g.get("plus")) or bool(mults[0] and mults[0].lower() == "k")
        if not is_range and not has_kw and period is None and not k_shorthand:
            continue
        if is_range and hi > lo * 5:
            continue  # "1-50 employees" style noise
        usd_mid = fx.to_usd((lo + hi) / 2, currency, rates)
        if usd_mid is None:
            continue
        if period is None:
            period = _infer_period(usd_mid)
        annual_usd_mid = usd_mid * PERIOD_FACTORS[period]
        if not 2_000 <= annual_usd_mid <= 2_000_000:
            continue
        smin, smax = lo, hi
        if not is_range:
            if re.search(r"\b(?:up\s+to|max(?:imum)?|to|under|below)\s*$", pre, re.I):
                smin = None
            elif g.get("plus") or re.search(r"\b(?:from|starting\s+(?:at|from)|min(?:imum)?|at\s+least|over)\s*$",
                                            pre, re.I):
                smax = None
        info = SalaryInfo(
            min=smin, max=smax, currency=currency, period=period, raw=text[s:e].strip(),
            usd_annual_min=_usd_annual(smin, currency, period, rates),
            usd_annual_max=_usd_annual(smax, currency, period, rates),
            score=(3 if has_kw else 0) + (2 if is_range else 0) + (1 if _period(text, s, e, mults) else 0)
            + (1 if cur_tok and cur_tok.strip().upper() in _CODES else 0),
        )
        out.append(info)
        used.append((s, e))
    out.sort(key=lambda i: -i.score)
    return out


def _usd_annual(amount: float | None, currency: str, period: str, rates: dict[str, Any]) -> float | None:
    if amount is None:
        return None
    usd = fx.to_usd(amount, currency, rates)
    return round(usd * PERIOD_FACTORS[period], 2) if usd is not None else None


def parse_salary(text: str | None, country_hint: str | None = None,
                 rates: dict[str, Any] | None = None) -> SalaryInfo | None:
    """Best salary statement in ``text`` (or None)."""
    found = find_salaries(text, country_hint, rates)
    return found[0] if found else None


def normalize_salary(min_v: float | None, max_v: float | None, currency: str | None, period: str | None,
                     rates: dict[str, Any] | None = None) -> tuple[float | None, float | None]:
    """USD annual (min, max) for structured salary fields (e.g. ATS-provided ranges)."""
    if not currency or (min_v is None and max_v is None):
        return None, None
    rates = rates or fx.get_rates()
    per = (period or "year").lower()
    per = {"yearly": "year", "annual": "year", "annually": "year", "monthly": "month", "hourly": "hour",
           "daily": "day", "weekly": "week", "yr": "year", "hr": "hour"}.get(per, per)
    if per not in PERIOD_FACTORS:
        per = "year"
    return (_usd_annual(min_v, currency.upper(), per, rates), _usd_annual(max_v, currency.upper(), per, rates))
