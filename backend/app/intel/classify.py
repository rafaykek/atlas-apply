"""Opportunity category for a qualified job (brief §1), with a specific, evidence-quoting reason.

Reads the fields set by the qualification extractors (countries, remote_type, pakistan_eligible, visa/relocation
status + evidence, employment_type) and the company's sponsor-register status / tags.
"""

from __future__ import annotations

import re
from typing import Any

from app.intel.geo import PAKISTAN, location_label
from app.intel.text import posting_text, short
from app.intel.visa import extract_future_relocation
from app.models import Company, Job
from app.models.enums import (
    Eligibility,
    EmploymentType,
    JobCategory,
    RelocationStatus,
    RemoteType,
    SponsorshipStatus,
)

_CONTRACT_RE = re.compile(r"\b(?:freelance|freelancer|independent\s+contractor|contractor\s+(?:role|position|basis|"
                          r"agreement)|contract\s+(?:role|position|basis|engagement|opportunity|to\s+hire)|"
                          r"b2b\s+contract|on\s+a\s+b2b|1099|corp[- ]to[- ]corp|c2c|hourly\s+contract|"
                          r"\d+[- ]month\s+contract|fixed[- ]term\s+contract)\b", re.I)
_INTL_COMP_RE = re.compile(r"\b(?:usd|us\s+dollars?|eur|gbp|international\s+clients?|us[- ]based\s+(?:company|clients?|"
                           r"startup)|foreign\s+(?:company|clients?)|remote\s+for\s+(?:a\s+)?(?:us|uk|european)|"
                           r"silicon\s+valley|y\s*combinator|\byc\b)", re.I)
_INTL_CURRENCIES = {"USD", "EUR", "GBP", "CAD", "AUD", "CHF", "SGD", "AED", "SEK", "NOK", "DKK"}
_RELOCATION_TAGS = {"relocation-known", "visa-sponsor", "sponsors-visas", "relocation"}


def _v(value: Any) -> str:
    return getattr(value, "value", value) or ""


def _quote(ev: list[dict[str, Any]] | None) -> str | None:
    for e in ev or []:
        q = (e or {}).get("quote")
        if q and not str((e or {}).get("source", "")).startswith("register"):
            return short(q, 90)
    return None


def _register_hit(company: Company | None, countries: list[str]) -> tuple[str, dict[str, Any]] | None:
    if company is None:
        return None
    status = company.sponsor_status or {}
    for c in countries:
        info = status.get(c) or status.get(c.lower())
        if isinstance(info, dict) and info.get("licensed"):
            return c, info
    return None


def classify_job(job: Job, company: Company | None) -> tuple[JobCategory, str]:
    countries: list[str] = list(job.countries or [])
    remote_type = _v(job.remote_type) or RemoteType.UNKNOWN.value
    eligibility = _v(job.pakistan_eligible) or Eligibility.UNCLEAR.value
    visa = _v(job.visa_sponsorship) or SponsorshipStatus.UNKNOWN.value
    reloc = _v(job.relocation) or RelocationStatus.UNKNOWN.value
    text = posting_text(job.description_text, job.description_html)
    place = location_label(job.locations or [], remote_type)
    mode = {"onsite": "onsite", "hybrid": "hybrid", "remote": "remote"}.get(remote_type, "work model not stated")
    where = f"{place}, {mode}" if place not in ("Remote", "Location unknown") or mode != "remote" else "Remote"
    if place == "Location unknown" and mode != "work model not stated":
        where = mode.capitalize()
    visa_q = _quote(job.visa_evidence)
    reloc_q = _quote(job.relocation_evidence)
    elig_q = _quote(job.eligibility_evidence)
    abroad = bool(countries) and any(c != PAKISTAN for c in countries)
    pk_only = bool(countries) and all(c == PAKISTAN for c in countries)
    is_remote = remote_type == RemoteType.REMOTE.value
    register = _register_hit(company, [c for c in countries if c != PAKISTAN])
    company_reloc_known = bool(company and (set(company.tags or []) & _RELOCATION_TAGS or company.relocation_evidence))

    # effective sponsorship (register / company knowledge can lift unknown → likely)
    eff_visa = visa
    extra: list[str] = []
    if register is not None and visa in (SponsorshipStatus.UNKNOWN.value, SponsorshipStatus.POSSIBLE.value,
                                         SponsorshipStatus.LIKELY.value):
        c, info = register
        routes = ", ".join((info.get("routes") or [])[:2])
        extra.append(f"licensed {('UK' if c == 'GB' else c)} sponsor{f' ({routes})' if routes else ''}")
        if visa != SponsorshipStatus.LIKELY.value and reloc in (RelocationStatus.CONFIRMED.value,
                                                                 RelocationStatus.POSSIBLE.value):
            eff_visa = SponsorshipStatus.LIKELY.value
    if visa == SponsorshipStatus.UNKNOWN.value and company_reloc_known and eff_visa == visa:
        extra.append("company known to relocate/sponsor")
        if reloc != RelocationStatus.NOT_OFFERED.value:
            eff_visa = SponsorshipStatus.LIKELY.value

    def says(q: str | None) -> str:
        return f"posting says '{q}'" if q else ""

    def join(*parts: str) -> str:
        return "; ".join(p for p in parts if p)

    # 1. explicit exclusion
    if eligibility == Eligibility.NO.value:
        q = elig_q or visa_q
        if is_remote:
            scope = job.remote_scope or "restricted"
            return JobCategory.NOT_ELIGIBLE, join(f"Remote limited to {scope}", says(q))
        return JobCategory.NOT_ELIGIBLE, join(where, says(q) or "requires existing local work rights")
    if abroad and not is_remote and visa == SponsorshipStatus.NOT_OFFERED.value:
        return JobCategory.NOT_ELIGIBLE, join(where, says(visa_q) or "no visa sponsorship")

    reloc_txt = ("relocation package" if reloc == RelocationStatus.CONFIRMED.value
                 else "relocation possible" if reloc == RelocationStatus.POSSIBLE.value else "")
    sponsor_ok = eff_visa in (SponsorshipStatus.CONFIRMED.value, SponsorshipStatus.LIKELY.value)
    reloc_ok = reloc == RelocationStatus.CONFIRMED.value and visa != SponsorshipStatus.NOT_OFFERED.value
    future = extract_future_relocation(text) if is_remote else []

    # 2. relocation + visa (onsite/hybrid abroad, or a remote role that offers relocation now)
    if abroad and (sponsor_ok or reloc_ok) and (not is_remote or (not future and bool(job.locations))):
        q = visa_q if visa == SponsorshipStatus.CONFIRMED.value else (reloc_q or visa_q)
        status = {"confirmed": "visa sponsorship confirmed", "likely": "visa sponsorship likely"}.get(eff_visa, "")
        return JobCategory.RELOCATION_VISA, join(where, says(q), status if not q else "",
                                                 reloc_txt if (reloc_q != q or not q) else "", *extra)

    # 3. remote now, relocation later
    if is_remote and eligibility in (Eligibility.YES.value, Eligibility.LIKELY.value) and future:
        return JobCategory.REMOTE_TO_RELOCATION, join(
            f"Remote ({job.remote_scope or 'Pakistan eligible'})", f"posting says '{short(future[0]['quote'], 90)}'")

    # 4. contractor open internationally
    contract = _v(job.employment_type) == EmploymentType.CONTRACT.value or bool(_CONTRACT_RE.search(text))
    open_intl = eligibility in (Eligibility.YES.value, Eligibility.LIKELY.value)
    if contract and open_intl and not pk_only:
        m = _CONTRACT_RE.search(text)
        basis = f"posting says '{short(m.group(0), 60)}'" if m else "contract role"
        return JobCategory.CONTRACTOR, join(f"{'Remote' if is_remote else where} contract", basis,
                                            says(elig_q) if elig_q else "")

    # 5. remote, Pakistan eligible
    if is_remote and eligibility == Eligibility.YES.value:
        return JobCategory.REMOTE_PK_ELIGIBLE, join(f"Remote ({job.remote_scope or 'open to Pakistan'})",
                                                    says(elig_q))

    # 6. remote, eligibility unclear
    if is_remote:
        detail = says(elig_q) if elig_q else "no explicit location restriction found"
        return JobCategory.REMOTE_UNCLEAR, join(
            f"Remote{f' ({job.remote_scope})' if job.remote_scope else ''}, eligibility {eligibility}", detail)

    # 7. Pakistan-based role
    if pk_only or (PAKISTAN in countries and not abroad):
        intl = []
        if job.salary_currency and job.salary_currency.upper() in _INTL_CURRENCIES:
            intl.append(f"pays in {job.salary_currency.upper()}")
        if company is not None and company.hq_country and company.hq_country.upper() not in ("PK", "PAKISTAN"):
            intl.append(f"employer HQ {company.hq_country}")
        m = _INTL_COMP_RE.search(text)
        if m:
            intl.append(f"posting mentions '{short(m.group(0), 40)}'")
        if intl:
            return JobCategory.LOCAL_INTL_COMP, join(f"{where} (Pakistan)", *intl)
        return JobCategory.UNCLASSIFIED, join(f"{where} (Pakistan)", "no international employer/compensation signal")

    # 8. abroad, onsite/hybrid, nothing explicit
    if abroad:
        if visa == SponsorshipStatus.POSSIBLE.value or reloc == RelocationStatus.POSSIBLE.value or extra:
            return JobCategory.UNCLASSIFIED, join(where, says(visa_q or reloc_q),
                                                  "sponsorship not confirmed", *extra)
        return JobCategory.UNCLASSIFIED, join(where, "visa sponsorship / relocation not mentioned")
    return JobCategory.UNCLASSIFIED, "Location and work model unknown"


_EMP_TITLE = [
    (EmploymentType.INTERNSHIP, re.compile(r"\b(?:intern|internship|praktikum|werkstudent|working\s+student)\b", re.I)),
    (EmploymentType.CONTRACT, re.compile(r"\b(?:contract(?:or)?|freelance(?:r)?|consultant\s*\(contract\)|b2b)\b", re.I)),
    (EmploymentType.PART_TIME, re.compile(r"\bpart[- ]time\b", re.I)),
    (EmploymentType.TEMPORARY, re.compile(r"\b(?:temporary|temp|fixed[- ]term|maternity\s+cover)\b", re.I)),
]
_EMP_RAW_KEYS = ("employment_type", "employmentType", "commitment", "type", "job_type", "jobType", "workType",
                 "employment", "contract_type", "contractType")
_EMP_RAW_VALUES = [
    (EmploymentType.INTERNSHIP, re.compile(r"intern", re.I)),
    (EmploymentType.CONTRACT, re.compile(r"contract|freelance|b2b|consult", re.I)),
    (EmploymentType.PART_TIME, re.compile(r"part", re.I)),
    (EmploymentType.TEMPORARY, re.compile(r"temp|fixed", re.I)),
    (EmploymentType.FULL_TIME, re.compile(r"full|perman|regular|employee|cdi\b|unbefristet", re.I)),
]
_EMP_TEXT = [
    (EmploymentType.CONTRACT, _CONTRACT_RE),
    (EmploymentType.FULL_TIME, re.compile(r"\b(?:full[- ]time|permanent\s+(?:role|position|contract)|"
                                          r"unbefristet|employment\s+type:?\s*full)\b", re.I)),
    (EmploymentType.PART_TIME, re.compile(r"\bpart[- ]time\s+(?:role|position|job|contract|basis)\b", re.I)),
]


def detect_employment_type(title: str | None, text: str | None, raw: dict[str, Any] | None = None) -> EmploymentType:
    """Employment type from structured source data, then the title, then the posting text."""
    for key in _EMP_RAW_KEYS:
        value = (raw or {}).get(key)
        if isinstance(value, dict):
            value = value.get("label") or value.get("name") or value.get("id")
        if isinstance(value, str) and value.strip():
            for emp, rx in _EMP_RAW_VALUES:
                if rx.search(value):
                    return emp
    for emp, rx in _EMP_TITLE:
        if rx.search(title or ""):
            return emp
    hits = [emp for emp, rx in _EMP_TEXT if rx.search(text or "")]
    if EmploymentType.CONTRACT in hits and EmploymentType.FULL_TIME not in hits:
        return EmploymentType.CONTRACT
    if EmploymentType.FULL_TIME in hits:
        return EmploymentType.FULL_TIME
    if hits:
        return hits[0]
    return EmploymentType.UNKNOWN
