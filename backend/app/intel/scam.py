"""Scam / risk heuristics for job postings, plus prompt-injection hits from ``app.core.untrusted``.

Returns ``(RiskLevel, flags)`` where flags are ``[{"flag", "detail", "weight", "source": "qualification"}]``.
Any weight-3 flag or a total ≥ 4 is HIGH; a total ≥ 2 is MEDIUM.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.untrusted import scan_for_injection
from app.intel.text import negated_before, short, snippet
from app.models.enums import RiskLevel

_I = re.IGNORECASE

_RULES: list[tuple[str, int, re.Pattern[str], str]] = [
    ("upfront_payment", 3, re.compile(
        r"\b(?:pay|paying|deposit|send)\s+(?:a\s+|the\s+|an?\s+)?(?:one[- ]time\s+|small\s+|refundable\s+)?"
        r"(?:registration|training|processing|application|onboarding|certification|placement|background[- ]check|"
        r"visa|security)?\s*(?:fee|deposit|payment)\b|\b(?:registration|training|processing|onboarding|placement|"
        r"starter[- ]kit)\s+fee\b|\bpay\s+for\s+(?:your\s+)?(?:own\s+)?training\b", _I),
     "asks the applicant to pay a fee or deposit"),
    ("equipment_purchase", 3, re.compile(
        r"\b(?:purchase|buy)\s+(?:your\s+own\s+|the\s+)?(?:equipment|laptop|software\s+license|starter\s+kit|"
        r"work\s+station|workstation)\b[^.\n]{0,60}\b(?:reimburs\w*|refund\w*|check|cheque|vendor)", _I),
     "asks the applicant to buy equipment to be reimbursed (classic check-fraud pattern)"),
    ("check_or_reshipping", 3, re.compile(r"\b(?:cash|deposit)\s+(?:a|the)\s+(?:check|cheque)\b|\breshipping\b|"
                                          r"\bpackage\s+forwarding\b|\bforward\s+packages\b", _I),
     "check-cashing / reshipping scheme"),
    ("sensitive_info_upfront", 3, re.compile(
        r"\b(?:send|provide|share)\s+(?:us\s+)?(?:your\s+)?(?:bank\s+(?:account\s+)?details|ssn|social\s+security\s+number|"
        r"passport\s+(?:copy|scan|number)|credit\s+card|cnic)\b[^.\n]{0,40}\b(?:to\s+apply|before|upfront|in\s+order\s+to)", _I),
     "requests sensitive personal/financial data upfront"),
    ("messaging_app_contact", 2, re.compile(
        r"\b(?:contact|message|reach|text|dm|apply|interview|send\s+(?:your\s+)?(?:cv|resume)|chat)\b[^.\n]{0,40}"
        r"\b(?:telegram|whatsapp|signal\s+app|wickr|google\s+hangouts|hangouts|skype\s+id)\b|"
        r"\b(?:telegram|whatsapp)\s*(?:[:@]|\+?\d[\d\s-]{6,})", _I),
     "recruitment via Telegram/WhatsApp/Hangouts instead of a company channel"),
    ("crypto_payout", 2, re.compile(r"\b(?:paid|payment|payout|salary|compensation)\s+(?:is\s+)?(?:made\s+)?(?:in|via|with|"
                                    r"through)\s+(?:crypto(?:currency)?|bitcoin|btc|usdt|tether|eth(?:ereum)?)\b", _I),
     "pay in cryptocurrency"),
    ("data_entry_bait", 2, re.compile(r"\b(?:data\s+entry|typing\s+jobs?|copy[- ]paste|form\s+filling|ad\s+posting|"
                                      r"captcha\s+(?:entry|solving)|online\s+surveys?\s+for\s+cash)\b", _I),
     "data-entry / typing bait"),
    ("easy_money", 2, re.compile(r"\b(?:earn|make)\s+(?:up\s+to\s+)?[$€£]\s?\d[\d,]*\s*(?:\+\s*)?(?:per|a|/)\s*(?:day|week)\b|"
                                 r"\bwork\s+from\s+home\s+and\s+earn\b|\bno\s+experience\s+(?:needed|required|necessary)\b"
                                 r"[^.\n]{0,60}\b(?:earn|\$|€|£)|\bunlimited\s+earning\s+potential\b|\bbe\s+your\s+own\s+boss\b",
                                 _I),
     "unrealistic easy-money language"),
    ("urgency_pressure", 1, re.compile(r"\b(?:urgent(?:ly)?\s+(?:hiring|required|needed)|immediate\s+(?:hiring|joining)|"
                                       r"limited\s+(?:slots|seats|positions)|act\s+(?:fast|now)|only\s+\d+\s+(?:positions|"
                                       r"slots|seats)\s+left|apply\s+within\s+24\s+hours|hiring\s+immediately)\b", _I),
     "urgency pressure"),
    ("commission_only", 1, re.compile(r"\bcommission[- ]only\b|\b100%\s+commission\b", _I), "commission-only pay"),
]
_FREE_EMAIL_RE = re.compile(
    r"\b[\w.+-]+@(?:gmail|googlemail|yahoo|hotmail|outlook|live|aol|icloud|proton(?:mail)?|mail|gmx|yandex|"
    r"rediffmail|zoho)\.(?:com|net|me|ru|co\.uk|de)\b", _I)
_ANON_COMPANY = re.compile(r"^\s*(?:confidential|stealth|hiring\s+company|our\s+client|undisclosed|private|"
                           r"anonymous|company|n/?a|unknown|-+)\s*$", _I)
_ENGINEER_TITLE = re.compile(r"\b(?:engineer|developer|scientist)\b", _I)


def assess_scam_risk(
    *,
    title: str | None,
    description: str | None,
    company_name: str | None,
    salary_usd_annual_max: float | None = None,
    seniority: str | None = None,
    injection_text: str | None = None,
) -> tuple[RiskLevel, list[dict[str, Any]]]:
    text = description or ""
    flags: list[dict[str, Any]] = []

    def add(flag: str, weight: int, detail: str) -> None:
        if not any(f["flag"] == flag for f in flags):
            flags.append({"flag": flag, "detail": detail, "weight": weight, "source": "qualification"})

    for flag, weight, rx, label in _RULES:
        m = rx.search(text) or (rx.search(title or "") if flag in ("data_entry_bait", "urgency_pressure") else None)
        if not m:
            continue
        hay = text if rx.search(text) else (title or "")
        if negated_before(hay, m.start(), 30) and flag in ("upfront_payment", "equipment_purchase"):
            continue  # "you will never be asked to pay a fee"
        if flag == "upfront_payment" and re.search(r"\b(?:never|not)\s+(?:be\s+)?(?:asked|required)\b",
                                                   hay[max(0, m.start() - 60):m.end() + 40], _I):
            continue
        add(flag, weight, f"{label}: “{short(snippet(hay, m.start(), m.end()), 120)}”")
    for m in _FREE_EMAIL_RE.finditer(text):
        add("personal_email_recruiter", 2, f"contact address on a free email provider: {m.group(0)}")
        break
    if not company_name or _ANON_COMPANY.match(company_name):
        add("no_company_identity", 1, "employer name withheld or missing")
    if salary_usd_annual_max:
        junior = (seniority or "") in ("intern", "junior")
        if (junior and salary_usd_annual_max > 250_000) or salary_usd_annual_max > 900_000 or (
            not _ENGINEER_TITLE.search(title or "") and salary_usd_annual_max > 300_000
        ):
            add("unrealistic_pay", 2, f"stated pay (~USD {salary_usd_annual_max:,.0f}/yr) is unrealistic for the role")
    for hit in scan_for_injection(injection_text if injection_text is not None else text)[:3]:
        add("prompt_injection", 2, f"text addressed to AI systems: “{short(hit, 140)}”")
    total = sum(f["weight"] for f in flags)
    if any(f["weight"] >= 3 for f in flags) or total >= 4:
        level = RiskLevel.HIGH
    elif total >= 2:
        level = RiskLevel.MEDIUM
    else:
        level = RiskLevel.LOW
    return level, flags
