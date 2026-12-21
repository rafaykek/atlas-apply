"""Visa sponsorship / relocation extraction with negation scope and verbatim evidence."""

from __future__ import annotations

import pytest

from app.intel import visa
from app.models.enums import RelocationStatus, SponsorshipStatus

S = SponsorshipStatus
R = RelocationStatus


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We offer visa sponsorship and relocation support for international candidates.", S.CONFIRMED),
        ("Visa sponsorship is available for this position.", S.CONFIRMED),
        ("We can sponsor visas for the right candidate.", S.CONFIRMED),
        ("We sponsor work visas, including the EU Blue Card.", S.CONFIRMED),
        ("As a recognised sponsor with the IND we handle your highly skilled migrant permit.", S.CONFIRMED),
        ("We are a licensed sponsor and support Skilled Worker visas.", S.CONFIRMED),
        ("What we offer:\n- Visa sponsorship and a relocation package\n- 30 days holiday", S.CONFIRMED),
        ("We help you with your visa and work permit application.", S.CONFIRMED),
        ("Visa sponsorship may be available for exceptional candidates.", S.POSSIBLE),
        ("We are open to discussing visa sponsorship.", S.POSSIBLE),
        ("Sponsorship is decided on a case-by-case basis.", S.POSSIBLE),
        ("We are unable to offer visa sponsorship for this role.", S.NOT_OFFERED),
        ("We do not sponsor visas.", S.NOT_OFFERED),
        ("We can't offer sponsorship at this time.", S.NOT_OFFERED),
        ("Visa sponsorship is not available.", S.NOT_OFFERED),
        ("No visa sponsorship.", S.NOT_OFFERED),
        ("Applicants must have the right to work in the UK.", S.NOT_OFFERED),
        ("You must be authorized to work in the United States without sponsorship.", S.NOT_OFFERED),
        ("This position requires an active Secret security clearance.", S.NOT_OFFERED),
        ("Must be a U.S. citizen.", S.NOT_OFFERED),
        ("Do you now or will you in the future require visa sponsorship?", S.UNKNOWN),
        ("We build developer tooling for LLM applications.", S.UNKNOWN),
        ("", S.UNKNOWN),
    ],
)
def test_extract_visa(text: str, expected: SponsorshipStatus) -> None:
    status, evidence = visa.extract_visa(text)
    assert status == expected
    for ev in evidence:
        assert ev["quote"] in text and ev["source"] == "description"
    if expected != S.UNKNOWN:
        assert evidence


def test_visa_mixed_statements() -> None:
    text = "We do not offer relocation, but visa sponsorship is available."
    assert visa.extract_visa(text)[0] == S.CONFIRMED
    assert visa.extract_relocation(text)[0] == R.NOT_OFFERED


def test_work_rights_in_pakistan_is_not_a_restriction() -> None:
    # a requirement to be able to work where you live is not a sponsorship refusal
    text = "You must have the right to work in the country where you reside."
    assert visa.extract_visa(text)[0] != S.NOT_OFFERED


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We provide a generous relocation package.", R.CONFIRMED),
        ("Relocation assistance is available.", R.CONFIRMED),
        ("Relocate to Berlin with our full support!", R.CONFIRMED),
        ("We cover your relocation costs and the first month of housing.", R.CONFIRMED),
        ("Relocation support may be available.", R.POSSIBLE),
        ("Relocation is not offered for this role.", R.NOT_OFFERED),
        ("No relocation.", R.NOT_OFFERED),
        ("We do not provide relocation assistance.", R.NOT_OFFERED),
        ("Our office is in Paris.", R.UNKNOWN),
    ],
)
def test_extract_relocation(text: str, expected: RelocationStatus) -> None:
    status, evidence = visa.extract_relocation(text)
    assert status == expected
    for ev in evidence:
        assert ev["quote"] in text


def test_future_relocation() -> None:
    text = "Start remotely and relocate to our Amsterdam office after six months; we sponsor your visa."
    assert visa.extract_future_relocation(text)
    assert not visa.extract_future_relocation("Fully remote role, no office.")


def test_register_adjustment() -> None:
    register = {"licensed": True, "routes": ["Skilled Worker"], "rating": "Worker (A rating)",
                "matched_name": "Wayve Technologies Ltd"}
    status, ev = visa.register_adjustment(S.UNKNOWN, [], register, R.CONFIRMED, "GB")
    assert status == S.LIKELY and ev[0]["source"] == "register:GB"
    status, _ = visa.register_adjustment(S.UNKNOWN, [], register, R.UNKNOWN, "GB")
    assert status == S.POSSIBLE
    # explicit statements in the posting win over the register
    status, _ = visa.register_adjustment(S.NOT_OFFERED, [], register, R.CONFIRMED, "GB")
    assert status == S.NOT_OFFERED
    assert visa.register_adjustment(S.UNKNOWN, [], {"licensed": False}, R.CONFIRMED, "GB")[0] == S.UNKNOWN
