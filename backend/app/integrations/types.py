"""Value types shared by the integrations (and their callers: discovery, follow-up, notifications)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(slots=True)
class InboundEmail:
    """One message read from the user's mailbox (``email_imap.fetch_messages``).

    * ``message_id`` — RFC 5322 Message-ID including angle brackets (``<abc@mail.example>``). When the
      header is missing a stable synthetic id (``<sha1@atlas.local>``) is derived from the raw message.
    * ``from_address`` / ``to_address`` — lower-cased bare addresses; ``to_address`` joins multiple
      recipients with ``", "``. ``from_name`` is the display name (may be empty).
    * ``date`` — timezone-aware (UTC). Falls back to the IMAP INTERNALDATE when ``Date:`` is missing/bad.
    * ``text`` — plain-text body (derived from the HTML part when there is no text/plain part).
    * ``html`` — the text/html part, if any. Untrusted content: wrap with ``app.core.untrusted.wrap``.
    * ``references`` — Message-IDs from the ``References`` header, oldest first.
    * ``raw_headers`` — header name → value (repeated headers joined with a newline).
    """

    message_id: str
    from_address: str
    to_address: str
    subject: str
    date: datetime
    text: str = ""
    html: str | None = None
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    raw_headers: dict[str, str] = field(default_factory=dict)
    from_name: str = ""
    uid: str | None = None
    folder: str = "INBOX"

    @property
    def thread_ids(self) -> list[str]:
        """All Message-IDs this message refers to (References + In-Reply-To), oldest first, unique."""
        ids = list(self.references)
        if self.in_reply_to and self.in_reply_to not in ids:
            ids.append(self.in_reply_to)
        return ids
