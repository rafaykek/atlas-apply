"""Remote-job aggregators and feeds with public APIs: Remote OK, We Work Remotely (RSS), Himalayas, Remotive,
Arbeitnow, Jobicy and Working Nomads.

Attribution: every posting keeps ``source_url`` pointing at the aggregator's own listing page, as Remote OK,
Remotive, Jobicy and Arbeitnow ask API users to link back to them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import quote_plus, urlsplit

import feedparser

from app.sources.base import BaseConnector, RawJob, SourceError
from app.sources.text import as_float, collapse_ws, parse_datetime, strip_tracking


def _cutoff(options: dict[str, Any]) -> datetime | None:
    days = options.get("max_age_days")
    return datetime.now(UTC) - timedelta(days=int(days)) if days else None


def _too_old(posted: datetime | None, cutoff: datetime | None) -> bool:
    return bool(posted and cutoff and posted < cutoff)


class RemoteOKConnector(BaseConnector):
    name = "remoteok"
    label = "Remote OK"
    kind = "aggregator"
    homepage = "https://remoteok.com"
    URL = "https://remoteok.com/api"

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        data = self.get_json(self.URL)
        if not isinstance(data, list):
            raise SourceError("remoteok: unexpected payload")
        cutoff = _cutoff(options)
        for item in data:
            if not isinstance(item, dict) or "legal" in item or not item.get("id"):
                continue  # first element is Remote OK's legal notice
            raw = self.parse(item)
            if not _too_old(raw.posted_at, cutoff):
                yield raw

    @staticmethod
    def parse(item: dict[str, Any]) -> RawJob:
        listing = item.get("url") or f"https://remoteok.com/remote-jobs/{item.get('slug') or item['id']}"
        location = collapse_ws(item.get("location")) or "Remote"
        return RawJob(
            source="remoteok",
            source_job_id=str(item["id"]),
            company_name=item.get("company") or "Unknown company",
            title=item.get("position") or "",
            description_html=item.get("description"),
            location_raw=location,
            locations=[location],
            remote=True,
            workplace_type="remote",
            apply_url=item.get("apply_url") or listing,
            source_url=listing,  # attribution: link back to the Remote OK listing
            posted_at=parse_datetime(item.get("date") or item.get("epoch")),
            salary_min=as_float(item.get("salary_min")),
            salary_max=as_float(item.get("salary_max")),
            salary_currency="USD" if as_float(item.get("salary_min")) or as_float(item.get("salary_max")) else None,
            salary_period="year" if as_float(item.get("salary_min")) or as_float(item.get("salary_max")) else None,
            tags=item.get("tags") or [],
            raw={**item, "attribution": "Remote OK"},
        )


class WeWorkRemotelyConnector(BaseConnector):
    name = "weworkremotely"
    label = "We Work Remotely"
    kind = "feed"
    homepage = "https://weworkremotely.com"
    CATEGORIES: ClassVar[list[str]] = [
        "remote-programming-jobs", "remote-back-end-programming-jobs", "remote-full-stack-programming-jobs",
        "remote-devops-sysadmin-jobs",
    ]

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        cutoff = _cutoff(options)
        seen: set[str] = set()
        for category in options.get("categories") or self.CATEGORIES:
            body = self.get_bytes(f"https://weworkremotely.com/categories/{category}.rss")
            for raw in self.parse_feed(body):
                if raw.source_job_id in seen or _too_old(raw.posted_at, cutoff):
                    continue
                seen.add(raw.source_job_id)
                yield raw

    @staticmethod
    def parse_feed(body: bytes) -> list[RawJob]:
        feed = feedparser.parse(body)
        out: list[RawJob] = []
        for e in feed.entries:
            title = collapse_ws(e.get("title"))
            company, _, role = title.partition(": ")
            if not role:
                company, role = "Unknown company", title
            link = strip_tracking(e.get("link") or e.get("id"))
            if not link:
                continue
            slug = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1]
            published = e.get("published_parsed")
            region = collapse_ws(e.get("region")) or "Remote"
            hq = re.sub(r"^[^\w]+", "", collapse_ws(e.get("country")))  # strip the flag emoji
            out.append(RawJob(
                source="weworkremotely",
                source_job_id=slug,
                company_name=company,
                title=role,
                description_html=e.get("summary") or e.get("description"),
                location_raw=region,
                locations=[region],
                remote=True,
                workplace_type="remote",
                employment_type=e.get("type"),
                apply_url=link,
                source_url=link,
                posted_at=datetime(*published[:6], tzinfo=UTC) if published else parse_datetime(e.get("published")),
                tags=[t.get("term") for t in e.get("tags") or [] if t.get("term")]
                + [s for s in (e.get("skills") or "").split(",") if s.strip()],
                raw={"guid": e.get("id"), "region": region, "company_hq": hq, "category": e.get("category"),
                     "expires_at": e.get("expires_at"), "type": e.get("type")},
            ))
        return out


class HimalayasConnector(BaseConnector):
    name = "himalayas"
    label = "Himalayas"
    kind = "aggregator"
    homepage = "https://himalayas.app"

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        keywords = options.get("queries") or options.get("keywords") or ["ai engineer", "python", "backend"]
        country = options.get("country", "Pakistan")  # jobs open to candidates in Pakistan (incl. worldwide)
        pages = int(options.get("pages", 2))
        cutoff = _cutoff(options)
        seen: set[str] = set()
        for kw in keywords:
            for page in range(1, pages + 1):
                url = f"https://himalayas.app/jobs/api/search?q={quote_plus(kw)}&sort=recent&page={page}"
                if country:
                    url += f"&country={quote_plus(country)}"
                data = self.get_json(url)
                jobs = data.get("jobs") or []
                stop = False
                for item in jobs:
                    raw = self.parse(item)
                    if _too_old(raw.posted_at, cutoff):
                        stop = True  # sorted by recency
                        continue
                    if raw.source_job_id not in seen:
                        seen.add(raw.source_job_id)
                        yield raw
                if stop or len(jobs) < 20:
                    break

    @staticmethod
    def parse(item: dict[str, Any]) -> RawJob:
        guid = item.get("guid") or item.get("applicationLink") or ""
        job_id = urlsplit(guid).path.strip("/") or f"{item.get('companySlug')}/{item.get('title')}"
        restrictions = [r for r in item.get("locationRestrictions") or [] if r]
        location = ", ".join(restrictions[:12]) if restrictions else "Worldwide"
        return RawJob(
            source="himalayas",
            source_job_id=job_id,
            company_name=item.get("companyName") or "Unknown company",
            title=item.get("title") or "",
            description_html=item.get("description") or item.get("excerpt"),
            location_raw=location,
            locations=restrictions or ["Worldwide"],
            remote=True,
            workplace_type="remote",
            employment_type=item.get("employmentType"),
            apply_url=item.get("applicationLink") or guid,
            source_url=guid or item.get("applicationLink"),
            posted_at=parse_datetime(item.get("pubDate")),
            salary_min=as_float(item.get("minSalary")),
            salary_max=as_float(item.get("maxSalary")),
            salary_currency=item.get("currency"),
            salary_period=item.get("salaryPeriod") if (item.get("minSalary") or item.get("maxSalary")) else None,
            tags=list(item.get("categories") or [])[:15] + list(item.get("seniority") or []),
            raw={**item, "locationRestrictions": restrictions, "timezoneRestrictions": item.get("timezoneRestrictions")},
        )


class RemotiveConnector(BaseConnector):
    name = "remotive"
    label = "Remotive"
    kind = "aggregator"
    homepage = "https://remotive.com"
    RELEVANT_CATEGORIES: ClassVar[set[str]] = {"software development", "data", "data and analytics", "devops",
                                               "devops / sysadmin", "ai / ml", "machine learning", "all others"}

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        category = options.get("category", "software-dev")
        data = self.get_json(f"https://remotive.com/api/remote-jobs?category={quote_plus(category)}")
        cutoff = _cutoff(options)
        for item in data.get("jobs") or []:
            if str(item.get("category", "")).lower() not in self.RELEVANT_CATEGORIES:
                continue  # the public API ignores the category filter at times
            raw = self.parse(item)
            if not _too_old(raw.posted_at, cutoff):
                yield raw

    @staticmethod
    def parse(item: dict[str, Any]) -> RawJob:
        location = collapse_ws(item.get("candidate_required_location")) or "Worldwide"
        return RawJob(
            source="remotive",
            source_job_id=str(item["id"]),
            company_name=collapse_ws(item.get("company_name")) or "Unknown company",
            title=item.get("title") or "",
            description_html=item.get("description"),
            location_raw=location,
            locations=[x.strip() for x in location.split(",") if x.strip()],
            remote=True,
            workplace_type="remote",
            employment_type=item.get("job_type"),
            apply_url=item.get("url"),
            source_url=item.get("url"),  # attribution: Remotive asks for a link back to its listing
            posted_at=parse_datetime(item.get("publication_date")),
            salary_text=collapse_ws(item.get("salary")) or None,
            tags=item.get("tags") or [],
            raw={**item, "attribution": "Remotive"},
        )


class ArbeitnowConnector(BaseConnector):
    name = "arbeitnow"
    label = "Arbeitnow"
    kind = "aggregator"
    homepage = "https://www.arbeitnow.com"
    URL = "https://www.arbeitnow.com/api/job-board-api"

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        # Pass 1: jobs flagged by Arbeitnow as offering visa sponsorship (core to relocation); pass 2: remote.
        passes = options.get("passes") or [{"visa_sponsorship": "true", "pages": 2}, {"remote": "true", "pages": 1}]
        cutoff = _cutoff(options)
        seen: set[str] = set()
        for spec in passes:
            params = {k: v for k, v in spec.items() if k != "pages"}
            visa = params.get("visa_sponsorship") == "true"
            for page in range(1, int(spec.get("pages", 1)) + 1):
                query = "&".join(f"{k}={quote_plus(str(v))}" for k, v in {**params, "page": page}.items())
                data = self.get_json(f"{self.URL}?{query}")
                rows = data.get("data") or []
                oldest = None
                for item in rows:
                    raw = self.parse(item, visa_flag=visa)
                    oldest = raw.posted_at
                    if raw.source_job_id in seen or _too_old(raw.posted_at, cutoff):
                        continue
                    seen.add(raw.source_job_id)
                    yield raw
                if not rows or not (data.get("links") or {}).get("next") or _too_old(oldest, cutoff):
                    break

    @staticmethod
    def parse(item: dict[str, Any], visa_flag: bool = False) -> RawJob:
        types = item.get("job_types") or []
        tags = list(item.get("tags") or []) + list(types)
        if visa_flag:
            tags.append("visa-sponsorship")
        return RawJob(
            source="arbeitnow",
            source_job_id=item["slug"],
            company_name=item.get("company_name") or "Unknown company",
            title=item.get("title") or "",
            description_html=item.get("description"),
            location_raw=item.get("location"),
            locations=[item["location"]] if item.get("location") else [],
            remote=True if item.get("remote") else None,
            workplace_type="remote" if item.get("remote") else None,
            employment_type=types,
            apply_url=item.get("url"),
            source_url=item.get("url"),
            posted_at=parse_datetime(item.get("created_at")),
            tags=tags,
            raw={**item, "visa_sponsorship_flag": visa_flag},
        )


class JobicyConnector(BaseConnector):
    name = "jobicy"
    label = "Jobicy"
    kind = "aggregator"
    homepage = "https://jobicy.com"
    URL = "https://jobicy.com/api/jobs"

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        tags = options.get("tags") or ["python", "machine-learning", "ai", "backend"]
        count = int(options.get("count", 50))
        cutoff = _cutoff(options)
        seen: set[str] = set()
        for tag in tags:
            url = f"{self.URL}?count={count}&tag={quote_plus(tag)}"
            if options.get("geo"):
                url += f"&geo={quote_plus(options['geo'])}"
            data = self.get_json(url)
            for item in data.get("jobs") or []:
                raw = self.parse(item)
                if raw.source_job_id not in seen and not _too_old(raw.posted_at, cutoff):
                    seen.add(raw.source_job_id)
                    yield raw

    @staticmethod
    def parse(item: dict[str, Any]) -> RawJob:
        geo = collapse_ws(item.get("jobGeo")) or "Remote"
        smin = item.get("salaryMin", item.get("annualSalaryMin"))
        smax = item.get("salaryMax", item.get("annualSalaryMax"))
        period = item.get("salaryPeriod") or ("yearly" if item.get("annualSalaryMin") else None)
        return RawJob(
            source="jobicy",
            source_job_id=str(item["id"]),
            company_name=item.get("companyName") or "Unknown company",
            title=item.get("jobTitle") or "",
            description_html=item.get("jobDescription") or item.get("jobExcerpt"),
            location_raw=geo,
            locations=[g.strip() for g in geo.split(",") if g.strip()],
            remote=True,
            workplace_type="remote",
            employment_type=item.get("jobType"),
            department=", ".join(item.get("jobIndustry") or []) or None,
            apply_url=item.get("url"),  # Jobicy asks that apply buttons go to the URL in the feed
            source_url=item.get("url"),
            posted_at=parse_datetime(item.get("pubDate")),
            salary_min=as_float(smin),
            salary_max=as_float(smax),
            salary_currency=item.get("salaryCurrency") if (smin or smax) else None,
            salary_period=period if (smin or smax) else None,
            tags=list(item.get("jobIndustry") or []) + [x for x in [item.get("jobLevel")] if x],
            raw={**item, "attribution": "Jobicy"},
        )


class WorkingNomadsConnector(BaseConnector):
    name = "workingnomads"
    label = "Working Nomads"
    kind = "aggregator"
    homepage = "https://www.workingnomads.com"
    URL = "https://www.workingnomads.com/api/exposed_jobs/"
    CATEGORIES: ClassVar[set[str]] = {"development", "data science", "devops", "system administration"}

    def fetch(self, options: dict[str, Any]) -> Iterator[RawJob]:
        data = self.get_json(self.URL)
        cutoff = _cutoff(options)
        for item in data if isinstance(data, list) else []:
            if str(item.get("category_name", "")).lower() not in self.CATEGORIES:
                continue
            raw = self.parse(item)
            if not _too_old(raw.posted_at, cutoff):
                yield raw

    @staticmethod
    def parse(item: dict[str, Any]) -> RawJob:
        url = item.get("url") or ""
        m = re.search(r"/(\d+)/?$", url)
        location = collapse_ws(item.get("location")) or "Remote"
        return RawJob(
            source="workingnomads",
            source_job_id=m.group(1) if m else url,
            company_name=item.get("company_name") or "Unknown company",
            title=item.get("title") or "",
            description_html=item.get("description"),
            location_raw=location,
            locations=[location],
            remote=True,
            workplace_type="remote",
            apply_url=url,
            source_url=url,
            posted_at=parse_datetime(item.get("pub_date")),
            tags=[t for t in str(item.get("tags") or "").split(",") if t.strip()],
            raw=item,
        )
