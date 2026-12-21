"""Fixtures for source-connector tests: fast HTTP (no politeness sleeps) and fixture loading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> Any:
    path = FIXTURES / name
    return json.loads(path.read_text(encoding="utf-8")) if name.endswith(".json") else path.read_bytes()


@pytest.fixture(autouse=True)
def _fast_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import http

    monkeypatch.setattr(http.PoliteHttp, "_throttle", lambda self, host: None)
    monkeypatch.setattr(http.PoliteHttp, "_sleep_backoff", staticmethod(lambda attempt, retry_after=None: None))
    monkeypatch.setattr(http, "_http", None)
