"""Read-only mailbox access over IMAP4 + SSL.

``fetch_messages`` is the single entry point used by job-alert ingestion (discovery) and inbox sync
(follow-up). The mailbox is always opened with ``readonly=True`` and bodies are fetched with
``BODY.PEEK[]``: Atlas Apply never marks messages as read, moves or deletes anything.
"""

from __future__ import annotations

import email
import hashlib
import imaplib
import logging
import re
import ssl
import time
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import Message
from email.utils import getaddresses, parseaddr, parsedate_to_datetime

from app.integrations import IntegrationNotConfigured, record_status, require_credentials
from app.integrations.types import InboundEmail

log = logging.getLogger("atlas.integrations.imap")

TIMEOUT_S = 30
FETCH_BATCH = 50
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MSGID_RE = re.compile(r"<[^<>\s]+>")


def _imap_date(dt: datetime) -> str:
    """IMAP date (``06-Dec-2026``), locale independent."""
    return f"{dt.day:02d}-{_MONTHS[dt.month - 1]}-{dt.year}"


def _quote_mailbox(name: str) -> str:
    if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
        return name
    if re.search(r'[\s"\\(){}%*\]]', name):
        return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return name


def _connect(creds: dict) -> imaplib.IMAP4_SSL:
    host = str(creds["host"])
    port = int(creds.get("port") or 993)
    conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_S)
    try:
        conn.login(str(creds["username"]), str(creds["password"]))
    except imaplib.IMAP4.abort:
        raise  # connection dropped: transient, let the caller retry
    except imaplib.IMAP4.error as exc:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
        record_status("imap", False, "IMAP login rejected — check username / app password")
        raise IntegrationNotConfigured(f"IMAP login rejected for {creds['username']}: {exc}", "imap") from exc
    return conn


def _logout(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except Exception:  # noqa: BLE001 - best effort
        pass


def _select(conn: imaplib.IMAP4, folder: str) -> int:
    typ, data = conn.select(_quote_mailbox(folder), readonly=True)
    if typ != "OK":
        detail = data[0].decode(errors="replace") if data and isinstance(data[0], bytes) else data
        raise RuntimeError(f"cannot open IMAP folder {folder!r}: {detail}")
    try:
        return int(data[0])
    except (TypeError, ValueError, IndexError):
        return 0


# --- parsing ----------------------------------------------------------------------------------


def _decode_part(part: Message) -> str:
    try:
        content = part.get_content()  # type: ignore[attr-defined]
        if isinstance(content, bytes):
            raise LookupError("binary content")
        return content
    except (LookupError, UnicodeError, KeyError, AssertionError, ValueError):
        payload = part.get_payload(decode=True) or b""
        if isinstance(payload, str):
            return payload
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")


def html_to_text(html: str) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "head", "title"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _header(msg: Message, name: str) -> str:
    try:
        value = msg.get(name)
    except Exception:  # noqa: BLE001 - malformed header
        return ""
    return " ".join(str(value).split()) if value is not None else ""


def _parse_date(msg: Message, internal: datetime | None) -> datetime:
    raw = _header(msg, "Date")
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            if dt is not None:
                return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC)
        except (TypeError, ValueError, IndexError):
            pass
    return internal or datetime.now(UTC)


def parse_message(raw: bytes, *, uid: str | None = None, folder: str = "INBOX",
                  internal_date: datetime | None = None) -> InboundEmail:
    """Parse raw RFC 822 bytes into an ``InboundEmail`` (multipart + charset aware)."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    texts: list[str] = []
    htmls: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        if part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        if ctype == "text/plain":
            texts.append(_decode_part(part))
        elif ctype == "text/html":
            htmls.append(_decode_part(part))
    html = "\n".join(h for h in htmls if h.strip()) or None
    text = "\n\n".join(t.strip() for t in texts if t.strip())
    if not text and html:
        text = html_to_text(html)

    from_name, from_addr = parseaddr(_header(msg, "From"))
    to_values: list[str] = []
    try:
        to_values = [str(v) for v in (msg.get_all("To") or [])]
    except Exception:  # noqa: BLE001
        pass
    to_addrs = [addr.lower() for _n, addr in getaddresses(to_values) if addr]

    message_id = _header(msg, "Message-ID")
    found = _MSGID_RE.search(message_id)
    if found:
        message_id = found.group(0)
    elif not message_id:
        message_id = f"<{hashlib.sha1(raw).hexdigest()}@atlas.local>"

    irt_raw = _header(msg, "In-Reply-To")
    irt_match = _MSGID_RE.search(irt_raw)
    in_reply_to = irt_match.group(0) if irt_match else (irt_raw or None)
    references = _MSGID_RE.findall(_header(msg, "References"))

    headers: dict[str, str] = {}
    try:
        for name, value in msg.items():
            value_s = str(value)
            headers[name] = f"{headers[name]}\n{value_s}" if name in headers else value_s
    except Exception:  # noqa: BLE001 - keep what we have
        pass

    return InboundEmail(
        message_id=message_id,
        from_address=from_addr.lower(),
        to_address=", ".join(to_addrs),
        subject=_header(msg, "Subject"),
        date=_parse_date(msg, internal_date),
        text=text,
        html=html,
        in_reply_to=in_reply_to,
        references=references,
        raw_headers=headers,
        from_name=from_name,
        uid=uid,
        folder=folder,
    )


def _internal_date(meta: bytes) -> datetime | None:
    tt = imaplib.Internaldate2tuple(meta)
    if tt is None:
        return None
    try:
        return datetime.fromtimestamp(time.mktime(tt), UTC)
    except (OverflowError, ValueError):
        return None


def _fetch_raw(conn: imaplib.IMAP4, uids: list[bytes]) -> list[tuple[str, bytes, datetime | None]]:
    out: list[tuple[str, bytes, datetime | None]] = []
    for i in range(0, len(uids), FETCH_BATCH):
        batch = uids[i : i + FETCH_BATCH]
        typ, data = conn.uid("FETCH", b",".join(batch).decode(), "(UID INTERNALDATE BODY.PEEK[])")
        if typ != "OK" or not data:
            log.warning("IMAP FETCH failed for %d message(s): %s", len(batch), typ)
            continue
        for idx, item in enumerate(data):
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta, raw = item[0], item[1]
            uid_m = re.search(rb"UID (\d+)", meta)
            if uid_m is None and idx + 1 < len(data) and isinstance(data[idx + 1], bytes):
                uid_m = re.search(rb"UID (\d+)", data[idx + 1])
            uid = uid_m.group(1).decode() if uid_m else None
            if isinstance(raw, bytes):
                out.append((uid or "", raw, _internal_date(meta)))
    return out


def fetch_messages(
    folder: str = "INBOX",
    since: datetime | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[InboundEmail]:
    """Read messages (newest first, at most ``limit``) without changing any flags.

    * ``folder`` — mailbox name; when left at the default ``"INBOX"`` and the IMAP integration has a
      configured folder, that folder is used.
    * ``since`` — aware datetime; the server is asked for messages SINCE the previous day (IMAP has day
      granularity and server timezones vary) and results are then filtered precisely by ``date``.
    * ``search`` — extra ASCII IMAP search criteria, e.g. ``'FROM "jobalerts-noreply@linkedin.com"'``.

    Raises ``IntegrationNotConfigured`` when credentials are missing or rejected. Network errors propagate
    (callers' tasks retry them).
    """
    creds = require_credentials("imap")
    if folder == "INBOX" and creds.get("folder"):
        folder = str(creds["folder"])
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    conn = _connect(creds)
    try:
        _select(conn, folder)
        criteria: list[str] = []
        if since is not None:
            criteria += ["SINCE", _imap_date(since.astimezone(UTC) - timedelta(days=1))]
        if search:
            criteria.append(search.strip())
        typ, data = conn.uid("SEARCH", None, *(criteria or ["ALL"]))
        if typ != "OK":
            raise RuntimeError(f"IMAP search failed: {data!r}")
        uids = sorted({u for chunk in data if chunk for u in chunk.split()}, key=int)
        if limit and limit > 0:
            uids = uids[-limit:]
        raws = _fetch_raw(conn, uids) if uids else []
    finally:
        _logout(conn)

    messages: list[InboundEmail] = []
    for uid, raw, internal in raws:
        try:
            parsed = parse_message(raw, uid=uid or None, folder=folder, internal_date=internal)
        except Exception:  # noqa: BLE001 - one malformed message must not break the sync
            log.exception("could not parse IMAP message uid=%s", uid)
            continue
        if since is not None and parsed.date < since:
            continue
        messages.append(parsed)
    messages.sort(key=lambda m: m.date, reverse=True)
    return messages[:limit] if limit and limit > 0 else messages


def test_connection() -> tuple[bool, str]:
    """Log in and open the folder read-only. Changes nothing."""
    creds = require_credentials("imap")
    folder = str(creds.get("folder") or "INBOX")
    try:
        conn = _connect(creds)
    except IntegrationNotConfigured as exc:
        return False, str(exc)
    except (OSError, imaplib.IMAP4.error) as exc:
        return False, f"Could not connect to {creds['host']}:{creds.get('port') or 993}: {exc}"
    try:
        count = _select(conn, folder)
    except Exception as exc:  # noqa: BLE001
        return False, f"Logged in, but could not open {folder!r}: {exc}"
    finally:
        _logout(conn)
    return True, f"Connected as {creds['username']} — {folder} has {count} messages"
