"""Third-party integrations: provider metadata, credential resolution and connection tests.

Credential precedence, per field:
  1. an explicitly set environment variable (via ``get_settings()``; ``.env`` included),
  2. the value stored from the dashboard (``IntegrationCredential``: non-secret ``config`` JSON merged with
     the Fernet-encrypted ``secret_encrypted`` JSON) — ignored when the credential is disabled,
  3. the field default (SMTP port 587, IMAP port 993, IMAP folder INBOX).

Callers::

    from app.integrations import IntegrationNotConfigured, get_credentials, is_configured
    if is_configured("telegram"): ...
    creds = require_credentials("smtp")   # raises IntegrationNotConfigured naming the missing fields

Every integration degrades gracefully: helpers return ``None``/``False`` or raise
``IntegrationNotConfigured`` (a ``PermanentError``: tasks fail fast instead of retrying) — never a crash.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.orchestrator.errors import PermanentError

log = logging.getLogger("atlas.integrations")


class IntegrationNotConfigured(PermanentError):
    """Required credentials are missing for a provider (or were rejected by the provider)."""

    def __init__(self, message: str, provider: str | None = None):
        super().__init__(message)
        self.provider = provider


def _f(key: str, label: str, *, secret: bool = False, required: bool = False, placeholder: str = "") -> dict:
    return {"key": key, "label": label, "secret": secret, "required": required, "placeholder": placeholder}


# Provider metadata (drives Settings → Integrations). ``env`` maps field key → environment variable.
INTEGRATIONS: dict[str, dict[str, Any]] = {
    "anthropic": {
        "label": "Anthropic (Claude)",
        "description": "Claude powers job evaluation, company research, CV tailoring, outreach drafting and QA. "
        "Atlas Apply uses Claude Code on this machine, signed in with your Claude subscription, and nothing else: no "
        "API keys, so it never spends real money. Usage counts against your Claude plan (capped by Settings → "
        "Budgets & models).",
        # No fields: a paid API key can't be stored (see PAID_API_ALLOWED in app.llm.client).
        "fields": [],
        "env": {},
        "defaults": {},
        "required_for": [
            "AI job evaluation & matching",
            "Company research",
            "CV tailoring & cover letters",
            "Outreach drafting",
            "Quality assurance",
        ],
        "docs_url": None,
    },
    "smtp": {
        "label": "Email sending (SMTP)",
        "description": "Sends outreach you approved, from your own mailbox, and optional email notifications to "
        "yourself. Use an app password (Gmail/Outlook). Port 587 = STARTTLS, 465 = SSL.",
        "fields": [
            _f("host", "SMTP host", required=True, placeholder="smtp.gmail.com"),
            _f("port", "Port", placeholder="587"),
            _f("username", "Username", required=True, placeholder="you@gmail.com"),
            _f("password", "Password / app password", secret=True, required=True),
            _f("from_address", "From address", placeholder="Your Name <you@gmail.com>"),
        ],
        "env": {
            "host": "SMTP_HOST",
            "port": "SMTP_PORT",
            "username": "SMTP_USERNAME",
            "password": "SMTP_PASSWORD",
            "from_address": "SMTP_FROM",
        },
        "defaults": {"port": 587},
        "required_for": ["Sending approved outreach emails", "Email notifications to yourself"],
        "docs_url": "https://support.google.com/mail/answer/185833",
    },
    "imap": {
        "label": "Inbox sync (IMAP)",
        "description": "Reads your mailbox (read-only) to detect recruiter replies, interview invitations and "
        "job-alert emails (LinkedIn, Indeed, Wellfound …). IMAP over SSL.",
        "fields": [
            _f("host", "IMAP host", required=True, placeholder="imap.gmail.com"),
            _f("port", "Port", placeholder="993"),
            _f("username", "Username", required=True, placeholder="you@gmail.com"),
            _f("password", "Password / app password", secret=True, required=True),
            _f("folder", "Folder", placeholder="INBOX"),
        ],
        "env": {"host": "IMAP_HOST", "port": "IMAP_PORT", "username": "IMAP_USERNAME", "password": "IMAP_PASSWORD"},
        "defaults": {"port": 993, "folder": "INBOX"},
        "required_for": ["Inbox sync (recruiter replies, interviews)", "Job-alert email ingestion"],
        "docs_url": "https://support.google.com/mail/answer/7126229",
    },
    "telegram": {
        "label": "Telegram notifications",
        "description": "Push notifications (urgent items, approvals ready, daily digest) via your own Telegram "
        "bot. Create a bot with @BotFather, send it a message, then use your chat id.",
        "fields": [
            _f("bot_token", "Bot token", secret=True, required=True, placeholder="123456:ABC-DEF..."),
            _f("chat_id", "Chat id", required=True, placeholder="123456789"),
        ],
        "env": {"bot_token": "TELEGRAM_BOT_TOKEN", "chat_id": "TELEGRAM_CHAT_ID"},
        "defaults": {},
        "required_for": ["Push notifications"],
        "docs_url": "https://core.telegram.org/bots/tutorial#obtain-your-bot-token",
    },
    "hunter": {
        "label": "Hunter.io (optional)",
        "description": "Optional email lookup/verification for recruiter contacts. Results are cached and the "
        "monthly quota is respected. Unverified addresses are never emailed automatically.",
        "fields": [_f("api_key", "API key", secret=True, required=True)],
        "env": {"api_key": "HUNTER_API_KEY"},
        "defaults": {},
        "required_for": ["Recruiter email verification (optional)"],
        "docs_url": "https://hunter.io/api-keys",
    },
}

INT_FIELDS = {"port"}


def _meta(provider: str) -> dict[str, Any]:
    try:
        return INTEGRATIONS[provider]
    except KeyError:
        raise ValueError(f"unknown integration provider {provider!r}") from None


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _coerce(key: str, value: Any) -> Any:
    if key in INT_FIELDS and value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return value


def env_values(provider: str) -> dict[str, Any]:
    """Fields explicitly provided through environment variables (defaults excluded)."""
    from app.config import get_settings

    settings = get_settings()
    explicit = settings.model_fields_set
    out: dict[str, Any] = {}
    for key, env_name in _meta(provider)["env"].items():
        attr = env_name.lower()
        if attr not in explicit:
            continue
        value = _coerce(key, _clean(getattr(settings, attr, None)))
        if value is not None:
            out[key] = value
    return out


def _row_values(row: Any) -> dict[str, Any]:
    from app.core.security import decrypt_json

    if row is None or not row.enabled:
        return {}
    merged: dict[str, Any] = {}
    for key, value in {**(row.config or {}), **decrypt_json(row.secret_encrypted)}.items():
        value = _coerce(key, _clean(value))
        if value is not None:
            merged[key] = value
    return merged


def dashboard_values(provider: str, db: Session | None = None) -> dict[str, Any]:
    """Values stored from the dashboard (decrypted), or {} when absent/disabled."""
    from app.models import IntegrationCredential

    _meta(provider)
    if db is not None:
        return _row_values(db.get(IntegrationCredential, provider))
    from app.db import session_scope

    try:
        with session_scope() as s:
            return _row_values(s.get(IntegrationCredential, provider))
    except Exception:  # pragma: no cover - DB unavailable: env-only operation
        log.exception("could not read stored credentials for %s", provider)
        return {}


def get_credentials(provider: str, db: Session | None = None) -> dict[str, Any]:
    """Resolved credentials for ``provider`` (env > dashboard > defaults). Missing fields are absent."""
    meta = _meta(provider)
    return {**meta.get("defaults", {}), **dashboard_values(provider, db), **env_values(provider)}


def missing_fields(provider: str, creds: dict[str, Any] | None = None) -> list[str]:
    creds = get_credentials(provider) if creds is None else creds
    return [f["key"] for f in _meta(provider)["fields"] if f["required"] and not creds.get(f["key"])]


def is_configured(provider: str) -> bool:
    if provider == "anthropic":  # configured = Claude Code is available (no fields to fill in)
        from app.llm.client import llm_available

        return llm_available()
    try:
        return not missing_fields(provider)
    except ValueError:
        return False


def require_credentials(provider: str) -> dict[str, Any]:
    creds = get_credentials(provider)
    missing = missing_fields(provider, creds)
    if missing:
        label = INTEGRATIONS[provider]["label"]
        raise IntegrationNotConfigured(
            f"{label} is not configured (missing: {', '.join(missing)}) — Settings → Integrations", provider
        )
    return creds


def credential_source(provider: str, db: Session | None = None) -> str | None:
    """"env" when any field comes from the environment, "dashboard" when stored values exist, else None
    (Anthropic may also report "ant_profile", see ``app.llm.client.credential_source``)."""
    if provider == "anthropic":
        from app.llm.client import credential_source as llm_source

        return llm_source()
    if env_values(provider):
        return "env"
    if dashboard_values(provider, db):
        return "dashboard"
    return None


def record_status(provider: str, ok: bool, message: str) -> None:
    """Store the outcome of a connection test / auth failure on the dashboard credential row (if any)."""
    from app.db import session_scope
    from app.models import IntegrationCredential

    try:
        with session_scope() as s:
            row = s.get(IntegrationCredential, provider)
            if row is None:
                return
            row.status = "ok" if ok else "error"
            row.last_error = None if ok else message[:2000]
            row.last_checked_at = datetime.now(UTC)
    except Exception:  # pragma: no cover
        log.exception("could not record integration status for %s", provider)


def test(provider: str) -> tuple[bool, str]:
    """Cheap, side-effect-free connection check (no email/message is sent). Never raises."""
    _meta(provider)
    try:
        if provider == "anthropic":
            from app.llm.client import test_connection
        elif provider == "smtp":
            from app.integrations.email_smtp import test_connection
        elif provider == "imap":
            from app.integrations.email_imap import test_connection
        elif provider == "telegram":
            from app.integrations.telegram import test_connection
        else:
            from app.integrations.hunter import test_connection
        ok, message = test_connection()
    except IntegrationNotConfigured as exc:
        ok, message = False, str(exc)
    except Exception as exc:  # noqa: BLE001 - a test must report, not crash
        log.exception("integration test failed for %s", provider)
        ok, message = False, f"{type(exc).__name__}: {exc}"
    record_status(provider, ok, message)
    return ok, message


# Make pytest ignore this module-level ``test`` function when the package is imported in a test module.
test.__test__ = False  # type: ignore[attr-defined]


def save_credentials(
    db: Session, provider: str, values: dict[str, Any], enabled: bool | None = None
) -> Any:
    """Persist dashboard-entered values: secrets encrypted, other fields in ``config``.

    A blank secret keeps the stored one; a blank non-secret clears it. Unknown keys are ignored.
    """
    from app.core.security import decrypt_json, encrypt_json
    from app.models import IntegrationCredential

    meta = _meta(provider)
    row = db.get(IntegrationCredential, provider)
    if row is None:
        row = IntegrationCredential(provider=provider, config={})
        db.add(row)
    secret = decrypt_json(row.secret_encrypted)
    config = dict(row.config or {})
    for f in meta["fields"]:
        key = f["key"]
        if key not in values:
            continue
        value = "" if values[key] is None else str(values[key]).strip()
        if f["secret"]:
            if value:
                secret[key] = value
        elif value:
            config[key] = value
        else:
            config.pop(key, None)
    row.secret_encrypted = encrypt_json(secret) if secret else None
    row.config = config
    if enabled is not None:
        row.enabled = enabled
    merged = {**meta.get("defaults", {}), **_row_values(row), **env_values(provider)}
    row.status = "unconfigured" if missing_fields(provider, merged) else "untested"
    row.last_error = None
    db.flush()
    return row


def describe(provider: str, db: Session | None = None) -> dict[str, Any]:
    """The ``Integration`` shape of docs/API.md (secret values masked)."""
    from app.core.security import mask_secret
    from app.db import session_scope
    from app.models import IntegrationCredential

    meta = _meta(provider)

    def _build(s: Session) -> dict[str, Any]:
        row = s.get(IntegrationCredential, provider)
        creds = get_credentials(provider, s)
        configured = is_configured(provider) if provider == "anthropic" else not missing_fields(provider, creds)
        fields = []
        for f in meta["fields"]:
            value = creds.get(f["key"])
            shown = mask_secret(str(value)) if (f["secret"] and value) else (None if value is None else str(value))
            fields.append({**f, "value": shown})
        status = row.status if row is not None else ("untested" if configured else "unconfigured")
        if not configured:
            status = "unconfigured"
        return {
            "provider": provider,
            "label": meta["label"],
            "description": meta["description"],
            "configured": configured,
            "source": credential_source(provider, s),
            "enabled": True if row is None else bool(row.enabled),
            "status": status,
            "last_checked_at": row.last_checked_at.isoformat() if row is not None and row.last_checked_at else None,
            "last_error": row.last_error if row is not None else None,
            "required_for": list(meta["required_for"]),
            "fields": fields,
            "docs_url": meta.get("docs_url"),
        }

    if db is not None:
        return _build(db)
    with session_scope() as s:
        return _build(s)


def list_integrations(db: Session | None = None) -> list[dict[str, Any]]:
    return [describe(p, db) for p in INTEGRATIONS]


__all__ = [
    "INTEGRATIONS",
    "IntegrationNotConfigured",
    "credential_source",
    "describe",
    "get_credentials",
    "is_configured",
    "list_integrations",
    "missing_fields",
    "record_status",
    "require_credentials",
    "save_credentials",
    "test",
]
