"""Process configuration: persisted secret, empty .env values, credential isolation."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.config import Settings, get_settings, reset_settings_cache


def test_generated_secret_key_is_persisted_and_shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    a = Settings(_env_file=None, data_dir=tmp_path).secret_key.get_secret_value()
    b = Settings(_env_file=None, data_dir=tmp_path).secret_key.get_secret_value()  # e.g. the worker process
    assert a and a == b
    mode = stat.S_IMODE(os.stat(tmp_path / ".secret_key").st_mode)
    assert mode == 0o600


def test_empty_env_file_values_are_unset(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=\nTELEGRAM_BOT_TOKEN=\nWORKER_THREADS=\nSECRET_KEY=abc\n")
    s = Settings(_env_file=str(env), data_dir=tmp_path)
    assert s.anthropic_api_key is None
    assert s.telegram_bot_token is None
    assert s.worker_threads == 8


def test_tests_never_see_real_credentials() -> None:
    # conftest disables .env and the `ant` profile; LLM must be unavailable unless a test opts in.
    from app.llm.client import credential_source, llm_available

    assert os.environ.get("ATLAS_ENV_FILE") == ""
    assert get_settings().anthropic_api_key is None
    assert credential_source() is None and not llm_available()


def test_env_api_key_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Atlas Apply never uses paid API billing: an API key alone doesn't make Claude available.
    from app.llm.client import credential_source

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    reset_settings_cache()
    assert credential_source() is None


def test_browser_profile_follows_data_dir(tmp_path: Path) -> None:
    s = Settings(_env_file=None, data_dir=tmp_path, secret_key="x")
    assert s.browser_profile_dir == tmp_path / "browser"
    assert get_settings().browser_profile_dir == Path(os.environ["DATA_DIR"]) / "browser"
