"""Small text utilities shared by the deterministic job-intelligence extractors.

Every extractor returns *evidence* as ``{"quote": str, "source": str, "url": str | None}``. Quotes are
always produced by slicing the text that was analysed (never rebuilt), so they are verbatim substrings
of the posting and can be highlighted in the UI or checked by tests.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

# Sentence / clause boundaries used to keep quotes and negation windows local.
_SENTENCE_BREAK_RE = re.compile(r"(?:[.!?](?=\s|$)|[\n\r;•●▪◦·|]|\s[-–—]\s)")
_CLAUSE_BREAK_RE = re.compile(
    r"(?:[.!?](?=\s|$)|[\n\r;•●▪◦·|]|,\s*(?:but|however|although|though|whereas|while|yet)\b|"
    r"\s(?:but|however|although|though|whereas|yet)\b|\s[-–—]\s|\(|\))",
    re.IGNORECASE,
)
NEGATION_RE = re.compile(
    r"\b(?:no|not|never|none|unable|cannot|can\s*not|can['’]t|don['’]t|do\s+not|does\s+not|doesn['’]t|"
    r"won['’]t|will\s+not|without|neither|nor|isn['’]t|aren['’]t|is\s+not|are\s+not|n['’]t)\b",
    re.IGNORECASE,
)
_ZERO_WIDTH_RE = re.compile("[​-‏‪-‮⁠-⁤﻿]")


def fold(text: str | None) -> str:
    """Accent-insensitive, case-insensitive key (``"Zürich" -> "zurich"``)."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def html_to_text(html: str | None) -> str:
    if not html:
        return ""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n")
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def posting_text(description_text: str | None, description_html: str | None = None) -> str:
    """The text the extractors analyse (evidence quotes are substrings of exactly this string)."""
    text = description_text or ""
    if not text.strip() and description_html:
        text = html_to_text(description_html)
    return _ZERO_WIDTH_RE.sub("", text)


def field(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a mapping or an object (ORM row, dataclass)."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the sentence (or bullet/line) containing ``text[start:end]``."""
    left = 0
    for m in _SENTENCE_BREAK_RE.finditer(text, 0, start):
        left = m.end()
    m = _SENTENCE_BREAK_RE.search(text, end)
    right = m.start() + (1 if m and text[m.start()] in ".!?" else 0) if m else len(text)
    return left, max(right, end)


def clause_start(text: str, pos: int, max_back: int = 160) -> int:
    """Start of the clause containing ``pos`` (stops at sentence breaks and contrastive conjunctions)."""
    lo = max(0, pos - max_back)
    start = lo
    for m in _CLAUSE_BREAK_RE.finditer(text, lo, pos):
        start = m.end()
    return start


def clause_end(text: str, pos: int, max_forward: int = 200) -> int:
    hi = min(len(text), pos + max_forward)
    m = _CLAUSE_BREAK_RE.search(text, pos, hi)
    return m.start() if m else hi


def negated_before(text: str, start: int, window: int = 45) -> bool:
    """True when a negation cue precedes ``start`` within the same clause."""
    cs = clause_start(text, start)
    lo = max(cs, start - window)
    return bool(NEGATION_RE.search(text[lo:start]))


def snippet(text: str, start: int, end: int, max_len: int = 220) -> str:
    """Verbatim quote around ``text[start:end]``: the enclosing sentence, trimmed to ``max_len``."""
    s, e = sentence_bounds(text, start, end)
    if e - s > max_len:
        room = max(0, max_len - (end - start))
        s = max(s, start - room // 2)
        e = min(e, max(end, s + max_len))
        # do not cut words in half
        while s > 0 and s < start and text[s - 1].isalnum() and text[s].isalnum():
            s += 1
        while e < len(text) and e > end and text[e - 1].isalnum() and text[e].isalnum():
            e -= 1
    quote = text[s:e]
    # strip bullets / whitespace / stray punctuation at the edges while staying a substring
    stripped = quote.strip(" \t\r\n-–—•*·:;,")
    return stripped or text[start:end]


def evidence(quote: str, source: str, url: str | None = None) -> dict[str, Any]:
    return {"quote": quote.strip(), "source": source, "url": url}


def dedupe_evidence(items: Iterable[dict[str, Any]], limit: int = 6) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        if not item or not item.get("quote"):
            continue
        key = (fold(item["quote"]), item.get("source") or "")
        if key in seen:
            continue
        # skip quotes fully contained in an already-kept quote from the same source
        if any(fold(item["quote"]) in fold(o["quote"]) and o.get("source") == item.get("source") for o in out):
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def short(quote: str, max_len: int = 90) -> str:
    """Shorten a quote for human-readable reasons (display only; evidence keeps the full quote)."""
    q = " ".join(quote.split())
    if len(q) <= max_len:
        return q
    cut = q[: max_len - 1].rsplit(" ", 1)[0]
    return cut + "…"


def find_verbatim(haystack: str, quote: str) -> str | None:
    """Return the exact substring of ``haystack`` matching ``quote`` (whitespace-insensitive), or None.

    Used to validate model-provided quotes: anything not literally present in the posting is discarded.
    """
    q = (quote or "").strip().strip("\"'“”‘’")
    if len(q) < 4 or not haystack:
        return None
    if q in haystack:
        return q
    words = q.split()
    if not words:
        return None
    pattern = r"\s+".join(re.escape(w) for w in words)
    m = re.search(pattern, haystack)
    return haystack[m.start() : m.end()] if m else None
