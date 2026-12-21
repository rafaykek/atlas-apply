"""Read-only form extraction against the local mock ATS pages."""

from __future__ import annotations

import pytest

from app.automation.adapters import get_adapter
from app.automation.forms import extract_form, standard_key_for

pytestmark = pytest.mark.browser


def _by_key(schema):
    return {f.standard_key: f for f in schema.fields if f.standard_key}


def test_greenhouse_new_form(ats):
    schema = extract_form(ats.url("/greenhouse/acme/jobs/4012345"), "greenhouse")
    keys = _by_key(schema)
    labels = [f.label for f in schema.fields]
    assert len(labels) == len(set(labels)), labels  # react-select's hidden `requiredInput` mirrors aren't questions
    assert {"first_name", "last_name", "email", "phone", "resume", "cover_letter", "linkedin",
            "work_authorization", "requires_sponsorship", "gender", "privacy_consent"} <= set(keys)
    assert keys["first_name"].required and not keys["preferred_name"].required
    # React-select combobox: options read by opening the menu (nothing selected)
    auth = keys["work_authorization"]
    assert auth.type == "select" and auth.options == ["Yes", "No"] and auth.field_ref["control"] == "combobox"
    assert keys["resume"].type == "file" and keys["resume"].kind == "document" and keys["resume"].required
    assert keys["gender"].kind == "eeo" and keys["privacy_consent"].kind == "consent"
    custom = [f for f in schema.fields if f.kind == "custom"]
    assert any(f.type == "textarea" and f.required and "Why do you want" in f.label for f in custom)
    group = next(f for f in custom if f.type == "multiselect")
    assert group.options == ["LLM applications", "Computer vision", "Data engineering", "Robotics"]
    assert keys["work_authorization"].field_ref["ats_question_id"] == "question_30003"
    assert schema.has_captcha and schema.accepts_cover_letter and not schema.requires_account
    assert ats.submissions == []  # inspection never submits


def test_lever_form(ats):
    schema = extract_form(ats.url("/lever/acme/abc-123/apply"), "lever")
    keys = _by_key(schema)
    assert keys["full_name"].field_ref["name"] == "name" and keys["full_name"].required
    assert keys["resume"].label == "Resume/CV" and keys["resume"].required
    assert keys["linkedin"].field_ref["name"] == "urls[LinkedIn]"
    radio = keys["work_authorization"]
    assert radio.type == "radio" and radio.options == ["Yes", "No"] and radio.required
    assert keys["years_experience"].type == "select" and keys["years_experience"].options == ["0-1", "2-3", "4-6", "7+"]
    assert keys["gender"].kind == "eeo"
    assert any(f.type == "multiselect" and "Anthropic API" in f.options for f in schema.fields)
    assert schema.has_captcha  # hCaptcha script/widget


def test_ashby_form(ats):
    schema = extract_form(ats.url("/ashby/acme/9f8e/application"), "ashby")
    keys = _by_key(schema)
    assert keys["full_name"].field_ref["css"] == "#_systemfield_name"
    sponsor = keys["requires_sponsorship"]
    # Real Ashby markup: untyped option buttons, hidden checkbox without id, required only as a title class
    assert sponsor.type == "radio" and sponsor.options == ["Yes", "No"] and sponsor.field_ref["control"] == "buttons"
    assert "sponsorship" in sponsor.label and sponsor.required
    reloc = keys["willing_to_relocate"]  # checkbox group, boxes named per option, required only by title class
    assert reloc.options == ["Yes", "No"] and reloc.required and reloc.id == "reloc-path"
    assert reloc.field_ref["css"] == '[data-field-path="reloc-path"] input[type="checkbox"]'
    evals = next(f for f in schema.fields if f.label.startswith("Have you built LLM evaluation"))
    assert evals.id == "evals-path" and not evals.required
    assert keys["how_did_you_hear"].options == ["LinkedIn", "Company website", "Referral", "Other"]
    assert keys["start_date"].type == "date" and keys["location"].field_ref["control"] == "combobox"
    assert keys["resume"].required and keys["privacy_consent"].kind == "consent"


def test_workable_and_embedded_greenhouse_and_generic(ats):
    workable = extract_form(ats.url("/workable/acme/j/ABC123/apply/"), "workable")
    wk = _by_key(workable)
    assert {"first_name", "last_name", "email", "resume", "work_authorization"} <= set(wk)
    assert wk["cover_letter"].type == "textarea" and workable.accepts_cover_letter
    assert workable.has_captcha  # Turnstile iframe

    embedded = extract_form(ats.url("/careers/acme"), "generic_form")
    assert any("iframe" in n for n in embedded.notes)
    emb = _by_key(embedded)
    assert emb["first_name"].field_ref["name"] == "job_application[first_name]"
    assert emb["willing_to_relocate"].field_ref["ats_question_id"] == "98765"

    generic = extract_form(ats.url("/generic/apply"), "generic_form")
    gen = _by_key(generic)
    assert gen["resume"].label == "Upload your CV" and gen["salary_expectation"].required is False


def test_sign_in_walls(ats):
    wall = extract_form(ats.url("/workday/acme/login"), "generic_form")
    assert wall.requires_account and wall.fields == []
    workday = extract_form("https://acme.wd1.myworkdayjobs.com/en-US/External/job/AI-Engineer_R123", "workday")
    assert workday.requires_account and workday.fields == []  # no browsing needed


def test_standard_key_rules_and_url_normalisation():
    assert standard_key_for("Preferred First Name", "preferred_name", None, "text") == "preferred_name"
    assert standard_key_for("Which country are you authorized to work in?", None, None, "select") == "work_authorization"
    assert standard_key_for("Do you require visa sponsorship?", None, None, "radio") == "requires_sponsorship"
    assert standard_key_for("Tell us about a website you built and the impact it had on the business " * 2,
                            None, None, "textarea") is None
    assert get_adapter("lever", None).form_url("https://jobs.lever.co/acme/1234-abcd") == \
        "https://jobs.lever.co/acme/1234-abcd/apply"
    assert get_adapter(None, "https://jobs.ashbyhq.com/acme/9f8e").form_url("https://jobs.ashbyhq.com/acme/9f8e") == \
        "https://jobs.ashbyhq.com/acme/9f8e/application"
    assert get_adapter(None, "https://apply.workable.com/acme/j/ABC123/").name == "workable"
    assert get_adapter(None, "https://job-boards.greenhouse.io/acme/jobs/1").name == "greenhouse"
