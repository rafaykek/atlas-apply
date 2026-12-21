"""Process-level configuration loaded from environment variables / .env.

Only infrastructure settings live here (paths, secrets, URLs). User-facing,
editable preferences (search targets, weights, schedules, budgets, policies)
live in the database via ``app.core.settings_store`` so they can be changed
from the dashboard without restarting.
"""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"),),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # `KEY=` lines in .env (as in .env.example) mean "not set", not "empty string".
        env_ignore_empty=True,
    )

    # --- runtime -----------------------------------------------------------
    environment: str = Field(default="development", description="development | production | test")
    app_name: str = "Atlas Apply"
    base_url: str = "http://localhost:8000"
    data_dir: Path = PROJECT_ROOT / "data"
    frontend_dist: Path = PROJECT_ROOT / "frontend" / "dist"
    log_level: str = "INFO"

    # --- database ------------------------------------------------------------
    # Empty -> SQLite file in data_dir. Production / Docker: postgresql+psycopg://...
    database_url: str = ""

    # --- security --------------------------------------------------------------
    # Signs session tokens and (absent ENCRYPTION_KEY) derives the at-rest encryption key. If not provided,
    # a key is generated once and persisted to ``<data_dir>/.secret_key`` (mode 600) so that the API and
    # worker processes agree and restarts never orphan encrypted data.
    secret_key: SecretStr = SecretStr("")
    # Fernet key (urlsafe base64, 32 bytes). Used to encrypt credentials & sensitive fields at rest.
    encryption_key: SecretStr | None = None
    session_ttl_hours: int = 24 * 14
    cookie_secure: bool = False  # set true behind HTTPS
    setup_token: SecretStr | None = None  # required to create the first owner account (if set)
    admin_email: str | None = None  # optional bootstrap owner (created on first start)
    admin_password: SecretStr | None = None
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])

    # --- integrations (env always overrides values stored via the dashboard) -----
    anthropic_api_key: SecretStr | None = None  # ignored: Atlas Apply never uses paid API billing (PAID_API_ALLOWED)
    # Kept so old .env files still load. Claude always comes from Claude Code on this machine, signed in with a
    # Claude subscription; "auto" and "api" no longer select an API key (see app.llm.client.PAID_API_ALLOWED).
    llm_backend: Literal["auto", "claude_code", "api"] = "claude_code"
    claude_code_path: str | None = None  # default: found on PATH or in ~/.local/bin
    claude_code_concurrency: int = 2  # Claude Code calls running at once
    claude_code_timeout_s: int = 900
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    imap_host: str | None = None
    imap_port: int = 993
    imap_username: str | None = None
    imap_password: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    hunter_api_key: SecretStr | None = None

    # --- worker ------------------------------------------------------------------
    worker_threads: int = 8
    worker_poll_seconds: float = 2.0
    embedded_worker: bool = False  # run the worker inside the API process (single-process mode)

    # --- browser automation --------------------------------------------------------
    browser_headless: bool = True
    browser_profile_dir: Path | None = None  # default: <data_dir>/browser (persistent sign-ins for ATS portals)
    # Safety switch: when true, the application agent fills forms but never clicks the final submit.
    submission_dry_run: bool = False

    # SSRF guard: links from job posts, pages and emails may only reach public internet addresses. Turn on only
    # to fetch from your own network on purpose (the offline tests do this for their local mock ATS).
    allow_private_network: bool = False

    http_user_agent: str = "Mozilla/5.0 (compatible; AtlasApply/0.1; personal job search assistant)"

    def model_post_init(self, __context) -> None:  # noqa: D401
        if self.browser_profile_dir is None:
            self.browser_profile_dir = Path(self.data_dir) / "browser"
        if not self.secret_key.get_secret_value():
            self.secret_key = SecretStr(_load_or_create_secret(Path(self.data_dir) / ".secret_key"))

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{self.data_dir / 'atlas.db'}"

    @property
    def is_sqlite(self) -> bool:
        return self.resolved_database_url.startswith("sqlite")

    @property
    def documents_dir(self) -> Path:
        p = self.data_dir / "documents"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def candidate_dir(self) -> Path:
        p = self.data_dir / "candidate"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def artifacts_dir(self) -> Path:
        """Screenshots / HTML snapshots captured by browser automation (evidence)."""
        p = self.data_dir / "artifacts"
        p.mkdir(parents=True, exist_ok=True)
        return p


def _load_or_create_secret(path: Path) -> str:
    """Read a persisted secret, creating it atomically (O_EXCL, 0600) on first use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        value = path.read_text().strip()
        if value:
            return value
        raise RuntimeError(f"{path} exists but is empty; delete it or set SECRET_KEY") from None
    value = secrets.token_urlsafe(48)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)
    return value


@lru_cache
def get_settings() -> Settings:
    # ATLAS_ENV_FILE overrides the .env location; an empty value disables it (tests use this so a developer's
    # real credentials in .env can never reach the test suite).
    env_file = os.environ.get("ATLAS_ENV_FILE")
    if env_file is None:
        return Settings()
    return Settings(_env_file=env_file or None)


def reset_settings_cache() -> None:
    get_settings.cache_clear()
