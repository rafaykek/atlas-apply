"""The application agent's daily cap is held back from background agents."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.settings_store import update_section
from app.db import session_scope
from app.llm.client import LLM, BudgetExceeded
from app.models import LLMCall


def _spend(agent: str, usd: float) -> None:
    with session_scope() as s:
        s.add(LLMCall(ts=datetime.now(UTC), agent=agent, model="claude-opus-5-5", input_tokens=0, output_tokens=0,
                      cache_read_tokens=0, cache_write_tokens=0, web_searches=0, cost_usd=usd, latency_ms=1,
                      success=True))


def test_background_work_cannot_spend_the_application_reserve():
    with session_scope() as s:
        update_section(s, "budgets", {"daily_llm_usd": 10, "per_agent_daily_usd": {
            "application": 4, "matching": 9, "qualification": 9}})
    _spend("qualification", 5.5)
    LLM("matching").check_budget()  # 5.5 < 10 - 4
    _spend("matching", 0.6)
    with pytest.raises(BudgetExceeded, match=r"\$4.00 kept for preparing applications"):
        LLM("matching").check_budget()  # 6.1 >= 10 - 4
    LLM("application").check_budget()  # the reserve is the application agent's to use
    _spend("application", 3.0)
    with pytest.raises(BudgetExceeded, match="kept for preparing applications"):
        LLM("qualification").check_budget()  # 9.1 >= 10 - 1
    _spend("application", 0.5)  # reserve almost used up: background may use what is left of the day
    with session_scope() as s:
        update_section(s, "budgets", {"daily_llm_usd": 12})
    LLM("qualification").check_budget()  # 9.6 < 12 - 0.5
    _spend("application", 0.5)  # reserve fully used: only the plain daily budget applies
    LLM("qualification").check_budget()  # 10.1 < 12
    _spend("qualification", 2.0)
    with pytest.raises(BudgetExceeded, match=r"daily LLM budget \$12.00 reached$"):
        LLM("qualification").check_budget()


def test_application_documents_share_the_reserve():
    """Rewriting a CV or cover letter (cv_optimizer) is application work: it may use the reserve, and what it
    spends counts towards it."""
    with session_scope() as s:
        update_section(s, "budgets", {"daily_llm_usd": 10, "per_agent_daily_usd": {
            "application": 4, "cv_optimizer": 9, "matching": 9}})
    _spend("matching", 6.5)  # background has reached daily - reserve
    with pytest.raises(BudgetExceeded):
        LLM("matching").check_budget()
    LLM("cv_optimizer").check_budget()  # a cover-letter rewrite still runs
    _spend("cv_optimizer", 3.0)  # 1.0 of the reserve left
    with pytest.raises(BudgetExceeded):
        LLM("matching").check_budget()  # 9.5 >= 10 - 1
