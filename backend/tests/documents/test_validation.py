"""Anti-fabrication checks used by the CV optimizer, letters and application answers."""

from __future__ import annotations

from app.documents.validation import build_kb_context, check_text, numbers_in
from app.profile.service import get_profile


def _codes(text: str, sources: list[str] | None = None) -> set[str]:
    kb = build_kb_context(get_profile())
    return {i.code for i in check_text(text, kb, number_sources=sources or [kb.corpus], entity_corpus=kb.corpus)}


def test_numbers_and_magnitudes():
    assert [n.value for n in numbers_in("USD 189B+ and 5,000 items")] == [189e9, 5000]


def test_kb_numbers_pass_and_invented_ones_fail():
    assert "unverified_number" not in _codes("Processes about 3,000 shipping documents a day.")
    assert "unverified_number" in _codes("Improved accuracy by 73%.")
    assert "unverified_number" in _codes("Processed 50,000 submissions.")


def test_unknown_employers_blocked_terms_and_years():
    assert "unknown_entity" in _codes("Previously built ranking systems at Google.")
    assert "blocked_term" in _codes("Built dashboards at Harbourline.")
    assert "years_claim" in _codes("AI engineer with 5 years of experience.")
    assert not _codes("Builds LLM agents in Python.")
