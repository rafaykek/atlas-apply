"""The "Fill with Atlas Apply" extension's in-page filler (extension/content.js) against the LOCAL mock ATS.

The test does what the extension does — fetch the fill data with an extension token, inject content.js into every
frame and run it — then plays the user: it clicks Submit itself and records the submission through the API.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from app.automation.forms import extract_form
from app.models import Application
from tests.automation.conftest import CV_NAME, PROFILE_ANSWERS, answers_for, make_application

pytestmark = pytest.mark.browser

CONTENT_JS = (Path(__file__).resolve().parents[3] / "extension" / "content.js").read_text()
RANK = {"filled": 4, "error": 3, "skipped": 2, "not_found": 1}

GH_CUSTOM = {"Why do you want to join": "I build production LLM systems and Acme's agent platform fits that.",
             "Which of these areas": ["LLM applications", "Data engineering"]}
LEVER_CUSTOM = {"Why are you interested": "Applied AI at scale.", "Which tools": ["Anthropic API", "LangChain"]}
ASHBY_CUSTOM = {"Why do you want to work": "Evaluation-driven LLM engineering.", "Which areas": ["Agents"],
                "Have you built LLM evaluation": ["No"]}


def _ext_headers(client) -> dict[str, str]:  # noqa: ANN001
    token = client.post("/api/extension/tokens", json={"name": "test"}).json()["token"]
    return {"Authorization": f"Bearer {token}", "X-Atlas-CSRF": "1"}


def _fill_data(client, headers: dict[str, str], app_id: int) -> dict[str, Any]:  # noqa: ANN001
    data = client.get(f"/api/ext/applications/{app_id}/fill", headers=headers).json()
    files = {}
    for key, meta in data["files"].items():
        r = client.get(meta["url"], headers=headers)
        assert r.status_code == 200
        files[key] = {"name": meta["name"], "type": "application/pdf", "b64": base64.b64encode(r.content).decode()}
    data["files"] = files
    return data


def _fill_in_browser(page, data: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN001
    """What background.js does: inject into all frames, fill, merge per field (best outcome wins)."""
    results = []
    for frame in page.frames:
        frame.evaluate(CONTENT_JS)
        results.append(frame.evaluate("d => window.__atlas.fill(d)", data))
    by_id: dict[str, dict[str, Any]] = {}
    for r in results:
        if not r["form"]:
            continue
        for f in r["fields"]:
            prev = by_id.get(f["id"])
            if prev is None or RANK.get(f["status"], 0) > RANK.get(prev["status"], 0):
                by_id[f["id"]] = f
    return by_id


def _prepare(db, ats, path: str, method: str, custom: dict, **kw) -> int:  # noqa: ANN001
    url = ats.url(path)
    return make_application(db, url=url, method=method,
                            questions=answers_for(extract_form(url, method), PROFILE_ANSWERS, custom), **kw)


@pytest.fixture
def open_page():
    """A plain browser tab (the user's Chrome), opened on demand: preparing the application (extract_form) runs its
    own Playwright first, and two sync Playwright instances can't be live in one thread."""
    from playwright.sync_api import sync_playwright

    state: dict[str, Any] = {}

    def _open(url: str):  # noqa: ANN202
        state["pw"] = sync_playwright().start()
        state["browser"] = state["pw"].chromium.launch(headless=True)
        pg = state["browser"].new_page(viewport={"width": 1280, "height": 900})
        pg.goto(url)
        return pg

    yield _open
    if "browser" in state:
        state["browser"].close()
        state["pw"].stop()


def _record(client, headers, app_id: int, page) -> dict[str, Any]:  # noqa: ANN001
    texts = []
    for fr in page.frames:  # a new document after the submit: inject again, as background.js does
        fr.evaluate(CONTENT_JS)
        texts.append(fr.evaluate("() => window.__atlas.confirmation()"))
    text = next((t for t in texts if t), "")
    shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
    r = client.post(f"/api/ext/applications/{app_id}/submitted", headers=headers,
                    json={"url": page.url, "text": text, "screenshot": shot})
    assert r.status_code == 200, r.text
    return {"text": text, **r.json()}


def test_greenhouse_form_is_filled_and_the_users_submit_is_recorded(db, ats, client, open_page):
    app_id = _prepare(db, ats, "/greenhouse/acme/jobs/4012345", "greenhouse", GH_CUSTOM, with_cover_letter=True)
    headers = _ext_headers(client)
    page = open_page(ats.url("/greenhouse/acme/jobs/4012345"))
    report = _fill_in_browser(page, _fill_data(client, headers, app_id))
    problems = {k: v for k, v in report.items() if v["status"] in ("error", "not_found")}
    assert not problems, problems
    assert report["resume"]["uploaded"] == CV_NAME
    assert ats.submissions == []  # the extension never submits
    page.get_by_role("button", name="Submit application").click()  # the user does
    page.wait_for_url("**/confirmation", timeout=10_000)
    f = ats.submissions[-1]["fields"]
    assert f["first_name"] == "Zainab" and f["last_name"] == "Hashmi" and f["email"] == "zainab@example.com"
    assert f["country"] == "Pakistan" and f["question_30003"] == "No" and f["question_30004"] == "Yes"
    assert f["question_30006[]"] == ["LLM applications", "Data engineering"] and f["gdpr_consent"] == "1"
    assert f["gender"] == "Decline to self-identify"
    assert ats.submissions[-1]["files"]["resume"]["filename"] == CV_NAME
    rec = _record(client, headers, app_id, page)
    assert "thank you for applying" in rec["text"].lower() and rec["screenshot_saved"]
    db.expire_all()
    app = db.get(Application, app_id)
    assert app.status == "submitted" and app.submission_evidence["type"] == "browser_extension"


def test_lever_form_radio_select_and_checkbox_groups(db, ats, client, open_page):
    app_id = _prepare(db, ats, "/lever/acme/abc-123/apply", "lever", LEVER_CUSTOM)
    headers = _ext_headers(client)
    page = open_page(ats.url("/lever/acme/abc-123/apply"))
    report = _fill_in_browser(page, _fill_data(client, headers, app_id))
    assert not [v for v in report.values() if v["status"] in ("error", "not_found")], report
    page.get_by_role("button", name="Submit application").click()
    page.wait_for_function("() => /Application submitted/i.test(document.body.innerText)", timeout=10_000)
    f = ats.submissions[-1]["fields"]
    card = "cards[11111111-2222-3333-4444-555555555555]"
    assert f["name"] == "Zainab Hashmi" and f[f"{card}[field0]"] == "No" and f[f"{card}[field2]"] == "7+"
    assert sorted(f[f"{card}[field3]"]) == ["Anthropic API", "LangChain"] and f["consent[store]"] == "1"


def test_ashby_buttons_async_combobox_and_shared_checkbox_names(db, ats, client, open_page):
    app_id = _prepare(db, ats, "/ashby/acme/9f8e/application", "ashby", ASHBY_CUSTOM)
    headers = _ext_headers(client)
    page = open_page(ats.url("/ashby/acme/9f8e/application"))
    report = _fill_in_browser(page, _fill_data(client, headers, app_id))
    assert not [v for v in report.values() if v["status"] in ("error", "not_found")], report
    page.get_by_role("button", name="Submit Application").click()
    page.wait_for_function("() => /submitted|thank/i.test(document.body.innerText)", timeout=10_000)
    f = ats.submissions[-1]["fields"]
    assert f["_systemfield_name"] == "Zainab Hashmi" and f["a1b2c3d4-sponsor"] == "Yes"
    assert f["a1b2c3d4-location"] == "Karachi, Pakistan" and f["a1b2c3d4-start"] == "2027-02-01"
    assert f["a1b2c3d4-source"] == "Company website" and f["a1b2c3d4-areas"] == "Agents"
    assert f["reloc-path"] == "Yes" and f["evals-path"] == "No"


def test_greenhouse_embedded_in_a_careers_page_iframe(db, ats, client, open_page):
    app_id = _prepare(db, ats, "/careers/acme", "generic_form", {})
    headers = _ext_headers(client)
    page = open_page(ats.url("/careers/acme"))
    page.wait_for_timeout(500)
    report = _fill_in_browser(page, _fill_data(client, headers, app_id))
    assert report["job_application[first_name]"]["status"] == "filled", report
    assert report["job_application[resume]"]["status"] == "filled"
    frame = next(fr for fr in page.frames if fr != page.main_frame)
    frame.locator("button[type=submit], input[type=submit]").first.click()
    page.wait_for_timeout(1500)
    sub = ats.submissions[-1]
    assert sub["ats"] == "greenhouse_embed"
    assert sub["fields"]["job_application[answers_attributes][0][boolean_value]"] == "1"


def test_unanswered_question_is_reported_not_guessed(db, ats, client, open_page):
    url = ats.url("/greenhouse/acme/jobs/4012345")
    questions = answers_for(extract_form(url, "greenhouse"), PROFILE_ANSWERS, GH_CUSTOM)
    for q in questions:
        if q["id"] == "question_30005":
            q["answer"], q["needs_user_input"] = None, True
    app_id = make_application(db, url=url, method="greenhouse", questions=questions)
    headers = _ext_headers(client)
    page = open_page(url)
    data = _fill_data(client, headers, app_id)
    assert data["unresolved"] == ["Why do you want to join Acme?"]
    report = _fill_in_browser(page, data)
    assert report["question_30005"]["status"] == "error" and "no answer" in report["question_30005"]["detail"]
    assert page.locator("#question_30005").input_value() == ""
