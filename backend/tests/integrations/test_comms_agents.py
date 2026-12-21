"""outreach.send gates, notification delivery preferences / quiet hours, daily digest, calendar helpers.
SMTP and Telegram are mocked; nothing is ever sent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import reset_settings_cache
from app.models import (
    AuditLog,
    Company,
    Contact,
    Correspondence,
    HumanRequest,
    Job,
    Notification,
    OutreachMessage,
)
from app.orchestrator.errors import DeferTask, RetryableError
from tests.conftest import make_ctx

WED_10_BERLIN = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)  # Wednesday 10:00 CET


class Outbox:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.error: Exception | None = None

    def __call__(self, to, subject, body, **kw):  # noqa: ANN001, ANN204
        if self.error:
            raise self.error
        self.sent.append({"to": to, "subject": subject, "body": body, **kw})
        return f"<msg{len(self.sent)}@example.com>"


@pytest.fixture
def outbox(monkeypatch):
    import app.integrations.email_smtp as smtp

    box = Outbox()
    monkeypatch.setattr(smtp, "send_email", box)
    return box


@pytest.fixture
def clock(monkeypatch):
    import app.agents.outreach_send as mod

    def set_now(dt: datetime) -> None:
        monkeypatch.setattr(mod, "_now", lambda: dt)

    set_now(WED_10_BERLIN)
    return set_now


def _outreach(db, *, status="approved", contact_status="verified_email", email="jane@acme.io", to=None,
              kind="initial", company=None, dnc=False) -> int:
    if company is None:
        company = Company(name="Acme", normalized_name="acme", hq_country="Germany")
        db.add(company)
        db.flush()
    contact = Contact(company_id=company.id, name="Jane Doe", email=email, contact_status=contact_status,
                      crm_stage="outreach_approved", do_not_contact=dnc)
    db.add(contact)
    db.flush()
    msg = OutreachMessage(contact_id=contact.id, company_id=company.id, channel="email", kind=kind,
                          to_address=to or email, subject="Hello", body="Hi Jane", status=status)
    db.add(msg)
    db.commit()
    return msg.id


def _send(oid: int, attempt: int = 1) -> dict:
    from app.agents.outreach_send import send_outreach

    ctx = make_ctx("outreach.send", "outreach", {"outreach_id": oid})
    ctx.attempt = attempt
    return send_outreach(ctx, {"outreach_id": oid})


def test_send_success_updates_crm(db, outbox, clock):
    oid = _outreach(db)
    assert _send(oid) == {"status": "sent", "message_id": "<msg1@example.com>"}
    db.expire_all()
    msg = db.get(OutreachMessage, oid)
    assert msg.status == "sent" and msg.provider_message_id == "<msg1@example.com>" and msg.thread_key == msg.provider_message_id
    contact = db.get(Contact, msg.contact_id)
    assert contact.crm_stage == "outreach_sent" and contact.last_contacted_at is not None
    assert contact.next_follow_up_at.date().isoformat() == "2026-12-16"  # +5 business days
    corr = db.scalar(select(Correspondence).where(Correspondence.outreach_id == oid))
    assert corr.direction == "outbound" and corr.message_id == "<msg1@example.com>"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "outreach.sent"))


def test_follow_up_threads_on_parent(db, outbox, clock):
    first = _outreach(db)
    _send(first)
    parent = db.get(OutreachMessage, first)
    follow = OutreachMessage(contact_id=parent.contact_id, company_id=parent.company_id, channel="email",
                             kind="follow_up", parent_id=first, to_address="jane@acme.io", subject="Re: Hello",
                             body="Following up", status="approved")
    db.add(follow)
    db.commit()
    _send(follow.id)
    assert outbox.sent[-1]["in_reply_to"] == "<msg1@example.com>"
    db.expire_all()
    assert db.get(OutreachMessage, follow.id).thread_key == "<msg1@example.com>"


def test_gates_unapproved_inferred_dnc_and_linkedin(db, outbox, clock):
    assert _send(_outreach(db, status="needs_review")) == {"skipped": "needs_review"}
    inferred = _outreach(db, contact_status="inferred_email", email="jane.doe@acme.io")
    assert _send(inferred) == {"skipped": "unverified_address"}
    db.expire_all()
    msg = db.get(OutreachMessage, inferred)
    assert msg.status == "approved" and "not verified" in msg.error
    assert db.scalar(select(HumanRequest).where(HumanRequest.entity_type == "outreach", HumanRequest.entity_id == inferred))
    mismatch = _outreach(db, to="someone.else@acme.io")
    assert _send(mismatch) == {"skipped": "unverified_address"}
    dnc = _outreach(db, dnc=True)
    assert _send(dnc) == {"skipped": "do_not_contact"}
    db.expire_all()
    assert db.get(OutreachMessage, dnc).status == "cancelled"
    li = _outreach(db)
    db.get(OutreachMessage, li).channel = "linkedin"
    db.commit()
    assert _send(li) == {"skipped": "manual_channel"}
    assert outbox.sent == []


def test_daily_and_company_caps_defer(db, outbox, clock):
    from app.core.settings_store import update_section

    first = _outreach(db)
    _send(first)
    company = db.get(Company, db.get(OutreachMessage, first).company_id)
    update_section(db, "automation", {"max_outreach_sends_per_day": 1})
    db.commit()
    second = _outreach(db, company=company)
    with pytest.raises(DeferTask) as daily:
        _send(second)
    assert daily.value.run_at.date().isoformat() == "2026-12-10"

    update_section(db, "automation", {"max_outreach_sends_per_day": 10, "max_outreach_per_company_per_30d": 1})
    db.commit()
    with pytest.raises(DeferTask) as per_company:
        _send(second)
    assert per_company.value.run_at > WED_10_BERLIN + timedelta(days=29)
    assert len(outbox.sent) == 1


def test_send_window_defers_to_recipient_business_hours(db, outbox, clock):
    clock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))  # Saturday
    oid = _outreach(db)
    with pytest.raises(DeferTask) as exc:
        _send(oid)
    from zoneinfo import ZoneInfo

    local = exc.value.run_at.astimezone(ZoneInfo("Europe/Berlin"))
    assert local.weekday() == 0 and local.hour == 9  # Monday 09:xx Berlin
    clock(datetime(2026, 12, 9, 18, 0, tzinfo=UTC))  # Wednesday 19:00 Berlin
    with pytest.raises(DeferTask):
        _send(oid)
    assert outbox.sent == []


def test_smtp_errors_retry_then_fail(db, outbox, clock):
    from app.integrations.email_smtp import EmailSendError

    oid = _outreach(db)
    outbox.error = EmailSendError("SMTP connection error", permanent=False)
    with pytest.raises(RetryableError):
        _send(oid, attempt=1)
    db.expire_all()
    assert db.get(OutreachMessage, oid).status == "approved"
    assert _send(oid, attempt=3)["status"] == "failed"
    db.expire_all()
    assert db.get(OutreachMessage, oid).status == "failed"
    assert db.scalar(select(Notification).where(Notification.kind == "outreach_failed"))


def test_smtp_unconfigured_keeps_message_approved(db, clock):
    oid = _outreach(db)
    assert _send(oid) == {"skipped": "smtp_not_configured"}
    db.expire_all()
    msg = db.get(OutreachMessage, oid)
    assert msg.status == "approved" and "not configured" in msg.error


# --- notifications -----------------------------------------------------------------------------------


@pytest.fixture
def channels(monkeypatch):
    import app.integrations.telegram as tg

    sent: dict[str, list] = {"telegram": [], "email": []}
    monkeypatch.setattr(tg, "send_message", lambda text: sent["telegram"].append(text) or True)
    import app.integrations.email_smtp as smtp

    monkeypatch.setattr(smtp, "send_email", lambda to, subject, body, **kw: sent["email"].append((to, subject)) or "<n@x>")
    return sent


def _prefs(db, **values):
    from app.core.settings_store import update_section

    update_section(db, "notifications", values)
    db.commit()


def _notification(db, severity="important") -> int:
    n = Notification(kind="test", title="Approval ready: Acme", body="Review it", severity=severity,
                     action_url="/approvals")
    db.add(n)
    db.commit()
    return n.id


def _deliver(nid: int, now: datetime, monkeypatch, **extra) -> dict:
    import app.notifications.delivery as mod

    monkeypatch.setattr(mod, "_now", lambda: now)
    ctx = make_ctx("notifications.deliver", "notifier", {"notification_id": nid, **extra})
    return mod.deliver(ctx, {"notification_id": nid, **extra})


DAY_PKT = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)  # 12:00 in Islamabad
NIGHT_PKT = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)  # 02:00 in Islamabad


def test_delivery_respects_prefs_and_records(db, channels, monkeypatch):
    nid = _notification(db)
    assert _deliver(nid, DAY_PKT, monkeypatch) == {"skipped": "no_channels"}  # nothing enabled/configured
    _prefs(db, telegram=True, email=True)
    assert _deliver(nid, DAY_PKT, monkeypatch) == {"skipped": "no_channels"}  # enabled but unconfigured: quiet
    for k, v in {"TELEGRAM_BOT_TOKEN": "1:x", "TELEGRAM_CHAT_ID": "42", "SMTP_HOST": "smtp.x", "SMTP_USERNAME": "me@x.io",
                 "SMTP_PASSWORD": "pw"}.items():
        monkeypatch.setenv(k, v)
    reset_settings_cache()
    out = _deliver(nid, DAY_PKT, monkeypatch)
    assert sorted(out["delivered"]) == ["email", "telegram"] and out["failed"] == []
    assert channels["telegram"][0].startswith("[Important] Approval ready: Acme")
    assert channels["email"][0] == ("me@x.io", "[Atlas Apply] [Important] Approval ready: Acme")
    db.expire_all()
    assert set(db.get(Notification, nid).delivered) == {"telegram", "email"}
    assert _deliver(nid, DAY_PKT, monkeypatch) == {"skipped": "no_channels"}  # never sent twice
    info = _notification(db, severity="info")
    assert _deliver(info, DAY_PKT, monkeypatch) == {"skipped": "below_threshold"}


def test_quiet_hours_defer_non_urgent_only(db, channels, monkeypatch):
    _prefs(db, telegram=True)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    reset_settings_cache()
    nid = _notification(db, "important")
    with pytest.raises(DeferTask) as exc:
        _deliver(nid, NIGHT_PKT, monkeypatch)
    assert exc.value.run_at == datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # 08:00 PKT
    urgent = _notification(db, "urgent")
    assert _deliver(urgent, NIGHT_PKT, monkeypatch)["delivered"] == ["telegram"]


def test_daily_digest(db, monkeypatch):
    import app.notifications.delivery as mod

    monkeypatch.setattr(mod, "_now", lambda: datetime.now(UTC))
    for hr in db.scalars(select(HumanRequest)):  # seeded profile confirmations are not "new" today
        hr.created_at = datetime.now(UTC) - timedelta(days=3)
    db.commit()
    ctx = make_ctx("notifications.digest", "notifier")
    assert mod.digest(ctx, {}) == {"skipped": "nothing_new"}
    db.add(Job(company_name="Acme", source="greenhouse", source_job_id="d1", title="AI Engineer",
               stage="high_priority", category="relocation_visa", priority_score=88))
    db.commit()
    _prefs(db, telegram=True)
    out = mod.digest(ctx, {})
    n = db.get(Notification, out["notification_id"])
    assert n.kind == "daily_digest" and "1 new high-priority job" in n.title and "Relocation + visa: 1" in n.body
    assert mod.digest(ctx, {}) == {"skipped": "already_sent"}


# --- calendar helpers --------------------------------------------------------------------------------


def test_timeutil():
    from zoneinfo import ZoneInfo

    from app.automation.timeutil import (
        add_business_days,
        country_code,
        in_quiet_hours,
        next_window_start,
        tz_for_country,
    )

    fri = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
    assert add_business_days(fri, 1).weekday() == 0 and add_business_days(fri, 5).date().isoformat() == "2026-12-18"
    assert country_code("Berlin, Germany") == "DE" and country_code("uk") == "GB" and country_code("Narnia") is None
    assert str(tz_for_country("US")) == "America/New_York" and tz_for_country(None) == UTC
    berlin = ZoneInfo("Europe/Berlin")
    assert next_window_start(WED_10_BERLIN, berlin) is None
    early = next_window_start(datetime(2026, 12, 9, 6, 0, tzinfo=UTC), berlin)  # 07:00 Berlin
    assert early == datetime(2026, 12, 9, 8, 0, tzinfo=UTC)
    assert in_quiet_hours(NIGHT_PKT, (0, 8)) and not in_quiet_hours(DAY_PKT, (0, 8))
    assert in_quiet_hours(datetime(2026, 12, 9, 18, 0, tzinfo=UTC), (22, 7))  # 23:00 PKT, wrap-around
