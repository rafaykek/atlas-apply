"""Follow-up timing (business days), inbox sync linking, correspondence classification."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select

from app.agents.followup import (
    add_business_days,
    business_days_between,
    classify_correspondence,
    classify_rules,
    inbox_sync,
    run_followup_check,
)
from app.core.settings_store import AutomationPrefs
from app.integrations.types import InboundEmail
from app.models.tables import (
    AgentEvent,
    Application,
    Company,
    Contact,
    Correspondence,
    Job,
    Notification,
    OutreachMessage,
    Setting,
    Task,
)
from tests.conftest import FakeLLM, make_ctx

MON = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)  # Monday


def _app(db, *, submitted=MON, active=True) -> Application:
    company = Company(name="Acme AI", normalized_name="acme ai", domain="acme.ai")
    db.add(company)
    db.flush()
    job = Job(company_id=company.id, company_name="Acme AI", source="greenhouse", source_job_id="1",
              title="AI Engineer", is_active=active)
    db.add(job)
    db.flush()
    app = Application(job_id=job.id, company_id=company.id, status="submitted", submitted_at=submitted)
    db.add(app)
    db.commit()
    return app


def _notes(db, kind: str) -> list[Notification]:
    return list(db.scalars(select(Notification).where(Notification.kind == kind)).all())


def test_business_day_helpers():
    fri = datetime(2026, 11, 6, 10, 0, tzinfo=UTC)
    assert add_business_days(fri, 1) == datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    assert add_business_days(MON, 5) == datetime(2026, 11, 9, 9, 0, tzinfo=UTC)
    assert business_days_between(MON, datetime(2026, 11, 9, 8, 0, tzinfo=UTC)) == 5
    assert business_days_between(fri, datetime(2026, 11, 9, tzinfo=UTC)) == 1
    assert business_days_between(fri, fri) == 0


def test_application_follow_up_timing_without_contact(db):
    app = _app(db)
    prefs = AutomationPrefs()  # follow-ups at 5 and 10 business days, max 2

    summary, _ = run_followup_check(db, datetime(2026, 11, 6, 17, 0, tzinfo=UTC), prefs)  # Friday: 4 days
    db.commit()
    assert summary["applications_due"] == 0 and app.status == "submitted"
    assert app.next_follow_up_at == datetime(2026, 11, 9, 9, 0, tzinfo=UTC)

    now = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)
    summary, _ = run_followup_check(db, now, prefs)
    db.commit()
    assert summary == {**summary, "applications_due": 1, "reminders": 1, "drafts_enqueued": 0}
    assert app.status == "follow_up_due" and app.follow_up_count == 1
    assert app.next_follow_up_at.date() == datetime(2026, 11, 16).date()
    notes = _notes(db, "application_follow_up")
    assert len(notes) == 1 and "5 business days" in notes[0].body

    run_followup_check(db, now, prefs)  # same clock again: nothing new
    db.commit()
    assert len(_notes(db, "application_follow_up")) == 1

    run_followup_check(db, datetime(2026, 11, 16, 13, 0, tzinfo=UTC), prefs)
    run_followup_check(db, datetime(2026, 12, 7, 13, 0, tzinfo=UTC), prefs)  # max_follow_ups reached
    db.commit()
    assert app.follow_up_count == 2 and app.next_follow_up_at is None
    assert len(_notes(db, "application_follow_up")) == 2


def test_application_follow_up_drafts_to_recruiter(db):
    app = _app(db)
    db.add_all([
        Contact(company_id=app.company_id, name="Eng Lead", role_category="engineering_manager",
                linkedin_url="https://www.linkedin.com/in/lead"),
        Contact(company_id=app.company_id, name="Rita Recruiter", role_category="technical_recruiter",
                email="rita@acme.ai", contact_status="verified_email"),
    ])
    db.commit()
    summary, _ = run_followup_check(db, datetime(2026, 11, 10, tzinfo=UTC), AutomationPrefs())
    db.commit()
    assert summary["drafts_enqueued"] == 1 and not _notes(db, "application_follow_up")
    task = db.scalar(select(Task).where(Task.kind == "outreach.draft"))
    rita = db.scalar(select(Contact).where(Contact.name == "Rita Recruiter"))
    assert task.payload == {"contact_id": rita.id, "job_id": app.job_id, "application_id": app.id,
                            "kind": "application_follow_up"}


def test_response_or_closed_posting_stops_follow_up(db):
    app = _app(db, active=False)
    db.add(Correspondence(direction="inbound", application_id=app.id, company_id=app.company_id,
                          classification="recruiter_reply", occurred_at=datetime(2026, 11, 4, tzinfo=UTC)))
    db.commit()
    for _ in range(2):
        summary, _ = run_followup_check(db, datetime(2026, 11, 20, tzinfo=UTC), AutomationPrefs())
        db.commit()
        assert summary["applications_due"] == 0
    assert app.status == "submitted" and app.notes.count("[posting closed]") == 1


def test_contact_without_reply_gets_follow_up_draft(db):
    company = Company(name="Beta", normalized_name="beta")
    db.add(company)
    db.flush()
    c = Contact(company_id=company.id, name="Sam Founder", role_category="founder", crm_stage="outreach_sent",
                email="sam@beta.io", contact_status="verified_email")
    db.add(c)
    db.flush()
    db.add(OutreachMessage(contact_id=c.id, company_id=company.id, kind="initial", status="sent", body="x",
                           sent_at=MON))
    db.commit()
    summary, _ = run_followup_check(db, datetime(2026, 11, 6, tzinfo=UTC), AutomationPrefs())
    assert summary["contacts_due"] == 0
    summary, _ = run_followup_check(db, datetime(2026, 11, 9, 10, 0, tzinfo=UTC), AutomationPrefs())
    db.commit()
    assert summary["contacts_due"] == 1 and c.crm_stage == "follow_up_due"
    task = db.scalar(select(Task).where(Task.kind == "outreach.draft"))
    assert task.payload == {"contact_id": c.id, "kind": "follow_up"}


# ----------------------------------------------------------------------------------------- inbox sync


def _seed_inbox(db):
    company = Company(name="Acme AI", normalized_name="acme ai", domain="acme.ai")
    db.add(company)
    db.flush()
    job = Job(company_id=company.id, company_name="Acme AI", source="greenhouse", source_job_id="1",
              title="AI Engineer")
    db.add(job)
    db.flush()
    app = Application(job_id=job.id, company_id=company.id, status="submitted", submitted_at=MON)
    contact = Contact(company_id=company.id, name="Sara Khan", title="Head of Engineering",
                      role_category="engineering_manager", email="sara@acme.ai", contact_status="verified_email",
                      crm_stage="outreach_sent")
    db.add_all([app, contact])
    db.flush()
    out = OutreachMessage(contact_id=contact.id, company_id=company.id, application_id=app.id, kind="initial",
                          status="sent", body="x", sent_at=MON, provider_message_id="<out-1@atlas.local>")
    db.add(out)
    db.commit()
    return company, app, contact, out


def _email(mid: str, sender: str, subject: str, text: str, **kw) -> InboundEmail:
    return InboundEmail(message_id=mid, from_address=sender, to_address="zainab@example.com",
                        subject=subject, date=datetime(2026, 11, 5, 10, 0, tzinfo=UTC), text=text, **kw)


REPLY = _email("<r1@acme.ai>", "Sara Khan <sara@acme.ai>", "Re: Planner agents",
               "Thanks Zainab, happy to chat. Are you around on Thursday?", in_reply_to="<out-1@atlas.local>")
REJECTION = _email("<g1@greenhouse.io>", "no-reply@us.greenhouse-mail.io", "Your application to Acme AI",
                   "Thank you for applying to the AI Engineer role at Acme AI. Unfortunately, we have decided to "
                   "move forward with other candidates. We were looking for more experience with Kubernetes.")


def _sync(monkeypatch, messages):
    seen = {}

    def fake_fetch(folder="INBOX", since=None, limit=200):
        seen["since"] = since
        return list(messages)

    monkeypatch.setattr("app.integrations.email_imap.fetch_messages", fake_fetch)
    return inbox_sync(make_ctx("inbox.sync", "followup"), {}), seen


def test_inbox_sync_links_and_dedupes(db, monkeypatch):
    company, app, contact, out = _seed_inbox(db)
    own = _email("<me@gmail.com>", "zainab@example.com", "Sent", "my own mail")
    personal = _email("<p1@gmail.com>", "friend@gmail.com", "Dinner?", "Are we still on for Friday?")
    result, seen = _sync(monkeypatch, [REPLY, REJECTION, REPLY, own, personal])
    assert result["stored"] == 2 and result["skipped"] == 3
    assert seen["since"] is not None

    reply = db.scalar(select(Correspondence).where(Correspondence.message_id == "<r1@acme.ai>"))
    assert (reply.outreach_id, reply.contact_id, reply.company_id, reply.application_id) == \
        (out.id, contact.id, company.id, app.id)
    rej = db.scalar(select(Correspondence).where(Correspondence.message_id == "<g1@greenhouse.io>"))
    assert rej.company_id == company.id and rej.application_id == app.id and rej.meta["ats"] is True
    assert db.scalar(select(func.count(Correspondence.id))) == 2  # personal mail never stored
    keys = set(db.scalars(select(Task.dedupe_key).where(Task.kind == "correspondence.classify")).all())
    assert keys == {f"classify:{reply.id}", f"classify:{rej.id}"}
    cursor = db.get(Setting, "_inbox_cursor").value
    assert cursor["stored"] == 2 and datetime.fromisoformat(cursor["since"]) >= seen["since"]  # never moves back

    again, _ = _sync(monkeypatch, [REPLY, REJECTION])
    assert again["stored"] == 0 and again["skipped"] == 2


def test_inbox_sync_without_imap_is_skipped_and_logged_once(db):
    ctx = make_ctx("inbox.sync", "followup")
    assert inbox_sync(ctx, {}) == {"skipped": "imap_not_configured"}
    assert inbox_sync(ctx, {}) == {"skipped": "imap_not_configured"}
    logged = db.scalar(select(func.count(AgentEvent.id)).where(AgentEvent.message.like("%IMAP is not configured%")))
    assert logged == 1


def test_classify_rules():
    assert classify_rules("Interview invitation", "We'd like to invite you to an interview", from_known=False)[0] \
        == "interview_invite"
    assert classify_rules("Offer?", "We regret to inform you... offer letter", from_known=True)[0] is None
    assert classify_rules("Re: hi", "sounds good", from_known=True) == ("recruiter_reply", False, [])
    assert classify_rules("Hello", "random", from_known=False)[0] is None


def test_classification_updates_application_contact_and_notifies(db, monkeypatch):
    company, app, contact, _ = _seed_inbox(db)
    _sync(monkeypatch, [REPLY, REJECTION])
    reply = db.scalar(select(Correspondence).where(Correspondence.message_id == "<r1@acme.ai>"))
    rej = db.scalar(select(Correspondence).where(Correspondence.message_id == "<g1@greenhouse.io>"))

    # Claude path (no strong rule): FakeLLM decides it's a recruiter reply.
    llm = FakeLLM({"followup.classify": {
        "classification": "recruiter_reply", "summary": "Sara is happy to chat and asks about Thursday.",
        "requires_attention": True, "suggested_status": "recruiter_response", "interview_datetime": "",
        "feedback": ""}})
    out = classify_correspondence(make_ctx("correspondence.classify", "followup", {"correspondence_id": reply.id},
                                           llm), {"correspondence_id": reply.id})
    assert out["method"] == "llm" and out["classification"] == "recruiter_reply"
    assert "<untrusted" in llm.calls[0]["user"] or "email:" in llm.calls[0]["user"]
    assert llm.calls[0]["include_profile"] is False
    db.expire_all()
    assert db.get(Application, app.id).status == "recruiter_response"
    c = db.get(Contact, contact.id)
    assert c.last_response_at is not None and c.crm_stage == "response_received"
    note = db.scalar(select(Notification).where(Notification.dedupe_key == f"corr:{reply.id}"))
    assert note.severity == "important" and note.title.startswith("Reply from")

    # Rules path: strong rejection never goes to Claude.
    llm2 = FakeLLM()
    out = classify_correspondence(make_ctx("correspondence.classify", "followup", {"correspondence_id": rej.id},
                                           llm2), {"correspondence_id": rej.id})
    assert out["method"] == "rules" and out["classification"] == "rejection" and llm2.calls == []
    db.expire_all()
    a = db.get(Application, app.id)
    assert a.status == "rejected" and "Kubernetes" in (a.outcome_notes or "")
    note = db.scalar(select(Notification).where(Notification.dedupe_key == f"corr:{rej.id}"))
    assert note.severity == "info" and "declined" in note.title
    assert not db.get(Correspondence, rej.id).requires_attention
