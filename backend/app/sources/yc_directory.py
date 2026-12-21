"""Y Combinator company directory (community-maintained public JSON at yc-oss.github.io).

This "directory" source yields *companies*, not jobs: hiring YC companies in relevant industries are probed
for a public ATS board (``app.intel.ats_detect.probe_ats``) and upserted as tracked companies (tag ``yc``).
Caps per run keep it polite: ``max_new`` companies added, ``max_probes`` companies probed; negative probes
are cached for 30 days.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.sources.base import BaseConnector, RawJob

URL = "https://yc-oss.github.io/api/companies/hiring.json"
RELEVANT = {
    "ai", "artificial intelligence", "machine learning", "generative ai", "developer tools", "infrastructure",
    "b2b", "saas", "enterprise software", "api", "open source", "ai assistant", "automation", "analytics",
    "security", "engineering, product and design", "productivity", "data engineering", "devops", "nlp",
    "deep learning", "search", "databases", "aiops", "conversational ai", "computer vision",
}
REMOTE_REGIONS = {"remote", "fully remote", "partly remote"}
INTL_REGIONS = {"europe", "united kingdom", "canada", "germany", "south asia", "southeast asia", "india",
                "middle east and north africa", "netherlands", "france", "singapore"}


@dataclass
class CompanyCandidate:
    name: str
    website: str | None
    tags: list[str] = field(default_factory=list)
    hq_country: str | None = None
    description: str | None = None
    size: str | None = None
    score: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


_COUNTRY_CODES = {
    "united states of america": "US", "usa": "US", "united kingdom": "GB", "canada": "CA", "germany": "DE",
    "france": "FR", "india": "IN", "netherlands": "NL", "singapore": "SG", "spain": "ES", "sweden": "SE",
    "switzerland": "CH", "ireland": "IE", "pakistan": "PK", "united arab emirates": "AE", "denmark": "DK",
    "finland": "FI", "israel": "IL", "brazil": "BR", "mexico": "MX", "australia": "AU", "estonia": "EE",
}


def score_company(item: dict[str, Any]) -> CompanyCandidate | None:
    if not item.get("isHiring") or item.get("status") not in ("Active", "Public"):
        return None
    labels = {str(x).lower() for x in (item.get("tags") or []) + (item.get("industries") or [])}
    if item.get("industry"):
        labels.add(str(item["industry"]).lower())
    hits = labels & RELEVANT
    if not hits:
        return None
    ai = hits & {"ai", "artificial intelligence", "machine learning", "generative ai", "deep learning", "nlp"}
    if labels & {"hardware", "hard tech", "manufacturing", "manufacturing and robotics", "industrials"} and not ai:
        return None  # hardware companies rarely hire software/AI engineers remotely
    regions = {str(r).lower() for r in item.get("regions") or []}
    team = int(item.get("team_size") or 0)
    score = 2.0 * len(hits & {"ai", "machine learning", "generative ai", "developer tools", "ai assistant"})
    score += len(hits) * 0.5
    score += 2.0 if regions & REMOTE_REGIONS else 0
    score += 1.5 if regions & INTL_REGIONS else 0
    score += 1.0 if item.get("top_company") else 0
    score += 1.0 if 15 <= team <= 2000 else (-1.0 if team < 5 else 0)
    tags = ["yc"]
    if hits & {"ai", "machine learning", "generative ai", "ai assistant", "nlp", "deep learning"}:
        tags.append("ai-native")
    if hits & {"developer tools", "infrastructure", "devops", "databases", "open source"}:
        tags.append("devtools")
    if regions & {"fully remote"}:
        tags.append("remote-first")
    if item.get("batch"):
        tags.append("yc:" + str(item["batch"]).lower().replace(" ", "-"))
    loc = str(item.get("all_locations") or "").split(";")[0]
    country = _COUNTRY_CODES.get(loc.split(",")[-1].strip().lower()) if loc else None
    return CompanyCandidate(
        name=item.get("name") or "",
        website=item.get("website"),
        tags=tags,
        hq_country=country,
        description=item.get("one_liner"),
        size=str(team) if team else None,
        score=score,
        raw={"yc_slug": item.get("slug"), "batch": item.get("batch"), "regions": item.get("regions"),
             "industries": item.get("industries"), "yc_url": item.get("url")},
    )


class YCDirectoryConnector(BaseConnector):
    name = "yc_directory"
    label = "Y Combinator companies (hiring)"
    kind = "directory"
    homepage = "https://www.ycombinator.com/companies"

    def candidates(self, options: dict[str, Any]) -> list[CompanyCandidate]:
        data = self.get_json(options.get("url") or URL)
        out = [c for c in (score_company(item) for item in data if isinstance(item, dict)) if c and c.name]
        out.sort(key=lambda c: c.score, reverse=True)
        return out

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        """Directories produce companies (see ``candidates``); jobs come from the probed ATS boards."""
        return iter(())
