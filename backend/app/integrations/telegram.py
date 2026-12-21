"""Telegram push notifications through the user's own bot (Bot API ``sendMessage``).

The bot token is part of the Bot API URL, so it is redacted from every log line and error message.
"""

from __future__ import annotations

import logging
import re

from app.core.http import HttpError, get_http
from app.integrations import get_credentials, is_configured, record_status

log = logging.getLogger("atlas.integrations.telegram")

API_BASE = "https://api.telegram.org"
MAX_LEN = 4096  # Bot API limit per message
_TOKEN_RE = re.compile(r"/bot[^/\s]+")


def redact(text: str) -> str:
    return _TOKEN_RE.sub("/bot<redacted>", text)


class _RedactBotToken(logging.Filter):
    """Shared HTTP client logs failing URLs; strip bot tokens from those records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        if "/bot" in message:
            record.msg = redact(message)
            record.args = ()
        return True


_http_logger = logging.getLogger("atlas.http")
if not any(isinstance(f, _RedactBotToken) for f in _http_logger.filters):
    _http_logger.addFilter(_RedactBotToken())


def _creds() -> tuple[str, str] | None:
    creds = get_credentials("telegram")
    token, chat_id = creds.get("bot_token"), creds.get("chat_id")
    if not token or not chat_id:
        return None
    return str(token), str(chat_id)


def _truncate(text: str) -> str:
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 1] + "…"


def send_message(text: str) -> bool:
    """Send a plain-text message to the configured chat. Returns False (never raises) when Telegram is not
    configured or the API call fails."""
    pair = _creds()
    if pair is None:
        return False
    token, chat_id = pair
    try:
        resp = get_http().request(
            "POST",
            f"{API_BASE}/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": _truncate(text), "disable_web_page_preview": True},
            retries=2,
            expected=(200,),
        )
        ok = bool(resp.json().get("ok"))
    except (HttpError, ValueError) as exc:
        message = redact(str(exc))
        log.warning("telegram sendMessage failed: %s", message)
        if isinstance(exc, HttpError) and exc.status in (401, 403, 404):
            record_status("telegram", False, f"Telegram rejected the request ({exc.status}) — check token/chat id")
        return False
    if not ok:
        log.warning("telegram sendMessage returned ok=false")
    return ok


def test_connection() -> tuple[bool, str]:
    """``getMe`` + ``getChat`` (read-only: no message is sent)."""
    if not is_configured("telegram"):
        return False, "Telegram is not configured (bot token and chat id required)"
    pair = _creds()
    assert pair is not None
    token, chat_id = pair
    http = get_http()
    try:
        me = http.request("GET", f"{API_BASE}/bot{token}/getMe", retries=1).json()
    except (HttpError, ValueError) as exc:
        status = getattr(exc, "status", None)
        if status in (401, 404):
            return False, "Bot token rejected by Telegram"
        return False, f"Could not reach Telegram: {redact(str(exc))}"
    if not me.get("ok"):
        return False, "Bot token rejected by Telegram"
    bot = me.get("result", {}).get("username") or "bot"
    try:
        chat = http.request("GET", f"{API_BASE}/bot{token}/getChat", params={"chat_id": chat_id}, retries=1).json()
    except (HttpError, ValueError) as exc:
        return False, f"Connected as @{bot}, but chat {chat_id} is not reachable ({redact(str(exc))}). " \
                      "Send the bot a message first."
    if not chat.get("ok"):
        return False, f"Connected as @{bot}, but chat {chat_id} was not found"
    return True, f"Connected as @{bot} (chat {chat_id})"
