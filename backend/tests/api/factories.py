"""Row factories for API tests. Every helper commits so the API (separate connection) sees the row."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.models import (
    AgentEvent,
    Application,
    Company,
    Contact,
    Correspondence,
    Document,
    HumanRequest,
    Job,
    LLMCall,
    Notification,
    OutreachMessage,
    SourceRun,
    StrategyReport,
    Task,
)

_seq = itertools.count(1)


def now() -> datetime:
    return datetime.now(UTC)


def _save(db: Session, row: Any) -> Any:
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def company(db: Session, **kw: Any) -> Company:
    n = next(_seq)
    name = kw.pop("name", f"Testco {n}")
    defaults = dict(name=name, normalized_name=name.lower(), domain=f"testco{n}.example", website=f"https://testco{n}.example",
                    hires_in_pakistan="yes", tags=["ai-native"], sponsor_status={"gb": {"licensed": True}})
    return _save(db, Company(**{**defaults, **kw}))


def job(db: Session, **kw: Any) -> Job:
    n = next(_seq)
    defaults = dict(
        company_name=kw.pop("company_name", f"Testco {n}"), source="greenhouse", source_job_id=f"job-{n}",
        source_url=f"https://boards.example/job-{n}", apply_url=f"https://boards.example/job-{n}/apply",
        title=f"AI Engineer {n}", description_text="Build LLM agents.", location_raw="Berlin, Germany",
        countries=["DE"], remote_type="hybrid", pakistan_eligible="yes", visa_sponsorship="confirmed",
        relocation="confirmed", category="relocation_visa", employment_type="full_time", seniority="mid",
        stage="qualified", priority_score=75.0, match_score=80.0, heuristic_score=70.0,
        salary_min=70000, salary_max=90000, salary_currency="EUR", salary_period="year",
        salary_usd_annual_min=76000, salary_usd_annual_max=98000, posted_at=now() - timedelta(days=2),
        eligibility_evidence=[{"quote": "We sponsor visas", "source": "posting"}],
        match_explanation={"summary": "Strong fit", "main_advantage": "LLM agents", "potential_concern": "German"},
    )
    return _save(db, Job(**{**defaults, **kw}))


def question(qid: str, label: str, **kw: Any) -> dict[str, Any]:
    return {"id": qid, "label": label, "type": "text", "required": True, "options": [], "kind": "custom",
            "answer": None, "answer_source": None, "needs_user_input": False, "sensitive": False, **kw}


def application(db: Session, job_row: Job, **kw: Any) -> Application:
    defaults = dict(job_id=job_row.id, company_id=job_row.company_id, status="needs_review", method="greenhouse",
                    apply_url=job_row.apply_url, questions=[question("q1", "Full name", answer="Zainab Hashmi",
                                                                     answer_source="profile")],
                    prepared_at=now(), readiness={"items": [{"key": "cv", "label": "CV", "ok": True}], "ready": True},
                    qa_status="passed", qa_report={"status": "passed", "issues": []})
    row = Application(**{**defaults, **kw})
    row.unresolved_count = sum(1 for q in row.questions if q.get("needs_user_input"))
    return _save(db, row)


def contact(db: Session, **kw: Any) -> Contact:
    n = next(_seq)
    defaults = dict(name=f"Person {n}", title="Engineering Manager", role_category="engineering_manager",
                    contact_status="public_profile", linkedin_url=f"https://linkedin.example/in/p{n}", confidence=0.9)
    return _save(db, Contact(**{**defaults, **kw}))


def outreach(db: Session, **kw: Any) -> OutreachMessage:
    defaults = dict(channel="email", kind="initial", subject="Hello", body="Hi there", status="needs_review",
                    personalization_evidence=[{"claim": "Raised a seed round", "source_url": "https://x.example"}])
    return _save(db, OutreachMessage(**{**defaults, **kw}))


def document(db: Session, **kw: Any) -> Document:
    defaults = dict(kind="tailored_cv", title="Tailored CV", text="# CV", content={"summary": "x"}, files={})
    return _save(db, Document(**{**defaults, **kw}))


def human_request(db: Session, **kw: Any) -> HumanRequest:
    defaults = dict(kind="question", title="What is your salary expectation?", prompt="Needed for the form")
    return _save(db, HumanRequest(**{**defaults, **kw}))


def event(db: Session, **kw: Any) -> AgentEvent:
    return _save(db, AgentEvent(**{**dict(agent="discovery", message="Found 3 jobs", level="info"), **kw}))


def task(db: Session, **kw: Any) -> Task:
    return _save(db, Task(**{**dict(kind="demo.kind", agent="discovery", status="queued"), **kw}))


def llm_call(db: Session, **kw: Any) -> LLMCall:
    defaults = dict(agent="matching", model="claude-opus-5-5", input_tokens=1000, output_tokens=200, cost_usd=0.25)
    return _save(db, LLMCall(**{**defaults, **kw}))


def notification(db: Session, **kw: Any) -> Notification:
    return _save(db, Notification(**{**dict(kind="approval_ready", title="Ready", severity="important"), **kw}))


def correspondence(db: Session, **kw: Any) -> Correspondence:
    defaults = dict(direction="inbound", channel="email", from_address="hr@testco.example", subject="Interview",
                    body_text="Let's talk", classification="interview_invite", occurred_at=now())
    return _save(db, Correspondence(**{**defaults, **kw}))


def source_run(db: Session, **kw: Any) -> SourceRun:
    return _save(db, SourceRun(**{**dict(source="greenhouse", status="ok", fetched=10, new=3), **kw}))


def strategy_report(db: Session, **kw: Any) -> StrategyReport:
    defaults = dict(period_start=now() - timedelta(days=7), period_end=now(), summary="Focus on NL",
                    recommendations=[{"title": "Target NL", "detail": "More sponsorship"}], metrics={"jobs": 4})
    return _save(db, StrategyReport(**{**defaults, **kw}))
