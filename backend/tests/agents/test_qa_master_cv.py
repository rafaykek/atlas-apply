"""Integration: the untouched master CV is true by definition, so QA must find no errors in it.

Catches cross-module mismatches between the document renderer and the QA claim checks (e.g. a section
heading such as "## Certifications" being read as a certification claim)."""

from __future__ import annotations

from app.agents.qa import Issues, check_text, kb_view
from app.documents.render import cv_to_markdown
from app.profile.service import get_profile


def test_master_cv_markdown_passes_qa_without_errors() -> None:
    profile = get_profile()
    issues = Issues()
    check_text(issues, cv_to_markdown(profile.cv), kb_view(profile), location="cv", mode="cv")
    errors = [i for i in issues.items() if i["severity"] == "error"] if hasattr(issues, "items") else [
        i for i in issues._items if i["severity"] == "error"]
    assert errors == []


def test_certification_heading_is_not_a_claim_but_invented_cert_is() -> None:
    profile = get_profile()
    kb = kb_view(profile)
    ok = Issues()
    check_text(ok, "## Certifications\n\n- AWS Certified Machine Learning – Specialty | Amazon Web Services", kb,
               location="cv", mode="cv")
    assert not [i for i in ok._items if i["severity"] == "error"]
    bad = Issues()
    check_text(bad, "## Certifications\n\n- AWS Certified Solutions Architect – Professional", kb,
               location="cv", mode="cv")
    assert any("Certification claim" in i["message"] for i in bad._items if i["severity"] == "error")
