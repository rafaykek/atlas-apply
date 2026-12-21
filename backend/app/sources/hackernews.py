"""Hacker News "Ask HN: Who is hiring?" via the public Algolia HN API.

Each top-level comment of the latest monthly thread (and the previous one while the new thread is young)
becomes at most one ``RawJob`` when it looks like an engineering role. The conventional first line
``Company | Role | Location | REMOTE/ONSITE | VISA | ...`` is parsed heuristically; emails (incl.
``name [at] acme [dot] com``) go to ``contact_emails`` and URLs to ``raw.urls``.
"""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from app.intel.ats_detect import detect_ats, parse_ats_job_url
from app.sources.base import BaseConnector, RawJob, SourceError
from app.sources.text import (
    collapse_ws,
    domain_of,
    extract_emails,
    extract_urls,
    html_to_text,
    parse_datetime,
)

ALGOLIA = "https://hn.algolia.com/api/v1"
_THREAD_TITLE = re.compile(r"^ask hn: who is hiring\?", re.IGNORECASE)

_ROLE_WORDS = re.compile(
    r"\b(engineers?|developers?|programmers?|swe|sde|sre|devops|scientists?|architects?|cto|tech lead|"
    r"founding engineer|ml|ai|llm|machine learning|data engineer|backend|back-end|full[- ]?stack|frontend|"
    r"front-end|researchers?|platform|infrastructure|mlops|software)\b",
    re.IGNORECASE,
)
_ROLE_PHRASE = re.compile(
    r"((?:(?:senior|sr\.?|staff|principal|lead|founding|junior|mid[- ]level|head of)\s+)?"
    r"(?:[A-Za-z0-9+#./-]+\s+){0,3}?"
    r"(?:engineer|developer|programmer|scientist|architect|sre)s?)\b",
    re.IGNORECASE,
)
_LOCATION_FLAGS = re.compile(r"\b(remote|onsite|on-site|hybrid|in[- ]office|anywhere|worldwide|relocation)\b", re.I)
_VISA = re.compile(r"\bvisa\b|\bsponsor(ship)?\b|\brelocation\b", re.IGNORECASE)
_NO_VISA = re.compile(r"\bno\s+visa|\bvisa\s*(sponsorship)?\s*(is\s+)?not\b|\bcannot sponsor|\bno sponsorship",
                      re.IGNORECASE)
_SALARY = re.compile(r"[$€£]\s?\d|\d+\s?k\b|\bequity\b|\b(usd|eur|gbp)\b", re.IGNORECASE)
_EMPLOYMENT = re.compile(r"\b(full[- ]?time|part[- ]?time|contract(or)?|freelance|intern(ship)?s?)\b", re.IGNORECASE)
_GENERIC_ROLE = re.compile(r"^(multiple|various|several|many|all)\b|\broles\b|\bpositions\b|\bhiring\b", re.IGNORECASE)
_PLACE = re.compile(
    r"\b(sf|nyc|london|berlin|amsterdam|toronto|paris|usa?|uk|eu|europe|emea|canada|germany|new york|"
    r"san francisco|bay area|seattle|austin|boston|remote|[A-Z][a-z]+,\s?[A-Z]{2})\b"
)


_ROLE_MODIFIERS = {
    "senior", "sr", "sr.", "staff", "principal", "lead", "founding", "junior", "mid-level", "software", "backend",
    "back-end", "frontend", "front-end", "full-stack", "fullstack", "full", "stack", "ai", "ml", "machine",
    "learning", "data", "platform", "infrastructure", "applied", "product", "devops", "cloud", "python", "research",
    "security", "mobile", "web", "systems", "site", "reliability", "forward", "deployed", "solutions", "llm",
    "agentic", "qa", "test", "automation", "distributed", "early", "ios", "android", "rust", "go", "golang",
    "typescript", "react", "node", "node.js", "java", "c++", "infra", "mlops", "inference", "compiler", "gpu",
}


_STOP_WORDS = {"the", "a", "an", "our", "we", "full-time", "part-time", "fulltime", "best", "great", "new", "more",
               "multiple", "several", "talented", "hiring", "are", "is"}


def _clean_phrase(phrase: str) -> str | None:
    """Trim leading prose from a body-extracted role phrase ('are hiring full-stack engineers' -> 'full-stack
    engineers'); reject bare plurals with no qualifier ('talented engineers')."""
    phrase = re.split(r"[.!?:;]\s+", phrase)[-1]
    phrase = re.split(r"\s+(?:for|of|in|at|with|to|or|and|&)\s+", phrase, flags=re.IGNORECASE)[-1]
    words = phrase.split()
    while len(words) > 1 and (words[0].lower() in _STOP_WORDS or words[0].lower() not in _ROLE_MODIFIERS and not words[0][:1].isupper()
                              or "." in words[0].rstrip(".") or words[0].endswith(".")):
        words = words[1:]
    if len(words) == 1 and words[0].lower().endswith("s"):
        return None
    if words and words[0][:1].isupper() is False and words[0].lower() not in _ROLE_MODIFIERS:
        return None
    return " ".join(words) or None


def _segments(first_line: str) -> list[str]:
    parts = [collapse_ws(p) for p in re.split(r"\s+\|\s+|\s*\|\s*", first_line)]
    return [p for p in parts if p]


def parse_comment(comment: dict[str, Any], thread_id: int | str | None = None) -> RawJob | None:
    """Turn one top-level "Who is hiring" comment into a RawJob (None if it isn't an engineering role)."""
    text_html = comment.get("text") or ""
    if not text_html or comment.get("deleted") or comment.get("dead"):
        return None
    first_html = re.split(r"<p>", text_html, maxsplit=1)[0]
    first_line = collapse_ws(html_to_text(first_html)).split("\n")[0]
    segments = _segments(first_line)
    if len(segments) < 2:
        return None
    body_text = html_to_text(text_html)
    company_raw = segments[0]
    company = collapse_ws(re.sub(r"\((?:yc|series|seed|w\d|s\d|f\d)[^)]*\)", "", company_raw, flags=re.I)) or company_raw
    company = re.sub(r"\s*\(https?://[^)]+\)", "", company).strip(" -–")
    if len(company) > 80 or not company:
        return None

    roles, locations, flags, salary, employment, urls_in_line = [], [], [], [], [], []
    for seg in segments[1:]:
        low = seg.lower()
        if re.match(r"^https?://|^www\.", low) or re.fullmatch(r"[\w.-]+\.(com|io|ai|co|dev|app|org|net)(/\S*)?", low):
            urls_in_line.append(seg)
        elif _SALARY.search(seg) and not _ROLE_WORDS.search(seg):
            salary.append(seg)
        elif _EMPLOYMENT.fullmatch(seg.strip()) or (_EMPLOYMENT.search(seg) and len(seg) < 25):
            employment.append(seg)
        elif _VISA.search(seg) and len(seg) < 40:
            flags.append(seg)
        elif _ROLE_WORDS.search(seg) and not (_LOCATION_FLAGS.search(seg) and len(seg) < 25):
            roles.append(seg)
        elif _LOCATION_FLAGS.search(seg) or _PLACE.search(seg):
            locations.append(seg)
        elif not roles and len(seg) < 60:
            roles.append(seg)

    role_title = roles[0] if roles else ""
    phrases = [p for p in (_clean_phrase(collapse_ws(m.group(1))) for m in _ROLE_PHRASE.finditer(body_text[:4000]))
               if p]
    if not role_title or _GENERIC_ROLE.search(role_title) or not _ROLE_WORDS.search(role_title):
        engineering = [p for p in phrases if _ROLE_WORDS.search(p)]
        if not engineering:
            return None
        role_title = engineering[0]
    role_title = re.split(r"\s*(?:,|;| and | & )\s*(?=[A-Z])", role_title)[0] if len(role_title) > 90 else role_title

    line_low = first_line.lower()
    remote: bool | None = None
    workplace = None
    if re.search(r"\bhybrid\b", line_low):
        workplace = "hybrid"
    if re.search(r"\bremote\b", line_low):
        remote = True
        workplace = workplace or "remote"
    elif re.search(r"\b(onsite|on-site|in[- ]office)\b", line_low):
        remote = False
        workplace = workplace or "onsite"
    tags: list[str] = []
    if _NO_VISA.search(first_line) or _NO_VISA.search(body_text[:3000]):
        tags.append("no-visa")
    elif _VISA.search(first_line) or re.search(r"visa sponsorship|sponsor (a |your )?visa", body_text, re.I):
        tags.append("visa-mentioned")
    if re.search(r"\brelocation\b", first_line + " " + body_text[:3000], re.I) and "no-visa" not in tags:
        tags.append("relocation-mentioned")
    if re.search(r"\binterns?(hips?)?\b", line_low):
        tags.append("interns")

    urls = extract_urls(text_html) + [u if u.startswith("http") else "https://" + u for u in urls_in_line]
    urls = [html_lib.unescape(u) for u in urls if "news.ycombinator.com" not in u]
    apply_url = None
    ats_type = ats_slug = None
    for u in urls:
        ref = parse_ats_job_url(u)
        if ref:
            apply_url, ats_type, ats_slug = u, ref.ats_type, ref.slug
            break
    if apply_url is None:
        for u in urls:
            det = detect_ats(u)
            if det:
                apply_url, (ats_type, ats_slug) = u, det
                break
    if apply_url is None:
        apply_url = next((u for u in urls if re.search(r"/(careers?|jobs?|join|hiring|positions?)\b", u, re.I)),
                         urls[0] if urls else None)
    website = next((u for u in urls if not detect_ats(u) and not re.search(
        r"(greenhouse|lever\.co|ashbyhq|workable|smartrecruiters|recruitee|personio|myworkdayjobs|"
        r"github\.com|linkedin\.com|forms\.gle|docs\.google|calendly|notion\.site|ycombinator)", u, re.I)), None)
    comment_id = str(comment.get("id") or comment.get("objectID"))
    location_raw = "; ".join(locations) or ("Remote" if remote else None)
    return RawJob(
        source="hackernews",
        source_job_id=comment_id,
        company_name=company,
        company_website=website,
        company_domain=domain_of(website) if website else None,
        title=role_title,
        description_html=text_html,
        location_raw=location_raw,
        locations=locations,
        remote=remote,
        workplace_type=workplace,
        employment_type=employment[0] if employment else None,
        apply_url=apply_url or f"https://news.ycombinator.com/item?id={comment_id}",
        source_url=f"https://news.ycombinator.com/item?id={comment_id}",
        posted_at=parse_datetime(comment.get("created_at") or comment.get("created_at_i")),
        salary_text="; ".join(salary) or None,
        tags=tags,
        contact_emails=extract_emails(body_text),
        ats_type=ats_type,
        ats_slug=ats_slug,
        raw={"author": comment.get("author"), "thread_id": thread_id, "first_line": first_line[:500],
             "roles": roles[:8] or phrases[:8], "flags": flags, "urls": urls[:15], "segments": segments[:12]},
    )


class HackerNewsConnector(BaseConnector):
    name = "hackernews"
    label = 'Hacker News "Who is hiring?"'
    kind = "feed"
    homepage = "https://news.ycombinator.com"

    def threads(self, options: dict[str, Any]) -> list[dict[str, Any]]:
        if options.get("thread_id"):
            return [{"objectID": str(options["thread_id"]), "created_at": None}]
        data = self.get_json(f"{ALGOLIA}/search_by_date?tags=story,author_whoishiring&hitsPerPage=20")
        hits = [h for h in data.get("hits") or [] if _THREAD_TITLE.match(h.get("title") or "")]
        if not hits:
            raise SourceError("hackernews: no 'Who is hiring?' thread found")
        out = [hits[0]]
        created = parse_datetime(hits[0].get("created_at"))
        young = created is None or created > datetime.now(UTC) - timedelta(days=int(options.get("overlap_days", 10)))
        if young and len(hits) > 1 and options.get("include_previous", True):
            out.append(hits[1])
        return out

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        cutoff = None
        if options.get("max_age_days"):
            cutoff = datetime.now(UTC) - timedelta(days=int(options["max_age_days"]))
        for thread in self.threads(options):
            item = self.get_json(f"{ALGOLIA}/items/{thread['objectID']}")
            for comment in item.get("children") or []:
                raw = parse_comment(comment, thread_id=thread["objectID"])
                if raw is None or (cutoff and raw.posted_at and raw.posted_at < cutoff):
                    continue
                yield raw
