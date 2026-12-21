"""Integrations: credential resolution, SMTP, IMAP, Telegram and Hunter (all network mocked)."""

from __future__ import annotations

import email.utils
from datetime import UTC, datetime
from email.message import EmailMessage

import httpx
import pytest
import respx
from sqlalchemy import text

from app.config import reset_settings_cache


@pytest.fixture(autouse=True)
def _fast_http(monkeypatch):
    from app.core import http

    for host in ("api.telegram.org", "api.hunter.io"):
        monkeypatch.setitem(http.HOST_INTERVALS, host, 0.0)
    from app.integrations import hunter

    hunter.clear_cache()


def _env(monkeypatch, **values):
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    reset_settings_cache()


# --- credentials ----------------------------------------------------------------------------------


def test_credentials_env_over_dashboard_and_encryption(db, monkeypatch):
    from app.integrations import (
        INTEGRATIONS,
        credential_source,
        describe,
        get_credentials,
        is_configured,
        save_credentials,
    )

    assert set(INTEGRATIONS) == {"anthropic", "smtp", "imap", "telegram", "hunter"}
    assert all({"label", "description", "fields", "env", "required_for", "docs_url"} <= set(m) for m in
               INTEGRATIONS.values())
    assert not is_configured("smtp") and credential_source("smtp") is None

    save_credentials(db, "smtp", {"host": "smtp.dash.example", "port": "465", "username": "me@dash.example",
                                  "password": "dash-secret-pw", "from_address": "Me <me@dash.example>"})
    db.commit()
    raw = db.execute(text("SELECT secret_encrypted, config FROM integration_credentials WHERE provider='smtp'")).one()
    assert "dash-secret-pw" not in raw[0] and "dash-secret-pw" not in str(raw[1])
    creds = get_credentials("smtp")
    assert creds["password"] == "dash-secret-pw" and creds["port"] == 465 and creds["host"] == "smtp.dash.example"
    assert is_configured("smtp") and credential_source("smtp") == "dashboard"

    _env(monkeypatch, SMTP_HOST="smtp.env.example", SMTP_PASSWORD="env-pw")
    creds = get_credentials("smtp")
    assert creds["host"] == "smtp.env.example" and creds["password"] == "env-pw"  # env wins per field
    assert creds["username"] == "me@dash.example" and creds["port"] == 465  # dashboard fills the rest
    assert credential_source("smtp") == "env"

    # blank secret keeps the stored one; disabling ignores dashboard values
    save_credentials(db, "smtp", {"password": "", "host": "smtp.new.example"}, enabled=False)
    db.commit()
    monkeypatch.delenv("SMTP_HOST")
    monkeypatch.delenv("SMTP_PASSWORD")
    reset_settings_cache()
    assert get_credentials("smtp") == {"port": 587}
    save_credentials(db, "smtp", {}, enabled=True)
    db.commit()
    assert get_credentials("smtp")["password"] == "dash-secret-pw"

    info = describe("smtp")
    pw = next(f for f in info["fields"] if f["key"] == "password")
    assert pw["secret"] and pw["value"] != "dash-secret-pw" and info["configured"] and info["source"] == "dashboard"
    assert describe("imap")["status"] == "unconfigured" and describe("imap")["fields"][4]["value"] == "INBOX"


def test_test_dispatch_never_raises(monkeypatch):
    import app.llm.client as llm_client
    from app.integrations import test

    assert test("telegram")[0] is False
    ok, msg = test("smtp")
    assert ok is False and "not configured" in msg
    monkeypatch.setattr(llm_client, "test_connection", lambda: (True, "Connected — fake"))
    assert test("anthropic") == (True, "Connected — fake")


# --- SMTP -------------------------------------------------------------------------------------------


class FakeSMTP:
    instances: list[FakeSMTP] = []
    fail_with: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):  # noqa: ANN001
        self.host, self.port, self.calls, self.sent = host, port, [], []
        FakeSMTP.instances.append(self)

    def ehlo(self):  # noqa: ANN201
        self.calls.append("ehlo")

    def starttls(self, context=None):  # noqa: ANN001, ANN201
        self.calls.append("starttls")

    def login(self, user, password):  # noqa: ANN001, ANN201
        self.calls.append(("login", user))

    def send_message(self, msg, from_addr=None):  # noqa: ANN001, ANN201
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with
        self.sent.append((msg, from_addr))
        return {}

    def noop(self):  # noqa: ANN201
        return 250, b"ok"

    def quit(self):  # noqa: ANN201
        self.calls.append("quit")


@pytest.fixture
def fake_smtp(monkeypatch):
    import smtplib

    FakeSMTP.instances, FakeSMTP.fail_with = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    _env(monkeypatch, SMTP_HOST="smtp.example.com", SMTP_USERNAME="zainab@example.com", SMTP_PASSWORD="pw",
         SMTP_FROM="Zainab Hashmi <zainab@example.com>")
    return FakeSMTP


def test_send_email_headers_and_starttls(fake_smtp):
    from app.integrations.email_smtp import send_email

    mid = send_email("Jane <jane@acme.io>", "Hello\nInjected: x", "Body text", in_reply_to="<a@x>",
                     references=["<root@x>", "<a@x>"], reply_to="me@example.com")
    conn = fake_smtp.instances[-1]
    assert conn.port == 587 and conn.calls[:3] == ["ehlo", "starttls", "ehlo"] and ("login", "zainab@example.com") in conn.calls
    msg, envelope_from = conn.sent[0]
    assert msg["Message-ID"] == mid and mid.endswith("@example.com>") and envelope_from == "zainab@example.com"
    assert msg["Subject"] == "Hello Injected: x"  # no header injection
    assert msg["In-Reply-To"] == "<a@x>" and msg["References"] == "<root@x> <a@x>"
    assert msg["Reply-To"] == "me@example.com" and msg["From"] == "Zainab Hashmi <zainab@example.com>"
    assert msg.get_content().strip() == "Body text"


def test_send_email_ssl_errors_and_unconfigured(fake_smtp, monkeypatch):
    import smtplib

    from app.integrations import IntegrationNotConfigured
    from app.integrations.email_smtp import EmailSendError, send_email, test_connection

    _env(monkeypatch, SMTP_PORT="465")
    send_email("x@y.com", "s", "b")
    assert fake_smtp.instances[-1].port == 465 and "starttls" not in fake_smtp.instances[-1].calls
    assert test_connection()[0] is True
    fake_smtp.fail_with = smtplib.SMTPRecipientsRefused({"x@y.com": (550, b"no such user")})
    with pytest.raises(EmailSendError) as perm:
        send_email("x@y.com", "s", "b")
    assert perm.value.permanent
    fake_smtp.fail_with = smtplib.SMTPServerDisconnected("gone")
    with pytest.raises(EmailSendError) as transient:
        send_email("x@y.com", "s", "b")
    assert not transient.value.permanent
    for var in ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_PORT"):
        monkeypatch.delenv(var)
    reset_settings_cache()
    with pytest.raises(IntegrationNotConfigured):
        send_email("x@y.com", "s", "b")


# --- IMAP -------------------------------------------------------------------------------------------


def _raw(subject: str, date: datetime, *, html: str | None = None, text_body: str | None = "Hello",
         charset: str = "utf-8", msgid: str | None = None, **headers: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Jane Recruiter <Jane@Acme.io>"
    msg["To"] = "zainab@example.com, other@example.com"
    msg["Subject"] = subject
    msg["Date"] = email.utils.format_datetime(date)
    if msgid:
        msg["Message-ID"] = msgid
    for k, v in headers.items():
        msg[k.replace("_", "-")] = v
    if text_body is not None:
        msg.set_content(text_body, charset=charset)
        if html:
            msg.add_alternative(html, subtype="html")
    else:
        msg.set_content(html or "", subtype="html", charset=charset)
    return msg.as_bytes()


class FakeIMAP:
    messages: dict[bytes, bytes] = {}
    last: FakeIMAP | None = None

    def __init__(self, host, port, ssl_context=None, timeout=None):  # noqa: ANN001
        self.host, self.port, self.selected, self.searches = host, port, None, []
        FakeIMAP.last = self

    def login(self, user, password):  # noqa: ANN001, ANN201
        if password == "wrong":
            import imaplib

            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b"logged in"]

    def select(self, mailbox, readonly=False):  # noqa: ANN001, ANN201
        self.selected = (mailbox, readonly)
        return "OK", [str(len(self.messages)).encode()]

    def uid(self, command, *args):  # noqa: ANN001, ANN201
        if command == "SEARCH":
            self.searches.append(args)
            return "OK", [b" ".join(sorted(self.messages, key=int))]
        uids = args[0].split(",")
        data = []
        for uid in uids:
            raw = self.messages[uid.encode()]
            data.append((f'{uid} (UID {uid} INTERNALDATE "05-Dec-2026 10:00:00 +0000" BODY[] {{{len(raw)}}}'.encode(),
                         raw))
            data.append(b")")
        return "OK", data

    def logout(self):  # noqa: ANN201
        return "BYE", []


def test_fetch_messages_parsing_and_filters(monkeypatch):
    import imaplib

    from app.integrations.email_imap import fetch_messages

    FakeIMAP.messages = {
        b"7": _raw("Interview invitation", datetime(2026, 12, 5, 10, 0, tzinfo=UTC), html="<p>Hi <b>Zainab</b></p>",
                   text_body="Hi Zainab, café time?", msgid="<m7@acme.io>", In_Reply_To="<sent1@example.com>",
                   References="<root@example.com> <sent1@example.com>"),
        b"8": _raw("Résumé reçu", datetime(2026, 12, 6, 8, 30, tzinfo=UTC), html="<html><body><h1>Merci</h1>"
                   "<p>Votre candidature a été reçue.</p><script>x()</script></body></html>", text_body=None,
                   charset="iso-8859-1", msgid="<m8@acme.io>"),
        b"3": _raw("Old alert", datetime(2026, 11, 1, 9, 0, tzinfo=UTC), msgid="<m3@acme.io>"),
        b"9": b"From: bot@x.io\r\nSubject: no id\r\nDate: garbage\r\nContent-Type: text/plain; charset=x-unknown\r\n\r\nraw body\r\n",
    }
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    _env(monkeypatch, IMAP_HOST="imap.example.com", IMAP_USERNAME="zainab@example.com", IMAP_PASSWORD="pw")

    msgs = fetch_messages(since=datetime(2026, 12, 1, tzinfo=UTC), search='FROM "acme.io"', limit=10)
    conn = FakeIMAP.last
    assert conn.selected == ("INBOX", True)  # read-only
    assert conn.searches[0] == (None, "SINCE", "30-Nov-2026", 'FROM "acme.io"')
    assert [m.message_id for m in msgs][:2] == ["<m8@acme.io>", "<m7@acme.io>"]  # newest first, old one filtered
    assert "<m3@acme.io>" not in [m.message_id for m in msgs]
    m7 = next(m for m in msgs if m.message_id == "<m7@acme.io>")
    assert m7.from_address == "jane@acme.io" and m7.from_name == "Jane Recruiter"
    assert m7.to_address == "zainab@example.com, other@example.com" and "café" in m7.text and "<b>Zainab</b>" in m7.html
    assert m7.in_reply_to == "<sent1@example.com>" and m7.references == ["<root@example.com>", "<sent1@example.com>"]
    assert m7.date.tzinfo is not None and m7.uid == "7" and m7.raw_headers["Subject"] == "Interview invitation"
    m8 = next(m for m in msgs if m.message_id == "<m8@acme.io>")
    assert m8.subject == "Résumé reçu" and "Votre candidature a été reçue." in m8.text and "x()" not in m8.text
    m9 = next(m for m in msgs if m.subject == "no id")
    assert m9.message_id.endswith("@atlas.local>") and "raw body" in m9.text and m9.date.tzinfo is not None

    assert len(fetch_messages(limit=2)) == 2


def test_imap_unconfigured_and_rejected(monkeypatch):
    import imaplib

    from app.integrations import IntegrationNotConfigured
    from app.integrations.email_imap import fetch_messages, test_connection

    with pytest.raises(IntegrationNotConfigured):
        fetch_messages()
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    _env(monkeypatch, IMAP_HOST="imap.example.com", IMAP_USERNAME="u@example.com", IMAP_PASSWORD="wrong")
    with pytest.raises(IntegrationNotConfigured):
        fetch_messages()
    assert test_connection()[0] is False


# --- Telegram ----------------------------------------------------------------------------------------


@respx.mock
def test_telegram_send_and_test_connection(monkeypatch, caplog):
    from app.integrations.telegram import send_message, test_connection

    assert send_message("hi") is False  # unconfigured: quietly False
    _env(monkeypatch, TELEGRAM_BOT_TOKEN="123:SECRET", TELEGRAM_CHAT_ID="42")
    route = respx.post("https://api.telegram.org/bot123:SECRET/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}))
    assert send_message("x" * 5000) is True
    sent = route.calls.last.request
    import json

    body = json.loads(sent.content)
    assert body["chat_id"] == "42" and len(body["text"]) == 4096
    respx.get("https://api.telegram.org/bot123:SECRET/getMe").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"username": "atlas_bot"}}))
    respx.get("https://api.telegram.org/bot123:SECRET/getChat").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"id": 42}}))
    assert test_connection() == (True, "Connected as @atlas_bot (chat 42)")
    route.mock(return_value=httpx.Response(401, json={"ok": False}))
    assert send_message("hi") is False
    assert "SECRET" not in caplog.text


# --- Hunter ------------------------------------------------------------------------------------------


ACCOUNT = {"data": {"plan_name": "Free", "requests": {"searches": {"used": 3, "available": 25},
                                                      "verifications": {"used": 0, "available": 50}}}}


@respx.mock
def test_hunter_cached_and_budget_aware(monkeypatch):
    from app.integrations import hunter

    assert hunter.domain_search("acme.io") is None  # not configured
    _env(monkeypatch, HUNTER_API_KEY="hk")
    account = respx.get("https://api.hunter.io/v2/account").mock(return_value=httpx.Response(200, json=ACCOUNT))
    search = respx.get("https://api.hunter.io/v2/domain-search").mock(return_value=httpx.Response(
        200, json={"data": {"domain": "acme.io", "pattern": "{first}", "emails": [{"value": "jane@acme.io"}]}}))
    first = hunter.domain_search("https://www.Acme.io/careers")
    again = hunter.domain_search("acme.io")
    assert first == again and first["pattern"] == "{first}"
    assert search.call_count == 1 and account.call_count == 1  # cached result + cached quota
    assert search.calls.last.request.headers["X-API-KEY"] == "hk" and "hk" not in str(search.calls.last.request.url)

    respx.get("https://api.hunter.io/v2/email-verifier").mock(return_value=httpx.Response(202, json={"data": {}}))
    assert hunter.email_verifier("jane@acme.io") is None  # still verifying: not cached

    hunter.clear_cache()
    exhausted = {"data": {"requests": {"searches": {"used": 25, "available": 25},
                                       "verifications": {"used": 50, "available": 50}}}}
    account.mock(return_value=httpx.Response(200, json=exhausted))
    assert hunter.domain_search("beta.io") is None and search.call_count == 1  # quota respected
    assert hunter.test_connection()[0] is True
