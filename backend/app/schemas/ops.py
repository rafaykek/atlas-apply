"""Operational response models: activity, tasks, agents, schedules, settings, integrations, notifications,
sources, costs, audit, strategy, profile and the overview dashboard. Field names follow ``docs/API.md``."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, ClassVar

from pydantic import BaseModel

from app.profile.schema import ProfileData
from app.schemas.common import APIModel, JsonDict, JsonList, Sparse, lenient_items
from app.schemas.entities import JobSummary

# --- activity & orchestration ------------------------------------------------------------------------------------


class AgentEventOut(APIModel):
    id: int
    ts: datetime
    agent: str
    task_id: int | None = None
    level: str
    message: str
    entity_type: str | None = None
    entity_id: int | None = None
    data: JsonDict = {}


class ActivityOut(BaseModel):
    items: list[AgentEventOut]
    last_id: int


class TaskOut(APIModel):
    id: int
    kind: str
    agent: str
    title: str | None = None
    status: str
    priority: int
    attempts: int
    max_attempts: int
    run_at: datetime
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    entity_type: str | None = None
    entity_id: int | None = None
    cost_usd: float = 0.0
    result: JsonDict = {}


class AgentCurrentTask(BaseModel):
    task_id: int
    title: str | None = None
    kind: str


class AgentStatus(BaseModel):
    agent: str
    label: str
    running: int
    queued: int
    failed_24h: int
    succeeded_24h: int
    last_activity_at: datetime | None = None
    cost_today_usd: float
    current: list[AgentCurrentTask]


class ScheduleOut(APIModel):
    name: str
    task_kind: str
    interval_seconds: int
    enabled: bool
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    description: str | None = None


# --- notifications --------------------------------------------------------------------------------------------------


class NotificationOut(APIModel):
    id: int
    ts: datetime
    kind: str
    severity: str
    title: str
    body: str = ""
    entity_type: str | None = None
    entity_id: int | None = None
    action_url: str | None = None
    read_at: datetime | None = None


class NotificationsOut(BaseModel):
    items: list[NotificationOut]
    unread: int


# --- settings & integrations ----------------------------------------------------------------------------------------


class ModelChoice(BaseModel):
    id: str
    label: str
    note: str


class IntegrationField(Sparse):
    keep_none: ClassVar[frozenset[str]] = frozenset({"value"})

    key: str
    label: str
    secret: bool
    required: bool
    value: str | None = None  # masked for secrets
    placeholder: str | None = None


class IntegrationOut(BaseModel):
    provider: str
    label: str
    description: str
    configured: bool
    source: str | None = None  # "env" | "dashboard" | "ant_profile" | "claude_code" (Anthropic only) | null
    enabled: bool
    status: str
    last_checked_at: datetime | None = None
    last_error: str | None = None
    required_for: list[str]
    fields: list[IntegrationField]
    docs_url: str | None = None


class TestResult(BaseModel):
    ok: bool
    message: str


# --- sources, costs, audit, strategy ------------------------------------------------------------------------------------


class SourceRunOut(APIModel):
    id: int
    source: str
    target: str | None = None
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    fetched: int = 0
    new: int = 0
    updated: int = 0
    relevant: int = 0
    errors: JsonList = []


class SourceOut(BaseModel):
    name: str
    label: str
    kind: str
    enabled: bool
    description: str
    requires: str | None = None
    compliance_note: str | None = None
    last_run: SourceRunOut | None = None
    jobs_total: int
    jobs_relevant: int


class CostDay(BaseModel):
    date: str
    usd: float


class CostAgent(BaseModel):
    agent: str
    usd: float
    calls: int


class CostModel(BaseModel):
    model: str
    usd: float
    input_tokens: int
    output_tokens: int


class CostsOut(BaseModel):
    by_day: list[CostDay]
    by_agent: list[CostAgent]
    by_model: list[CostModel]
    today_usd: float
    month_usd: float
    budgets: dict[str, Any]


class AuditOut(APIModel):
    id: int
    ts: datetime
    actor: str
    action: str
    entity_type: str | None = None
    entity_id: int | None = None
    details: JsonDict = {}
    ip: str | None = None


class StrategyRecommendation(Sparse):
    title: str = ""
    detail: str = ""
    action: Any = None


class StrategyReportOut(APIModel):
    id: int
    period_start: datetime
    period_end: datetime
    metrics: JsonDict = {}
    summary: str = ""
    recommendations: Annotated[
        list[StrategyRecommendation], lenient_items(StrategyRecommendation, from_str="title")
    ] = []
    method: str
    model: str | None = None
    created_at: datetime


# --- profile ---------------------------------------------------------------------------------------------------------------


class ProfileOut(BaseModel):
    version: int
    data: ProfileData
    master_cv_version_id: int | None = None
    updated_at: datetime | None = None


class ProfileRevisionOut(APIModel):
    id: int
    version: int
    changed_by: str
    reason: str | None = None
    created_at: datetime


# --- overview ---------------------------------------------------------------------------------------------------------------


class OverviewKpis(BaseModel):
    jobs_total: int
    jobs_new_7d: int
    high_quality: int
    relocation: int
    international_remote: int
    awaiting_approval: int
    submitted: int
    recruiters: int
    outreach_awaiting_approval: int
    interviews: int
    offers: int
    response_rate: float | None = None
    conversion_rate: float | None = None


class CategoryCount(BaseModel):
    category: str
    count: int


class FunnelStage(BaseModel):
    stage: str
    label: str
    count: int


class DiscoveryPoint(BaseModel):
    date: str
    discovered: int
    relevant: int


class ApplicationsPoint(BaseModel):
    date: str
    prepared: int
    submitted: int
    responses: int


class FollowUp(BaseModel):
    type: str  # "application" | "contact"
    id: int
    title: str
    due_at: datetime


class OverviewCosts(BaseModel):
    today_usd: float
    month_usd: float
    daily_budget_usd: float
    monthly_budget_usd: float


class OverviewSetup(BaseModel):
    llm_configured: bool
    email_configured: bool
    inbox_configured: bool
    telegram_configured: bool
    open_confirmations: int


class OverviewOut(BaseModel):
    kpis: OverviewKpis
    categories: list[CategoryCount]
    funnel: list[FunnelStage]
    discovery_timeseries: list[DiscoveryPoint]
    applications_timeseries: list[ApplicationsPoint]
    top_opportunities: list[JobSummary]
    upcoming_followups: list[FollowUp]
    recent_activity: list[AgentEventOut]
    agents: list[AgentStatus]
    costs: OverviewCosts
    setup: OverviewSetup

