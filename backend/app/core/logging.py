"""Structured logging: JSON lines to data/logs/atlas.log, readable console output."""

from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import UTC, datetime

from app.config import get_settings

_REDACT_KEYS = ("password", "api_key", "token", "secret", "authorization", "cookie")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key.startswith("ctx_"):
                payload[key[4:]] = "[redacted]" if any(k in key for k in _REDACT_KEYS) else value
        return json.dumps(payload, default=str)


def configure_logging(process: str = "api") -> None:
    settings = get_settings()
    root = logging.getLogger()
    if getattr(root, "_atlas_configured", False):
        return
    root.setLevel(settings.log_level.upper())
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)-7s [{process}] %(name)s: %(message)s"))
    root.addHandler(console)
    log_dir = settings.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / f"{process}.log", maxBytes=10_000_000, backupCount=5
    )
    file_handler.setFormatter(JsonFormatter())
    root.addHandler(file_handler)
    for noisy in ("httpx", "httpcore", "httpx2", "anthropic", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._atlas_configured = True  # type: ignore[attr-defined]
