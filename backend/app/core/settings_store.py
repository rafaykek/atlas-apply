"""Typed, DB-backed user preferences (editable from Settings without restart).

Each section is a Pydantic model with safe defaults. ``get_section(db, "budgets")``
returns a validated model; ``update_section`` validates and persists.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Setting

DEFAULT_MODEL = "claude-opus-5-5"


class SearchPrefs(BaseModel):
    target_titles: list[str] = Field(
        default_factory=lambda: [
            "AI Engineer",
            "Software Engineer, AI",
            "Applied AI Engineer",
            "LLM Engineer",
            "AI Systems Engineer",
            "Agentic AI Engineer",
            "Full-Stack AI Engineer",
            "Backend Engineer",
            "Python Engineer",
            "Machine Learning Engineer",
            "AI Automation Engineer",
            "Software Engineer",
            "Product Engineer",
            "AI Platform Engineer",
            "Forward Deployed Engineer",
            "Solutions Engineer, AI",
        ]
    )
    # Keywords used by aggregator searches (remote boards accept free-text tags)
    search_keywords: list[str] = Field(
        default_factory=lambda: [
            "ai engineer",
            "llm",
            "machine learning",
            "python",
            "backend",
            "agents",
            "generative ai",
            "full stack",
        ]
    )
    exclude_title_keywords: list[str] = Field(
        default_factory=lambda: [
            "principal",
            "director",
            "vp ",
            "vice president",
            "head of",
            "intern",
            "sales",
            "account executive",
            "marketing",
            "recruiter",
            "designer",
            "legal",
            "counsel",
            "finance",
            "accountant",
            "hr ",
            "people partner",
            "customer success",
            "support specialist",
            "ios",
            "android",
            "embedded",
            "firmware",
            "hardware",
            "mechanical",
            "electrical",
        ]
    )
    priority_countries: list[str] = Field(
        default_factory=lambda: ["DE", "NL", "GB", "CA", "US", "SE", "DK", "FI", "CH", "IE", "FR", "AU", "SG", "AE"]
    )
    excluded_countries: list[str] = Field(default_factory=list)
    acceptable_seniority: list[str] = Field(default_factory=lambda: ["junior", "mid", "senior", "unknown"])
    max_years_required: float = 6.0
    languages: list[str] = Field(default_factory=lambda: ["English"])
    max_job_age_days: int = 45


class CompensationPrefs(BaseModel):
    min_relocation_salary_usd: float = 45000
    target_relocation_salary_usd: float = 80000
    min_remote_salary_usd: float = 24000
    target_remote_salary_usd: float = 60000
    preferred_currencies: list[str] = Field(default_factory=lambda: ["USD", "EUR", "GBP", "CAD"])


def _competition_defaults(tier: str) -> list[str]:
    from app.intel.competition import DEFAULT_FAMOUS_COMPANIES, DEFAULT_WELL_KNOWN_COMPANIES

    return list(DEFAULT_FAMOUS_COMPANIES if tier == "famous" else DEFAULT_WELL_KNOWN_COMPANIES)


class ScoringPrefs(BaseModel):
    # Candidate↔job fit dimensions (sum to 1)
    match_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "role_fit": 0.20,
            "technical": 0.26,
            "experience": 0.17,
            "seniority": 0.09,
            "projects": 0.10,
            "industry": 0.06,
            "education": 0.03,
            "language_location": 0.09,
        }
    )
    # Objective-aware priority (brief §4 "intelligent ranking"; sum to 1). "competition" favours employers
    # with fewer applicants per opening (see app/intel/competition.py) — big names stay, ranked lower.
    priority_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "match": 0.35,
            "category": 0.26,
            "competition": 0.18,
            "compensation": 0.12,
            "company": 0.04,
            "freshness": 0.05,
        }
    )
    # Employers whose openings draw the largest applicant pools (editable; see app/intel/competition.py)
    competition_famous_companies: list[str] = Field(default_factory=lambda: _competition_defaults("famous"))
    competition_well_known_companies: list[str] = Field(default_factory=lambda: _competition_defaults("well_known"))
    # Value of each opportunity category to the user's goals (0-100)
    category_values: dict[str, float] = Field(
        default_factory=lambda: {
            "relocation_visa": 100,
            "remote_to_relocation": 88,
            "remote_pk_eligible": 78,
            "contractor": 66,
            "local_intl_comp": 55,
            "remote_unclear": 40,
            "unclassified": 25,
            "not_eligible": 0,
        }
    )
    llm_eval_min_heuristic: float = 45  # only jobs above this pre-score are sent to Claude
    high_priority_min: float = 70  # priority score to mark a job high priority
    auto_prepare_min: float = 72  # priority score to auto-prepare a full application
    # Match score also required to auto-prepare: priority includes relocation/sponsor/salary value, so a
    # well-placed but poorly matched job (e.g. off-track role at a sponsor) shouldn't use the daily budget.
    auto_prepare_min_match: float = 75
    research_min: float = 65  # priority score to trigger company + recruiter research


class SchedulePrefs(BaseModel):
    discovery_hours: float = 6
    verify_hours: float = 12
    followup_check_hours: float = 24
    status_update_hours: float = 24
    inbox_sync_minutes: float = 30
    strategy_days: float = 7
    sponsor_register_days: float = 7
    pipeline_sweep_minutes: float = 15


class AutomationPrefs(BaseModel):
    auto_qualify: bool = True
    auto_research: bool = True
    auto_prepare_applications: bool = True
    auto_draft_outreach: bool = True
    max_applications_prepared_per_day: int = 15
    # Open applications per company that auto-prepare may create (spreads effort across employers; the user
    # can still prepare more by hand)
    max_auto_prepare_per_company: int = 2
    # Of the applications prepared automatically each day, at most this many for high / very-high competition
    # jobs (household names, worldwide remote): the rest of the daily cap goes to employers with fewer applicants
    max_high_competition_per_day: int = 5
    max_submissions_per_day: int = 25
    max_outreach_drafts_per_day: int = 12
    max_outreach_sends_per_day: int = 10
    max_contacts_per_company: int = 3
    max_outreach_per_company_per_30d: int = 2
    follow_up_business_days: list[int] = Field(default_factory=lambda: [5, 10])
    max_follow_ups: int = 2
    # auto: fill + submit when no human verification is needed; assisted: fill, then the user clicks submit
    submission_mode: Literal["auto", "assisted"] = "auto"
    # When a portal puts a human check in front of the application (CAPTCHA, emailed code), Atlas Apply keeps the page open
    # and hands it to you: in a browser window on this machine (parked out of the way until needed) and in the live
    # view on the application page. It waits this long before giving the page up.
    handoff_window: bool = True
    handoff_wait_minutes: int = Field(default=15, ge=1, le=20)
    cover_letter_policy: Literal["when_required", "when_allowed", "never"] = "when_allowed"
    send_outreach_window_local: tuple[int, int] = (9, 17)  # recipient-local business hours (approx.)


class BudgetPrefs(BaseModel):
    """Daily/monthly caps on Claude usage, in US dollars (API prices; with Claude Code these are API-equivalent
    estimates and your plan's usage limit applies on top). The "application" cap is reserved: other agents stop
    before they would eat into it."""

    daily_llm_usd: float = 10.0
    monthly_llm_usd: float = 250.0
    per_agent_daily_usd: dict[str, float] = Field(
        default_factory=lambda: {
            "qualification": 1.5,
            "matching": 1.5,
            "company_intel": 1.5,
            "recruiter_discovery": 1.0,
            "cv_optimizer": 1.2,
            "outreach": 0.8,
            "application": 5.0,  # reserved — about 10 applications prepared with Claude
            "followup": 0.4,
            "qa": 0.6,
            "strategy": 0.3,
        }
    )
    daily_web_searches: int = 80
    max_llm_jobs_per_day: int = 80


class AgentModel(BaseModel):
    model: str = DEFAULT_MODEL
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = 16000


class ModelPrefs(BaseModel):
    agents: dict[str, AgentModel] = Field(
        default_factory=lambda: {
            "qualification": AgentModel(effort="low", max_tokens=8000),
            "matching": AgentModel(effort="medium", max_tokens=12000),
            "company_intel": AgentModel(effort="medium", max_tokens=32000),
            "recruiter_discovery": AgentModel(effort="medium", max_tokens=24000),
            "cv_optimizer": AgentModel(effort="high", max_tokens=32000),
            "outreach": AgentModel(effort="high", max_tokens=16000),
            "application": AgentModel(effort="medium", max_tokens=16000),
            "followup": AgentModel(effort="medium", max_tokens=8000),
            "qa": AgentModel(effort="medium", max_tokens=12000),
            "strategy": AgentModel(effort="high", max_tokens=24000),
            "profile": AgentModel(effort="medium", max_tokens=24000),
        }
    )
    use_server_fallbacks: bool = True

    def for_agent(self, agent: str) -> AgentModel:
        return self.agents.get(agent) or AgentModel()


class NotificationPrefs(BaseModel):
    in_app: bool = True
    telegram: bool = False
    email: bool = False
    push_min_severity: Literal["info", "important", "urgent"] = "important"
    notify_high_priority_jobs: bool = True
    high_priority_job_min_priority: float = 80
    # Push (Telegram/email) at most this many job alerts per day; the rest stay in-app and in the daily digest.
    max_job_alerts_per_day: int = 8
    daily_digest: bool = True
    quiet_hours_pkt: tuple[int, int] | None = (0, 8)


class SourcePrefs(BaseModel):
    enabled: dict[str, bool] = Field(default_factory=dict)  # missing key -> source default
    options: dict[str, dict[str, Any]] = Field(default_factory=dict)


SECTIONS: dict[str, type[BaseModel]] = {
    "search": SearchPrefs,
    "compensation": CompensationPrefs,
    "scoring": ScoringPrefs,
    "schedules": SchedulePrefs,
    "automation": AutomationPrefs,
    "budgets": BudgetPrefs,
    "models": ModelPrefs,
    "notifications": NotificationPrefs,
    "sources": SourcePrefs,
}


def get_section[T: BaseModel](db: Session, name: str, model: type[T] | None = None) -> T:
    cls = model or SECTIONS[name]
    row = db.get(Setting, name)
    data = row.value if row else {}
    try:
        return cls.model_validate(data)  # type: ignore[return-value]
    except Exception:
        return cls()  # type: ignore[return-value]


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``patch`` into ``base`` (dicts merge; lists and scalars replace)."""
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def update_section(db: Session, name: str, patch: dict[str, Any]) -> BaseModel:
    cls = SECTIONS[name]
    current = get_section(db, name).model_dump(mode="json")
    merged = _deep_merge(current, patch)
    validated = cls.model_validate(merged)
    row = db.get(Setting, name)
    if row is None:
        row = Setting(key=name, value=validated.model_dump(mode="json"))
        db.add(row)
    else:
        row.value = validated.model_dump(mode="json")
    db.flush()
    return validated


def all_sections(db: Session) -> dict[str, Any]:
    return {name: get_section(db, name).model_dump(mode="json") for name in SECTIONS}
