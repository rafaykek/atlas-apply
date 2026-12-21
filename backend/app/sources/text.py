"""Text, HTML, date and URL helpers shared by every source connector.

Everything here is pure (no I/O) so connectors stay easy to unit-test from fixtures.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Comment

# ---------------------------------------------------------------------------
# HTML -> text / sanitising
# ---------------------------------------------------------------------------

_BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "aside", "main", "ul", "ol", "li", "table", "tr",
    "thead", "tbody", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "dl", "dt", "dd", "figure",
}
_DROP_TAGS = ["script", "style", "noscript", "template", "svg", "iframe", "object", "embed", "form", "button",
              "input", "select", "textarea", "head", "link", "meta"]
_ALLOWED_TAGS = {
    "p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "u", "h1", "h2", "h3", "h4", "h5", "h6", "a",
    "blockquote", "code", "pre", "div", "span", "table", "thead", "tbody", "tr", "td", "th", "hr", "sub", "sup",
    "dl", "dt", "dd",
}
_WS_RE = re.compile(r"[ \t\f\v  -   　]+")
_ZERO_WIDTH_RE = re.compile("[​-‏‪-‮⁠-⁤﻿]")


def _soup(markup: str) -> BeautifulSoup:
    return BeautifulSoup(markup, "lxml")


def looks_like_html(value: str) -> bool:
    return bool(re.search(r"<\s*/?\s*[a-zA-Z][^>]*>", value))


def unescape_html(value: str | None) -> str:
    """Decode entity-escaped HTML (Greenhouse ``content`` is delivered as ``&lt;p&gt;...``)."""
    if not value:
        return ""
    out = html_lib.unescape(value)
    # Some feeds double-escape; unescape once more if markup is still escaped.
    if "&lt;" in out and not looks_like_html(out):
        out = html_lib.unescape(out)
    return out


def html_to_text(markup: str | None, max_chars: int = 60000) -> str:
    """Readable plain text from HTML: block structure becomes newlines, list items become bullets."""
    if not markup:
        return ""
    if not looks_like_html(markup):
        text = html_lib.unescape(markup)
        return normalize_text(text)[:max_chars]
    soup = _soup(markup)
    for tag in soup(_DROP_TAGS):
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert_before("\n• ")
        li.insert_after("\n")
    for tag in soup.find_all(_BLOCK_TAGS - {"li"}):
        tag.insert_before("\n")
        tag.insert_after("\n")
    return normalize_text(soup.get_text())[:max_chars]


def normalize_text(text: str) -> str:
    text = _ZERO_WIDTH_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_WS_RE.sub(" ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    blank = False
    for ln in lines:
        if not ln or ln == "•":
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(ln)
        blank = False
    return "\n".join(out).strip()


def sanitize_html(markup: str | None, max_chars: int = 200000) -> str | None:
    """Whitelist-sanitise job description HTML (no scripts, styles, event handlers, images, iframes)."""
    if not markup:
        return None
    if not looks_like_html(markup):
        markup = "<p>" + html_lib.escape(html_lib.unescape(markup)).replace("\n", "<br>") + "</p>"
    soup = _soup(markup)
    for tag in soup(_DROP_TAGS + ["img", "picture", "video", "audio", "source", "canvas", "style"]):
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in soup.find_all(True):
        if tag.name not in _ALLOWED_TAGS:
            tag.unwrap()
            continue
        href = tag.get("href") if tag.name == "a" else None
        tag.attrs = {}
        if href and re.match(r"^(https?:|mailto:)", str(href).strip(), re.IGNORECASE):
            tag.attrs = {"href": str(href).strip(), "rel": "noopener noreferrer nofollow", "target": "_blank"}
    body = soup.body
    out = "".join(str(c) for c in (body.contents if body else soup.contents)).strip()
    return out[:max_chars] or None


def collapse_ws(value: str | None) -> str:
    if not value:
        return ""
    return _WS_RE.sub(" ", _ZERO_WIDTH_RE.sub("", html_lib.unescape(str(value))).replace("\n", " ")).strip()


_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,;:)])")
_SPACE_AFTER_PAREN_RE = re.compile(r"\(\s+")


def tidy_title(value: str | None) -> str:
    """'AI Product Engineer , Acumen Academy ( 12 month )' -> 'AI Product Engineer, Acumen Academy (12 month)'."""
    text = collapse_ws(value)
    return _SPACE_AFTER_PAREN_RE.sub("(", _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text))


def truncate(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = str(value)
    return value if len(value) <= limit else value[: max(0, limit - 1)].rstrip() + "…"


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------


def ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_datetime(value: Any) -> datetime | None:
    """Parse ISO-8601 strings, RFC-2822 strings, epoch seconds/milliseconds and dates into aware UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,13}(\.\d+)?", value)):
        num = float(value)
        if num > 1e11:  # milliseconds
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    # "2026-11-25 13:20:12 UTC" (Recruitee)
    text = re.sub(r"\s+UTC$", "+00:00", text)
    try:
        return ensure_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        pass
    try:
        return ensure_utc(parsedate_to_datetime(text))
    except (TypeError, ValueError, IndexError):
        pass
    try:
        from dateutil import parser as dateutil_parser

        return ensure_utc(dateutil_parser.parse(text))
    except (ValueError, OverflowError, TypeError):
        return None


_RELATIVE_RE = re.compile(
    r"(?P<num>\d+)\+?\s*(?P<unit>minute|min|hour|hr|day|week|month|year)s?\s+ago", re.IGNORECASE
)


def parse_relative_posted(text: str | None, now: datetime | None = None) -> datetime | None:
    """'Posted 2 Days Ago' / 'Posted Today' / 'Posted 30+ Days Ago' -> approximate datetime."""
    if not text:
        return None
    now = now or datetime.now(UTC)
    low = text.lower()
    if "today" in low or "just posted" in low or "just now" in low:
        return now
    if "yesterday" in low:
        return now - timedelta(days=1)
    m = _RELATIVE_RE.search(low)
    if not m:
        return None
    num = int(m.group("num"))
    unit = m.group("unit")
    delta = {
        "minute": timedelta(minutes=num), "min": timedelta(minutes=num), "hour": timedelta(hours=num),
        "hr": timedelta(hours=num), "day": timedelta(days=num), "week": timedelta(weeks=num),
        "month": timedelta(days=30 * num), "year": timedelta(days=365 * num),
    }[unit]
    return now - delta


# ---------------------------------------------------------------------------
# Emails & URLs
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24})(?![\w-])")
_OBFUSCATED_AT = re.compile(r"\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|<\s*at\s*>|\s+at\s+)\s*", re.IGNORECASE)
_OBFUSCATED_DOT = re.compile(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|<\s*dot\s*>|\s+dot\s+)\s*",
                             re.IGNORECASE)
_OBFUSCATED_EMAIL_RE = re.compile(
    # bracketed "at" with literal or obfuscated dots: "jobs [at] acme.ai", "jobs (at) acme [dot] ai"
    r"([A-Za-z0-9._%+-]+)\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|<\s*at\s*>)\s*"
    r"([A-Za-z0-9-]+(?:\s*(?:\.|\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)\s*[A-Za-z0-9-]+)+)"
    # bare words need an obfuscated dot too ("ceo at startup dot dev"), else prose like "me at leo.green" matches
    r"|([A-Za-z0-9._%+-]+)\s+at\s+([A-Za-z0-9-]+(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\s+dot\s+)\s*"
    r"[A-Za-z0-9-]+)+)",
    re.IGNORECASE,
)
_IGNORED_EMAIL_DOMAINS = {"example.com", "example.org", "domain.com", "email.com", "sentry.io", "wixpress.com"}


def extract_emails(text: str | None) -> list[str]:
    """Emails written plainly or obfuscated ('jobs [at] acme [dot] com', 'name at acme dot io')."""
    if not text:
        return []
    found: list[str] = []
    plain = html_lib.unescape(text)
    for m in _EMAIL_RE.finditer(plain):
        found.append(m.group(1))
    for m in _OBFUSCATED_EMAIL_RE.finditer(plain):
        local, domain = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        domain = _OBFUSCATED_DOT.sub(".", domain)
        domain = re.sub(r"\s+", "", domain)
        if "." in domain and re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,24}", domain):
            found.append(f"{local}@{domain}")
    out: list[str] = []
    seen: set[str] = set()
    for email in found:
        email = email.strip(".").lower()
        dom = email.split("@", 1)[1]
        if dom in _IGNORED_EMAIL_DOMAINS or re.search(r"\.(png|jpe?g|gif|svg|webp)$", email):
            continue
        if email not in seen:
            seen.add(email)
            out.append(email)
    return out


_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}|\\^`]+", re.IGNORECASE)


def extract_urls(markup_or_text: str | None) -> list[str]:
    """All http(s) URLs: anchor hrefs first (they're the most reliable), then bare URLs in the text."""
    if not markup_or_text:
        return []
    urls: list[str] = []
    if looks_like_html(markup_or_text):
        soup = _soup(markup_or_text)
        for a in soup.find_all("a", href=True):
            href = html_lib.unescape(str(a["href"])).strip()
            if href.lower().startswith(("http://", "https://")):
                urls.append(href)
        text = soup.get_text(" ")
    else:
        text = markup_or_text
    for m in _URL_RE.finditer(html_lib.unescape(text)):
        urls.append(m.group(0).rstrip(".,;:!?)'\""))
    out: list[str] = []
    seen: set[str] = set()
    for u in urls:
        key = u.rstrip("/")
        if key not in seen:
            seen.add(key)
            out.append(u)
    return out


# Query parameters that only track the click and never identify the posting.
TRACKING_PARAMS = {
    "gh_src", "gh_jid_src", "lever-source", "lever-origin", "source", "src", "ref", "referrer", "refid", "trk",
    "trkinfo", "trackingid", "lipi", "midtoken", "midsig", "eid", "otptoken", "fbclid", "gclid", "dclid", "msclkid",
    "mc_cid", "mc_eid", "_hsenc", "_hsmi", "hsctatracking", "igshid", "s_kwcid", "yclid", "zanpid", "campaign",
    "medium", "from", "tk", "alid", "rgtk", "jrtk", "cmp", "ccuid", "jobpipeline", "promoted", "utm",
}
TRACKING_PREFIXES = ("utm_", "mc_", "pk_", "hs_", "_hs", "vero_", "ga_", "li_", "fb_", "rx_", "trk_", "ref_")


def strip_tracking(url: str | None) -> str | None:
    """Remove tracking query parameters and fragments; keep parameters that identify the job
    (e.g. ``gh_jid``, ``jk``, ``jl``, ``id``)."""
    if not url:
        return None
    url = html_lib.unescape(url.strip())
    if not re.match(r"^https?://", url, re.IGNORECASE):
        return url or None
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    keep = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith(TRACKING_PREFIXES)
    ]
    query = urlencode(keep, doseq=True)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


def domain_of(url_or_domain: str | None) -> str | None:
    """Bare host without ``www.`` (``https://www.Acme.ai/careers`` -> ``acme.ai``)."""
    if not url_or_domain:
        return None
    value = url_or_domain.strip().lower()
    if not value:
        return None
    if "://" not in value:
        value = "http://" + value
    try:
        host = urlsplit(value).hostname or ""
    except ValueError:
        return None
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


# ---------------------------------------------------------------------------
# Normalisers for hints
# ---------------------------------------------------------------------------


def normalize_employment_type(value: Any) -> str | None:
    """Map source vocabularies onto app.models.EmploymentType values."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        for v in value:
            mapped = normalize_employment_type(v)
            if mapped:
                return mapped
        return None
    low = re.sub(r"[^a-z]", "", str(value).lower())
    if not low:
        return None
    if "intern" in low or "trainee" in low or "workingstudent" in low or "werkstudent" in low or "student" in low:
        return "internship"
    if "parttime" in low or low == "part":
        return "part_time"
    if any(k in low for k in ("contract", "freelance", "contractor", "consult")):
        return "contract"
    if any(k in low for k in ("temporary", "temp", "seasonal", "fixedterm")):
        return "temporary"
    if any(k in low for k in ("fulltime", "permanent", "full", "regular", "employee")):
        return "full_time"
    return None


def normalize_workplace(value: Any) -> str | None:
    """Map 'Remote'/'OnSite'/'on_site'/'TELECOMMUTE'/'Hybrid' onto RemoteType values."""
    if value is None:
        return None
    low = re.sub(r"[^a-z]", "", str(value).lower())
    if not low:
        return None
    if "hybrid" in low:
        return "hybrid"
    if "remote" in low or "telecommute" in low or "wfh" in low or "anywhere" in low:
        return "remote"
    if low in ("onsite", "office", "inoffice", "inperson") or "onsite" in low:
        return "onsite"
    return None


def normalize_salary_period(value: Any) -> str | None:
    if value is None:
        return None
    low = str(value).lower()
    if any(k in low for k in ("year", "annual", "annum", "yr", "yearly")):
        return "year"
    if "month" in low or low in ("mo", "monthly"):
        return "month"
    if "week" in low:
        return "week"
    if "day" in low or "daily" in low:
        return "day"
    if "hour" in low or low in ("hr", "hourly"):
        return "hour"
    return None


def as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return num if num > 0 else None


# ---------------------------------------------------------------------------
# Raw payload trimming
# ---------------------------------------------------------------------------

_BULKY_KEYS = {
    "content", "description", "descriptionhtml", "descriptionplain", "descriptionbody", "descriptionbodyplain",
    "jobdescription", "jobdescriptioncombined", "jobdescriptions", "additional", "additionalplain", "lists", "text",
    "requirements", "benefits", "translations", "open_questions", "summary", "summary_detail", "body",
    "long_description", "similarjobs", "jobad", "excerpt", "jobexcerpt", "opening", "openingplain",
    "sharing_description", "data_compliance", "children", "_highlightresult",
}


def _trim(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower() in _BULKY_KEYS:
                continue
            trimmed = _trim(v, depth + 1)
            if trimmed is not None and trimmed != "" and trimmed != [] and trimmed != {}:
                out[str(k)] = trimmed
        return out
    if isinstance(value, (list, tuple)):
        return [_trim(v, depth + 1) for v in list(value)[:25]]
    if isinstance(value, str):
        return value if len(value) <= 1500 else value[:1500] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:500]


def json_size(value: Any) -> int:
    return len(json.dumps(value, default=str, ensure_ascii=False))


def trim_raw(raw: dict[str, Any] | None, max_bytes: int = 20000) -> dict[str, Any]:
    """Keep a compact, JSON-serialisable copy of the source payload (≤ ``max_bytes``)."""
    if not raw:
        return {}
    out = _trim(raw)
    if not isinstance(out, dict):
        return {}
    if json_size(out) <= max_bytes:
        return out
    # Drop the largest keys until it fits.
    sizes = sorted(((json_size(v), k) for k, v in out.items()), reverse=True)
    for _, key in sizes:
        out.pop(key, None)
        if json_size(out) <= max_bytes:
            break
    return out
