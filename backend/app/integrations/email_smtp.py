"""Outbound email over SMTP: STARTTLS on 587 (default) or implicit TLS on 465.

Only approved outreach (``app.agents.outreach_send``) and notifications-to-self call ``send_email``.
Nothing here decides *whether* to send — callers enforce the approval gates.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid, parseaddr

from app.integrations import record_status, require_credentials

log = logging.getLogger("atlas.integrations.smtp")

TIMEOUT_S = 30


class EmailSendError(Exception):
    """Sending failed. ``permanent`` errors (auth, rejected recipient, 5xx) should not be retried."""

    def __init__(self, message: str, *, permanent: bool):
        super().__init__(message)
        self.permanent = permanent


def _sender(creds: dict) -> tuple[str, str]:
    """(From header value, bare envelope address)."""
    raw = creds.get("from_address") or creds.get("username") or ""
    name, addr = parseaddr(str(raw))
    if "@" not in addr:
        from app.integrations import IntegrationNotConfigured

        raise IntegrationNotConfigured("SMTP from address is missing or invalid (Settings → Integrations → SMTP)",
                                       "smtp")
    return (formataddr((name, addr)) if name else addr), addr


def _connect(creds: dict) -> smtplib.SMTP:
    host = str(creds["host"])
    port = int(creds.get("port") or 587)
    context = ssl.create_default_context()
    if port == 465:
        conn: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_S, context=context)
        conn.ehlo()
    else:
        conn = smtplib.SMTP(host, port, timeout=TIMEOUT_S)
        conn.ehlo()
        conn.starttls(context=context)  # never send credentials or mail in clear text
        conn.ehlo()
    username, password = creds.get("username"), creds.get("password")
    if username and password:
        conn.login(str(username), str(password))
    return conn


def _classify(exc: Exception) -> EmailSendError:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        record_status("smtp", False, "SMTP authentication failed — check username / app password")
        return EmailSendError(f"SMTP authentication failed ({exc.smtp_code})", permanent=True)
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return EmailSendError(f"recipient refused: {', '.join(exc.recipients)}", permanent=True)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return EmailSendError(f"sender refused by server ({exc.smtp_code})", permanent=True)
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return EmailSendError(f"SMTP server does not support a required feature: {exc}", permanent=True)
    if isinstance(exc, smtplib.SMTPResponseException):
        code = exc.smtp_code
        msg = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        return EmailSendError(f"SMTP error {code}: {msg[:300]}", permanent=500 <= code < 600)
    # SMTPServerDisconnected, SMTPConnectError, timeouts, DNS/TLS/socket errors: transient
    return EmailSendError(f"SMTP connection error: {type(exc).__name__}: {exc}", permanent=False)


def _one_line(value: str) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def build_message(
    to: str | list[str],
    subject: str,
    body_text: str,
    *,
    from_header: str,
    from_addr: str,
    in_reply_to: str | None = None,
    references: str | list[str] | None = None,
    reply_to: str | None = None,
) -> EmailMessage:
    recipients = [to] if isinstance(to, str) else list(to)
    parsed = [addr for _name, addr in getaddresses(recipients) if "@" in addr]
    if not parsed:
        raise EmailSendError(f"no valid recipient in {recipients!r}", permanent=True)
    msg = EmailMessage()
    msg["From"] = from_header
    msg["To"] = ", ".join(_one_line(r) for r in recipients)
    msg["Subject"] = _one_line(subject)
    msg["Date"] = formatdate(usegmt=True)
    msg["Message-ID"] = make_msgid(domain=from_addr.rsplit("@", 1)[-1])
    if in_reply_to:
        msg["In-Reply-To"] = _one_line(in_reply_to)
    if references:
        refs = references if isinstance(references, str) else " ".join(r for r in references if r)
        if refs.strip():
            msg["References"] = _one_line(refs)
    if reply_to:
        msg["Reply-To"] = _one_line(reply_to)
    msg.set_content(body_text)
    return msg


def send_email(
    to: str | list[str],
    subject: str,
    body_text: str,
    *,
    in_reply_to: str | None = None,
    references: str | list[str] | None = None,
    reply_to: str | None = None,
) -> str:
    """Send a plain-text email and return the Message-ID header it set (``<...@domain>``).

    Raises ``IntegrationNotConfigured`` when SMTP credentials are missing and ``EmailSendError``
    (with ``permanent``) when the server rejects or the connection fails.
    """
    creds = require_credentials("smtp")
    from_header, from_addr = _sender(creds)
    msg = build_message(
        to, subject, body_text, from_header=from_header, from_addr=from_addr,
        in_reply_to=in_reply_to, references=references, reply_to=reply_to,
    )
    try:
        conn = _connect(creds)
        try:
            refused = conn.send_message(msg, from_addr=from_addr)
        finally:
            try:
                conn.quit()
            except Exception:  # noqa: BLE001 - already sent (or failed); closing is best effort
                pass
    except EmailSendError:
        raise
    except (smtplib.SMTPException, OSError) as exc:
        raise _classify(exc) from exc
    if refused:
        log.warning("some recipients were refused: %s", list(refused))
    log.info("sent email %s to %s", msg["Message-ID"], msg["To"])
    return str(msg["Message-ID"])


def test_connection() -> tuple[bool, str]:
    """Connect, negotiate TLS and authenticate. Sends nothing."""
    creds = require_credentials("smtp")
    _sender(creds)
    try:
        conn = _connect(creds)
        try:
            conn.noop()
        finally:
            try:
                conn.quit()
            except Exception:  # noqa: BLE001
                pass
    except (smtplib.SMTPException, OSError) as exc:
        return False, str(_classify(exc))
    return True, f"Connected to {creds['host']}:{creds.get('port') or 587} as {creds.get('username')}"
