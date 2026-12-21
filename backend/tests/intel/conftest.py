"""Fixtures for intel tests: per-test caches reset, polite-HTTP throttle disabled for mocked hosts."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _reset_intel_caches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app.core import http
    from app.intel import fx, sponsors

    fx.clear_cache()
    sponsors.lookup_cache_clear()
    monkeypatch.setattr(http, "DEFAULT_INTERVAL", 0.0, raising=False)
    monkeypatch.setattr(http, "_http", None, raising=False)
    yield
    fx.clear_cache()
    sponsors.lookup_cache_clear()


@pytest.fixture
def fixture_path() -> Path:
    return FIXTURES
