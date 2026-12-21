"""Settings sections (DB-backed preferences) and third-party integrations.

Integration secrets are stored Fernet-encrypted (``IntegrationCredential.secret_encrypted``), returned only
masked, and never written to logs or the audit trail (only the *names* of changed fields are audited).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError

from app.api.deps import DB, CurrentUser, OwnerUser, actor, client_ip
from app.api.profile import validation_422
from app.config import get_settings
from app.core.activity import audit
from app.core.security import decrypt_json, encrypt_json, mask_secret
from app.core.settings_store import SECTIONS, all_sections, get_section, update_section
from app.llm.pricing import MODEL_CHOICES, PRICES
from app.models import IntegrationCredential
from app.schemas.common import Ok
from app.schemas.inputs import IntegrationPut
from app.schemas.ops import IntegrationOut, ModelChoice, TestResult

log = logging.getLogger("atlas.api.settings")
router = APIRouter(prefix="/api", tags=["settings"])


# --- settings sections ----------------------------------------------------------------------------------------------


@router.get("/settings")
def get_settings_sections(db: DB, user: CurrentUser) -> dict[str, Any]:
    return all_sections(db)


@router.get("/settings/model-choices", response_model=list[ModelChoice])
def model_choices(user: CurrentUser) -> list[ModelChoice]:
    return [ModelChoice(id=i, label=label, note=note) for i, label, note in MODEL_CHOICES]


@router.put("/settings/{section}")
def put_settings_section(section: str, patch: dict[str, Any], request: Request, db: DB,
                         user: OwnerUser) -> dict[str, Any]:
    if section not in SECTIONS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown settings section {section!r}")
    unknown = sorted(set(patch) - set(SECTIONS[section].model_fields))
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown setting(s) in {section}: {', '.join(unknown)}")
    before = get_section(db, section).model_dump(mode="json")
    try:
        updated = update_section(db, section, patch).model_dump(mode="json")
    except ValidationError as exc:
        db.rollback()
        raise validation_422(exc) from None
    if section == "models":
        bad = sorted({a["model"] for a in updated["agents"].values() if a["model"] not in PRICES})
        if bad:
            db.rollback()
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown model(s): {', '.join(bad)}")
    changed = sorted(k for k in updated if before.get(k) != updated.get(k))
    audit(actor(user), "settings.updated", "settings", None, {"section": section, "changed": changed},
          client_ip(request), db=db)
    db.commit()
    if section in ("scoring", "compensation") and changed:  # re-rank existing jobs with the new settings
        from app.orchestrator import kinds
        from app.orchestrator.queue import enqueue

        enqueue(kinds.JOBS_REPRIORITIZE, {}, dedupe_key="jobs-reprioritize", title="Re-ranking jobs")
    if section == "budgets" and changed:
        # Work deferred until the budget resets (often tomorrow) is retried now; a task the new budget still
        # doesn't cover just defers again. Without this, raising the budget would change nothing until the reset.
        from app.orchestrator.queue import wake_deferred

        woken = wake_deferred("budget")
        if woken:
            log.info("budgets changed: %d deferred task(s) retried now", woken)
    if section == "schedules" and changed:
        try:  # apply new intervals to the durable schedules right away
            from app.orchestrator.scheduler import Scheduler

            Scheduler().sync()
        except Exception:  # pragma: no cover - the worker re-syncs on its next tick anyway
            log.exception("schedule sync after settings change failed")
    return updated


# --- integrations ------------------------------------------------------------------------------------------------------------


def _f(key: str, label: str, *, secret: bool = False, required: bool = False, placeholder: str = "") -> dict:
    return {"key": key, "label": label, "secret": secret, "required": required, "placeholder": placeholder}


# Used only when ``app.integrations`` (automation workstream) is not importable.
FALLBACK_INTEGRATIONS: dict[str, dict[str, Any]] = {
    "anthropic": {"label": "Anthropic (Claude)", "description": "Claude API key used by the AI agents.",
                  "fields": [_f("api_key", "API key", secret=True, required=True, placeholder="sk-ant-...")],
                  "required_for": ["AI agents"], "docs_url": "https://console.anthropic.com/settings/keys"},
    "smtp": {"label": "Email sending (SMTP)", "description": "Sends approved outreach from your mailbox.",
             "fields": [_f("host", "SMTP host", required=True), _f("port", "Port", placeholder="587"),
                        _f("username", "Username", required=True),
                        _f("password", "Password / app password", secret=True, required=True),
                        _f("from_address", "From address")],
             "required_for": ["Sending approved outreach"], "docs_url": None},
    "imap": {"label": "Inbox sync (IMAP)", "description": "Reads recruiter replies from your mailbox.",
             "fields": [_f("host", "IMAP host", required=True), _f("port", "Port", placeholder="993"),
                        _f("username", "Username", required=True),
                        _f("password", "Password / app password", secret=True, required=True),
                        _f("folder", "Folder", placeholder="INBOX")],
             "required_for": ["Inbox sync"], "docs_url": None},
    "telegram": {"label": "Telegram notifications", "description": "Push notifications to your Telegram.",
                 "fields": [_f("bot_token", "Bot token", secret=True, required=True),
                            _f("chat_id", "Chat ID", required=True)],
                 "required_for": ["Telegram notifications"], "docs_url": "https://core.telegram.org/bots#how-do-i-create-a-bot"},
    "hunter": {"label": "Hunter.io", "description": "Finds published work emails for decision-makers.",
               "fields": [_f("api_key", "API key", secret=True, required=True)],
               "required_for": ["Email discovery"], "docs_url": "https://hunter.io/api-keys"},
}
_FALLBACK_ENV = {
    "anthropic": {"api_key": "anthropic_api_key"},
    "smtp": {"host": "smtp_host", "port": "smtp_port", "username": "smtp_username", "password": "smtp_password",
             "from_address": "smtp_from"},
    "imap": {"host": "imap_host", "port": "imap_port", "username": "imap_username", "password": "imap_password"},
    "telegram": {"bot_token": "telegram_bot_token", "chat_id": "telegram_chat_id"},
    "hunter": {"api_key": "hunter_api_key"},
}
_FALLBACK_PRIMARY = {"anthropic": "api_key", "smtp": "host", "imap": "host", "telegram": "bot_token", "hunter": "api_key"}


def _integrations_module() -> Any | None:
    try:
        import app.integrations as module

        if all(hasattr(module, n) for n in ("INTEGRATIONS", "describe", "save_credentials", "test", "is_configured")):
            return module
    except ImportError:
        pass
    return None


def _providers() -> dict[str, dict[str, Any]]:
    module = _integrations_module()
    return module.INTEGRATIONS if module else FALLBACK_INTEGRATIONS


def _require_provider(provider: str) -> dict[str, Any]:
    meta = _providers().get(provider)
    if meta is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown integration {provider!r}")
    return meta


def _fallback_env(provider: str) -> dict[str, str]:
    settings = get_settings()
    out: dict[str, str] = {}
    for key, attr in _FALLBACK_ENV[provider].items():
        value = getattr(settings, attr, None)
        value = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        if value not in (None, ""):
            out[key] = str(value)
    return out if out.get(_FALLBACK_PRIMARY[provider]) else {}


def _fallback_describe(db: DB, provider: str) -> dict[str, Any]:
    meta = FALLBACK_INTEGRATIONS[provider]
    row = db.get(IntegrationCredential, provider)
    stored: dict[str, Any] = {}
    if row is not None and row.enabled:
        stored = {**(row.config or {}), **decrypt_json(row.secret_encrypted)}
    env = _fallback_env(provider)
    values = {**stored, **env}
    configured = all(values.get(f["key"]) for f in meta["fields"] if f["required"])
    fields = []
    for f in meta["fields"]:
        value = values.get(f["key"])
        fields.append({**f, "value": (mask_secret(str(value)) if f["secret"] else str(value)) if value else None})
    return {
        "provider": provider, "label": meta["label"], "description": meta["description"], "configured": configured,
        "source": "env" if env else ("dashboard" if stored else None),
        "enabled": True if row is None else bool(row.enabled),
        "status": (row.status if row is not None and configured else ("untested" if configured else "unconfigured")),
        "last_checked_at": row.last_checked_at if row is not None else None,
        "last_error": row.last_error if row is not None else None,
        "required_for": list(meta["required_for"]), "fields": fields, "docs_url": meta.get("docs_url"),
    }


def integration_configured(provider: str) -> bool:
    if provider == "anthropic":
        from app.llm.client import llm_available

        return llm_available()
    module = _integrations_module()
    if module is not None:
        return bool(module.is_configured(provider))
    from app.db import session_scope

    with session_scope() as s:
        return bool(_fallback_describe(s, provider)["configured"])


def describe_integration(db: DB, provider: str) -> IntegrationOut:
    module = _integrations_module()
    data = module.describe(provider, db) if module else _fallback_describe(db, provider)
    if provider == "anthropic":  # Claude comes from Claude Code, not stored fields
        from app.llm.client import credential_source

        source = credential_source()
        data = {**data, "source": source, "configured": source is not None}
        if source is not None and data.get("status") == "unconfigured":
            data["status"] = "untested"
    return IntegrationOut.model_validate(data)


@router.get("/integrations", response_model=list[IntegrationOut])
def list_integrations(db: DB, user: CurrentUser) -> list[IntegrationOut]:
    return [describe_integration(db, p) for p in _providers()]


@router.put("/integrations/{provider}", response_model=IntegrationOut)
def put_integration(provider: str, body: IntegrationPut, request: Request, db: DB, user: OwnerUser) -> IntegrationOut:
    meta = _require_provider(provider)
    fields = {f["key"]: f for f in meta["fields"]}
    if unknown := sorted(set(body.values) - set(fields)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown field(s) for {provider}: {', '.join(unknown)}")
    values = {k: "" if v is None else str(v).strip() for k, v in body.values.items()}
    if values.get("port") and not values["port"].isdigit():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Port must be a number")
    row = db.get(IntegrationCredential, provider)
    before = {**((row.config or {}) if row else {}), **(decrypt_json(row.secret_encrypted) if row else {})}
    module = _integrations_module()
    if module is not None:
        module.save_credentials(db, provider, values, enabled=body.enabled)
    else:
        if row is None:
            row = IntegrationCredential(provider=provider, config={})
            db.add(row)
        secrets_ = decrypt_json(row.secret_encrypted)
        config = dict(row.config or {})
        for key, value in values.items():
            if fields[key]["secret"]:
                if value:  # blank secret = keep the stored one
                    secrets_[key] = value
            elif value:
                config[key] = int(value) if key == "port" else value
            else:
                config.pop(key, None)
        row.secret_encrypted = encrypt_json(secrets_) if secrets_ else None
        row.config = config
        if body.enabled is not None:
            row.enabled = body.enabled
        row.status, row.last_error = "untested", None
        db.flush()
    row = db.get(IntegrationCredential, provider)
    after = {**((row.config or {}) if row else {}), **(decrypt_json(row.secret_encrypted) if row else {})}
    changed = sorted(k for k in set(before) | set(after) if str(before.get(k)) != str(after.get(k)))
    audit(actor(user), "integration.updated", "integration", None,
          {"provider": provider, "changed_fields": changed, "enabled": row.enabled if row else None},
          client_ip(request), db=db)
    db.commit()
    return describe_integration(db, provider)


@router.post("/integrations/{provider}/test", response_model=TestResult)
def test_integration(provider: str, request: Request, db: DB, user: OwnerUser) -> TestResult:
    _require_provider(provider)
    db.commit()  # the test may open its own session (e.g. to record status)
    ok, message = run_integration_test(provider)
    db.expire_all()
    row = db.get(IntegrationCredential, provider)
    if row is None:
        row = IntegrationCredential(provider=provider, config={})
        db.add(row)
    row.status = "ok" if ok else "error"
    row.last_checked_at = datetime.now(UTC)
    row.last_error = None if ok else message[:2000]
    audit(actor(user), "integration.tested", "integration", None, {"provider": provider, "ok": ok},
          client_ip(request), db=db)
    db.commit()
    return TestResult(ok=ok, message=message)


def run_integration_test(provider: str) -> tuple[bool, str]:
    """Side-effect-free connection check (no message is sent). Never raises."""
    module = _integrations_module()
    if module is not None:
        try:
            ok, message = module.test(provider)
            return bool(ok), str(message)
        except Exception as exc:  # noqa: BLE001
            log.warning("integration test for %s raised", provider, exc_info=True)
            return False, f"{type(exc).__name__}: test failed"
    if not integration_configured(provider):
        return False, "Not configured"
    return False, "Live connection tests are not available in this build; the credentials are saved."


@router.delete("/integrations/{provider}", response_model=Ok)
def delete_integration(provider: str, request: Request, db: DB, user: OwnerUser) -> Ok:
    _require_provider(provider)
    row = db.get(IntegrationCredential, provider)
    if row is not None:
        db.delete(row)
    audit(actor(user), "integration.deleted", "integration", None, {"provider": provider}, client_ip(request), db=db)
    db.commit()
    return Ok()
