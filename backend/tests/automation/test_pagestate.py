"""Pure helpers of the browser automation: page-state classification, label and selection checks (no browser)."""

from __future__ import annotations

from app.automation.pagestate import PageState, blocked_page, classify

SR_BLOCK = ("SmartRecruiters\nAccess is temporarily restricted\nWe detected unusual activity from your device or "
            "network.\nReasons may include:\n- Automated (bot) activity on your network (IP 203.0.113.7)")


def test_block_pages_are_recognised():
    assert blocked_page(PageState(text=SR_BLOCK)) == "Access is temporarily restricted"
    assert blocked_page(PageState(title="Attention Required! | Cloudflare", text="Sorry, you have been blocked"))
    assert blocked_page(PageState(text="Access Denied\nYou don't have permission to access "
                                       "\"http://careers.example.com/apply\" on this server.\nReference #18.4f"))
    assert blocked_page(PageState(text="Pardon Our Interruption\nAs you were browsing something about your browser "
                                       "made us think you were a bot."))


def test_a_form_that_mentions_blocking_is_not_a_block_page():
    form = PageState(text="Apply\nFirst name\nLast name\nEmail\nHave you been blocked from working in the EU?\n"
                          "We detected unusual activity from your device or network? (security question)", fields=8)
    assert blocked_page(form) is None
    assert blocked_page(PageState(text="Thank you for applying! Our team will review your application.")) is None


def test_block_page_after_submitting_is_its_own_outcome():
    baseline = PageState(text="Apply for AI Engineer\nFirst name\nSubmit application", fields=6)
    after = PageState(title="Attention Required! | Cloudflare", text="Sorry, you have been blocked\nCloudflare Ray ID")
    out = classify(after, baseline)
    assert out is not None and out.kind == "blocked"


def test_stacked_required_markers_are_stripped_from_labels():
    from app.automation.forms import classify_field

    f = classify_field({"rawLabel": "First Name * (required)", "type": "text", "id": "apply-first_name",
                        "required": True})
    assert f.label == "First Name" and f.standard_key == "first_name"
    assert classify_field({"rawLabel": "Email**", "type": "email", "id": "e"}).label == "Email"


def test_a_combobox_showing_a_short_form_of_the_option_counts_as_selected():
    from app.automation.filler import selection_shown

    assert selection_shown("Pakistan +92", "+92")  # Greenhouse phone country picker: flag + dial code
    assert selection_shown("Islamabad, Pakistan", "Islamabad, Pakistan")
    assert not selection_shown("None of the above", "No")
    assert not selection_shown("Pakistan +92", "+91") and not selection_shown("Pakistan +92", "")
