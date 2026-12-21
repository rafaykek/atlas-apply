"""Activity (incl. SSE), tasks, agents, schedules, settings, integrations, notifications, misc, overview,
profile — plus the read-only role and authentication guards across every router."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from app.models import AuditLog, IntegrationCredential, Task
from tests.api import factories as f


def test_activity_feed_and_filters(client, db):
    a = f.event(db, agent="discovery", message="Searching")
    b = f.event(db, agent="matching", level="success", message="Scored", entity_type="job", entity_id=7)
    body = client.get("/api/activity").json()
    assert [e["id"] for e in body["items"]][:2] == [b.id, a.id] and body["last_id"] == b.id
    assert set(body["items"][0]) == {"id", "ts", "agent", "task_id", "level", "message", "entity_type", "entity_id",
                                     "data"}
    assert [e["id"] for e in client.get("/api/activity", params={"after_id": a.id}).json()["items"]] == [b.id]
    assert [e["id"] for e in client.get("/api/activity", params={"agent": "matching"}).json()["items"]] == [b.id]
    assert client.get("/api/activity", params={"entity_type": "job", "entity_id": 7}).json()["items"][0]["id"] == b.id
    assert client.get("/api/activity", params={"limit": 501}).status_code == 422


def test_sse_generator_streams_events_and_heartbeats(client, db):
    from app.api.activity import agent_event_stream

    first = f.event(db, message="before")
    second = f.event(db, agent="qa", message="QA passed", level="success")

    class FakeRequest:
        def __init__(self, polls: int):
            self.polls = polls

        async def is_disconnected(self) -> bool:
            self.polls -= 1
            return self.polls < 0

    async def collect() -> list[str]:
        return [chunk async for chunk in agent_event_stream(FakeRequest(2), first.id, poll_seconds=0.01,
                                                            ping_seconds=0)]

    chunks = asyncio.run(collect())
    events = [c for c in chunks if c.startswith("id: ")]
    assert len(events) == 1  # only events after the cursor, then the stream ends on disconnect
    lines = events[0].split("\n")
    assert lines[1] == "event: agent_event" and events[0].endswith("\n\n")
    payload = json.loads(lines[2].removeprefix("data: "))
    assert payload["id"] == second.id and payload["message"] == "QA passed"
    assert ": ping\n\n" in chunks


def test_tasks_retry_cancel_and_agents(client, db):
    dead = f.task(db, status="dead", attempts=3, max_attempts=3, error="boom")
    queued = f.task(db, kind="match.job", agent="matching")
    done = f.task(db, status="succeeded")
    f.task(db, kind="company.research", agent="company_intel", status="running", title="Researching Acme")
    f.llm_call(db, agent="company_intel", cost_usd=0.5)
    page = client.get("/api/tasks", params={"status": "dead,queued"}).json()
    assert {t["id"] for t in page["items"]} == {dead.id, queued.id}
    assert set(page["items"][0]) == {"id", "kind", "agent", "title", "status", "priority", "attempts", "max_attempts",
                                     "run_at", "created_at", "started_at", "finished_at", "error", "entity_type",
                                     "entity_id", "cost_usd", "result"}
    assert client.post(f"/api/tasks/{dead.id}/retry").json()["status"] == "queued"
    assert client.post(f"/api/tasks/{queued.id}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/tasks/{done.id}/cancel").status_code == 409
    assert client.post("/api/tasks/999999/retry").status_code == 404

    from app.orchestrator.kinds import AGENTS

    agents = client.get("/api/agents").json()
    assert [a["agent"] for a in agents] == list(AGENTS)
    intel = next(a for a in agents if a["agent"] == "company_intel")
    assert intel["running"] == 1 and intel["cost_today_usd"] == 0.5
    assert intel["current"][0]["title"] == "Researching Acme"
    assert set(intel) == {"agent", "label", "running", "queued", "failed_24h", "succeeded_24h", "last_activity_at",
                          "cost_today_usd", "current"}


def test_schedules(client, db):
    schedules = client.get("/api/schedules").json()
    names = {s["name"] for s in schedules}
    assert {"discovery", "inbox_sync", "strategy"} <= names
    assert set(schedules[0]) == {"name", "task_kind", "interval_seconds", "enabled", "last_run_at", "next_run_at",
                                 "description"}
    assert client.patch("/api/schedules/discovery", json={"enabled": False}).json()["enabled"] is False
    run = client.post("/api/schedules/strategy/run").json()
    db.rollback()
    assert db.get(Task, run["task_id"]).kind == "strategy.weekly"
    assert client.post("/api/schedules/nope/run").status_code == 404


def test_settings_sections(client, db):
    body = client.get("/api/settings").json()
    assert set(body) == {"search", "compensation", "scoring", "schedules", "automation", "budgets", "models",
                         "notifications", "sources"}
    r = client.put("/api/settings/budgets", json={"daily_llm_usd": 3})
    assert r.status_code == 200 and r.json()["daily_llm_usd"] == 3 and "monthly_llm_usd" in r.json()
    assert client.put("/api/settings/budgets", json={"daily_llm_usd": "lots"}).status_code == 422
    assert client.put("/api/settings/budgets", json={"daily_llm_usd_typo": 1}).status_code == 422
    assert client.put("/api/settings/nope", json={}).status_code == 404
    bad_model = {"agents": {"qa": {"model": "gpt-9", "effort": "low", "max_tokens": 1000}}}
    assert client.put("/api/settings/models", json=bad_model).status_code == 422
    db.rollback()
    details = db.scalar(select(AuditLog.details).where(AuditLog.action == "settings.updated"))
    assert details == {"section": "budgets", "changed": ["daily_llm_usd"]}
    choices = client.get("/api/settings/model-choices").json()
    assert choices[0] == {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "note": choices[0]["note"]}


def test_integrations_secrets_encrypted_and_masked(client, db, monkeypatch):
    from app.api import settings as settings_api

    secret = "super-secret-app-password-123"
    r = client.put("/api/integrations/smtp", json={"values": {"host": "smtp.example.com", "port": "587",
                                                              "username": "me@example.com", "password": secret,
                                                              "from_address": "me@example.com"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert secret not in r.text and body["configured"] is True and body["source"] == "dashboard"
    fields = {fl["key"]: fl for fl in body["fields"]}
    assert fields["password"]["secret"] is True and fields["password"]["value"] not in (None, secret)
    assert fields["host"]["value"] == "smtp.example.com"
    stored = db.execute(text("SELECT secret_encrypted, config FROM integration_credentials WHERE provider='smtp'")).one()
    assert secret not in stored[0] and secret not in str(stored[1])
    # blank secret keeps the stored one
    client.put("/api/integrations/smtp", json={"values": {"password": "", "host": "smtp2.example.com"}})
    from app.core.security import decrypt_json

    db.rollback()
    assert decrypt_json(db.get(IntegrationCredential, "smtp").secret_encrypted)["password"] == secret
    listing = client.get("/api/integrations")
    assert secret not in listing.text
    assert {i["provider"] for i in listing.json()} == {"anthropic", "smtp", "imap", "telegram", "hunter"}
    assert set(listing.json()[0]) == {"provider", "label", "description", "configured", "source", "enabled", "status",
                                      "last_checked_at", "last_error", "required_for", "fields", "docs_url"}
    assert all(secret not in str(a.details) for a in db.scalars(select(AuditLog)))

    monkeypatch.setattr(settings_api, "run_integration_test", lambda provider: (False, "auth failed"))
    assert client.post("/api/integrations/smtp/test").json() == {"ok": False, "message": "auth failed"}
    db.rollback()
    row = db.get(IntegrationCredential, "smtp")
    assert row.status == "error" and row.last_error == "auth failed" and row.last_checked_at is not None
    assert client.put("/api/integrations/smtp", json={"values": {"bogus": "x"}}).status_code == 422
    assert client.put("/api/integrations/nope", json={"values": {}}).status_code == 404
    assert client.delete("/api/integrations/smtp").json() == {"ok": True}
    assert next(i for i in client.get("/api/integrations").json() if i["provider"] == "smtp")["configured"] is False


def test_env_configured_integration_reports_env(client, monkeypatch):
    from app.config import reset_settings_cache

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:telegram-token-value")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    reset_settings_cache()
    r = client.get("/api/integrations")
    tg = next(i for i in r.json() if i["provider"] == "telegram")
    assert tg["source"] == "env" and tg["configured"] is True
    assert "telegram-token-value" not in r.text


def test_notifications(client, db):
    a = f.notification(db)
    f.notification(db, read_at=f.now())
    body = client.get("/api/notifications").json()
    assert body["unread"] == 1 and len(body["items"]) == 2
    assert set(body["items"][0]) == {"id", "ts", "kind", "severity", "title", "body", "entity_type", "entity_id",
                                     "action_url", "read_at"}
    assert len(client.get("/api/notifications", params={"unread_only": True}).json()["items"]) == 1
    assert client.post(f"/api/notifications/{a.id}/read").json() == {"ok": True}
    assert client.get("/api/notifications").json()["unread"] == 0
    f.notification(db)
    assert client.post("/api/notifications/read-all").json() == {"ok": True}
    assert client.get("/api/notifications").json()["unread"] == 0
    assert client.post("/api/notifications/999999/read").status_code == 404


def test_sources_costs_audit_strategy_conversations(client, db, monkeypatch):
    fake = types.ModuleType("app.sources.registry")
    fake.list_sources = lambda: [  # type: ignore[attr-defined]
        {"name": "greenhouse", "label": "Greenhouse boards", "kind": "ats", "description": "Public boards",
         "default_enabled": True, "requires": None, "compliance_note": "Public API"},
        {"name": "linkedin_alerts", "label": "LinkedIn alerts", "kind": "email", "description": "Your alert emails",
         "default_enabled": False, "requires": "imap", "compliance_note": "Only your own alert emails"},
    ]
    monkeypatch.setitem(sys.modules, "app.sources.registry", fake)
    f.job(db, source="greenhouse", stage="qualified")
    f.job(db, source="greenhouse", stage="filtered_out")
    run = f.source_run(db)
    sources = client.get("/api/sources").json()
    gh = sources[0]
    assert set(gh) == {"name", "label", "kind", "enabled", "description", "requires", "compliance_note", "last_run",
                       "jobs_total", "jobs_relevant"}
    assert (gh["enabled"], gh["jobs_total"], gh["jobs_relevant"], gh["last_run"]["id"]) == (True, 2, 1, run.id)
    assert sources[1]["enabled"] is False
    assert client.patch("/api/sources/linkedin_alerts", json={"enabled": True}).json()["enabled"] is True
    assert client.get("/api/settings").json()["sources"]["enabled"] == {"linkedin_alerts": True}
    tid = client.post("/api/sources/greenhouse/run").json()["task_id"]
    db.rollback()
    assert db.get(Task, tid).payload == {"source": "greenhouse"}
    assert client.post("/api/sources/unknown/run").status_code == 404
    runs = client.get("/api/source-runs", params={"source": "greenhouse"}).json()
    assert runs["total"] == 1 and set(runs["items"][0]) == {"id", "source", "target", "status", "started_at",
                                                             "finished_at", "fetched", "new", "updated", "relevant",
                                                             "errors"}

    f.llm_call(db, agent="matching", cost_usd=0.25)
    f.llm_call(db, agent="qa", model="claude-haiku-5-5", cost_usd=0.05, ts=f.now() - timedelta(days=2))
    costs = client.get("/api/costs", params={"days": 7}).json()
    assert len(costs["by_day"]) == 7 and costs["by_day"][-1]["usd"] == 0.25
    assert costs["today_usd"] == 0.25 and costs["budgets"]["daily_llm_usd"] == 10.0
    assert {a["agent"]: a["calls"] for a in costs["by_agent"]} == {"matching": 1, "qa": 1}
    assert {m["model"] for m in costs["by_model"]} == {"claude-opus-5-5", "claude-haiku-5-5"}

    audit = client.get("/api/audit", params={"action": "user.setup_owner"}).json()
    assert audit["total"] == 1 and set(audit["items"][0]) == {"id", "ts", "actor", "action", "entity_type",
                                                               "entity_id", "details", "ip"}
    f.strategy_report(db)
    reports = client.get("/api/strategy/reports").json()
    assert reports[0]["recommendations"] == [{"title": "Target NL", "detail": "More sponsorship"}]
    db.rollback()
    assert db.get(Task, client.post("/api/strategy/run").json()["task_id"]).kind == "strategy.weekly"
    app = f.application(db, f.job(db))
    f.correspondence(db, application_id=app.id)
    f.correspondence(db)
    conv = client.get("/api/conversations", params={"application_id": app.id}).json()
    assert conv["total"] == 1 and conv["items"][0]["application_id"] == app.id
    db.rollback()
    assert db.get(Task, client.post("/api/inbox/sync").json()["task_id"]).kind == "inbox.sync"


def test_overview(client, db):
    co = f.company(db)
    reloc = f.job(db, company_id=co.id, priority_score=92)
    f.job(db, category="remote_pk_eligible", priority_score=50)
    f.job(db, stage="filtered_out", priority_score=None)
    submitted = f.application(db, reloc, status="interview", submitted_at=f.now(), approved_at=f.now())
    f.correspondence(db, application_id=submitted.id, classification="interview_invite")
    f.contact(db, company_id=co.id, next_follow_up_at=f.now() + timedelta(days=1))
    f.event(db)
    f.llm_call(db, cost_usd=0.4)
    body = client.get("/api/overview").json()
    assert set(body) == {"kpis", "categories", "funnel", "discovery_timeseries", "applications_timeseries",
                         "top_opportunities", "upcoming_followups", "recent_activity", "agents", "costs", "setup"}
    k = body["kpis"]
    assert set(k) == {"jobs_total", "jobs_new_7d", "high_quality", "relocation", "international_remote",
                      "awaiting_approval", "submitted", "recruiters", "outreach_awaiting_approval", "interviews",
                      "offers", "response_rate", "conversion_rate"}
    assert (k["jobs_total"], k["high_quality"], k["relocation"], k["international_remote"]) == (3, 1, 1, 1)
    assert (k["submitted"], k["interviews"], k["response_rate"], k["conversion_rate"]) == (1, 1, 1.0, 1.0)
    assert [s["stage"] for s in body["funnel"]] == ["discovered", "qualified", "high_priority", "prepared", "approved",
                                                    "submitted", "responded", "interview", "offer"]
    assert len(body["discovery_timeseries"]) == 30 and body["discovery_timeseries"][-1]["discovered"] == 3
    assert body["applications_timeseries"][-1] == {"date": body["applications_timeseries"][-1]["date"],
                                                   "prepared": 1, "submitted": 1, "responses": 1}
    assert [j["priority_score"] for j in body["top_opportunities"]] == [50]  # reloc already has an application
    assert body["upcoming_followups"][0]["type"] == "contact"
    assert body["costs"]["today_usd"] == 0.4 and body["costs"]["daily_budget_usd"] == 10.0
    assert body["setup"]["open_confirmations"] == 5 and body["setup"]["email_configured"] is False
    assert {c["category"] for c in body["categories"]} == {"relocation_visa", "remote_pk_eligible"}


def test_profile_endpoints(client, db):
    body = client.get("/api/profile").json()
    assert set(body) == {"version", "data", "master_cv_version_id", "updated_at"}
    version = body["version"]
    data = body["data"]
    data["application_defaults"]["notice_period"] = "1 month"
    r = client.put("/api/profile", json={"data": data, "reason": "set notice"})
    assert r.status_code == 200 and r.json()["version"] == version + 1
    assert client.put("/api/profile", json={"data": {"cv": {}}, "reason": "x"}).status_code == 422
    r = client.patch("/api/profile/application-defaults", json={"willing_to_relocate": True, "pronouns": "he/him"})
    assert r.json()["data"]["application_defaults"]["pronouns"] == "he/him"
    assert client.patch("/api/profile/application-defaults", json={"nope": 1}).status_code == 422
    revisions = client.get("/api/profile/revisions").json()
    assert revisions[0]["version"] == version + 2 and set(revisions[0]) == {"id", "version", "changed_by", "reason",
                                                                            "created_at"}
    assert revisions[0]["changed_by"].startswith("user:")

    app = f.application(db, f.job(db), questions=[f.question("why", "Why relocate?", answer_key="why_relocate",
                                                             needs_user_input=True)])
    bank = client.post("/api/profile/answer-bank", json={"key": "why_relocate", "question": "Why relocate?",
                                                         "answer": "Career growth"}).json()
    assert {"key": "why_relocate", "answer": "Career growth"}.items() <= bank["data"]["answer_bank"][-1].items()
    assert client.get(f"/api/applications/{app.id}").json()["unresolved_count"] == 0
    assert client.delete("/api/profile/answer-bank/why_relocate").status_code == 200
    assert client.delete("/api/profile/answer-bank/why_relocate").status_code == 404


# --- authorisation across every router ------------------------------------------------------------------------------------


def _mutation_routes(client) -> list[tuple[str, str]]:  # noqa: ANN001
    spec = client.get("/api/openapi.json").json()
    routes = []
    for path, ops in spec["paths"].items():
        if path.startswith("/api/auth/"):
            continue
        for method in ops:
            if method in ("post", "put", "patch", "delete"):
                concrete = path
                for param in ("{job_id}", "{company_id}", "{contact_id}", "{application_id}", "{outreach_id}",
                              "{document_id}", "{request_id}", "{task_id}", "{notification_id}", "{version_id}"):
                    concrete = concrete.replace(param, "1")
                concrete = (concrete.replace("{provider}", "smtp").replace("{section}", "budgets")
                            .replace("{name}", "discovery").replace("{key}", "k"))
                routes.append((method.upper(), concrete))
    return routes


def test_viewer_cannot_mutate(viewer_client):
    assert viewer_client.get("/api/auth/me").json()["role"] == "viewer"
    routes = _mutation_routes(viewer_client)
    assert len(routes) >= 45
    for method, path in routes:
        r = viewer_client.request(method, path, json={})
        # the browser extension's routes ignore the session cookie: they need an owner's bearer token
        expected = 401 if path.startswith("/api/ext/") else 403
        assert r.status_code == expected, (method, path, r.status_code, r.text)
    for path in ("/api/jobs", "/api/overview", "/api/approvals", "/api/integrations", "/api/profile"):
        assert viewer_client.get(path).status_code == 200, path


@pytest.mark.parametrize("path", ["/api/jobs", "/api/overview", "/api/approvals", "/api/settings", "/api/activity",
                                  "/api/activity/stream", "/api/master-cv", "/api/sources", "/api/notifications"])
def test_reads_require_login(client, path):
    client.cookies.clear()
    assert client.get(path).status_code == 401
