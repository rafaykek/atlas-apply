"""Hands-on demo of "Open prefilled form", the "Waiting for you" hand-off and the "Fill with Atlas Apply" extension.

Runs a separate demo Atlas Apply on http://127.0.0.1:8010 against the local mock job site:

* its own data folder (data/demo) and SQLite database, wiped on every start; your real Atlas Apply (port 8000) and its
  database are untouched;
* the mock job site stands in for employers, so no application ever leaves this Mac;
* Claude is switched off and only submission tasks run (no job discovery, no preparation, no usage).

    backend/.venv/bin/python backend/scripts/demo_handoff.py             # interactive: click through it yourself
    backend/.venv/bin/python backend/scripts/demo_handoff.py --selftest  # run every flow automatically, save screenshots

Three demo applications:
  1. Acme Robotics (demo)  — Greenhouse form: "Open prefilled form" (Atlas Apply fills, you click Submit)
  2. Zeta Labs (demo)      — Ashby form: the Chrome extension fills it in a browser window, you submit and record
  3. Trivia Travel (demo)  — Greenhouse form that emails a code after Submit (the Trivago case): "Approve & apply",
                             then paste the code AB12CD34 in the "Waiting for you" panel
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DEMO = ROOT / "data" / "demo"
SCREENS = ROOT / "data" / "demo-screens"
EXTENSION = ROOT / "extension"
PORT = 8010
BASE = f"http://127.0.0.1:{PORT}"  # 127.0.0.1, not localhost: cookies ignore ports, so the demo login can't
#                                    replace your real Atlas Apply session on localhost:8000
EMAIL, PASSWORD = "demo@example.com", "atlas-demo-123"
TOKEN = "atl_demo-only-token-for-the-local-demo"
CODE = "AB12CD34"  # the mock site's emailed code

GH_CUSTOM = {"Why do you want to join": "I build production LLM systems and Acme's agent platform fits that.",
             "Which of these areas": ["LLM applications", "Data engineering"]}
ASHBY_CUSTOM = {"Why do you want to work": "Evaluation-driven LLM engineering.", "Which areas": ["Agents"],
                "Have you built LLM evaluation": ["No"]}


def isolate(selftest: bool) -> None:
    """Point every setting at the demo folder before any Atlas Apply module reads them."""
    if DEMO.exists():
        shutil.rmtree(DEMO)
    (DEMO / "candidate").mkdir(parents=True)
    cv = ROOT / "data" / "candidate" / "master_cv_v1.pdf"
    if cv.exists():
        shutil.copy(cv, DEMO / "candidate" / "master_cv_v1.pdf")
    os.environ.update({
        "ATLAS_ENV_FILE": "",  # don't read .env: no real database, credentials or Claude
        "DATA_DIR": str(DEMO),
        "DATABASE_URL": f"sqlite:///{DEMO / 'demo.db'}",
        "SECRET_KEY": "demo-secret-key-local-only-0123456789abcdef",
        "SUBMISSION_DRY_RUN": "false",  # the final clicks only ever reach the local mock site
        "EMBEDDED_WORKER": "false",
        "BROWSER_PROFILE_DIR": str(DEMO / "browser"),
        "BROWSER_HEADLESS": "true",
        "ANTHROPIC_API_KEY": "",
    })
    if selftest:
        os.environ["ATLAS_NO_DISPLAY"] = "1"  # no windows popping up: the hand-off uses the live view only
    for var in ("SMTP_HOST", "IMAP_HOST", "TELEGRAM_BOT_TOKEN", "ADMIN_EMAIL", "ADMIN_PASSWORD", "SETUP_TOKEN"):
        os.environ.pop(var, None)
    sys.path.insert(0, str(BACKEND))
    import app.llm.claude_code as claude_code
    import app.llm.client as llm_client

    claude_code.find_cli = lambda: None  # never reach your Claude Code
    llm_client._profile_available = lambda: False


def seed(ats_base: str) -> dict[str, int]:
    from sqlalchemy import select

    from app.automation.forms import extract_form
    from app.bootstrap import bootstrap
    from app.core.security import hash_password
    from app.db import SessionLocal, init_db, session_scope
    from app.models import ApiToken, Application, Job, User
    from tests.automation.conftest import PROFILE_ANSWERS, answers_for, make_application

    init_db()
    bootstrap()
    with session_scope() as s:
        user = User(email=EMAIL, password_hash=hash_password(PASSWORD), role="owner", name="Demo")
        s.add(user)
        s.flush()
        s.add(ApiToken(user_id=user.id, name="Demo extension", token_hash=hashlib.sha256(TOKEN.encode()).hexdigest(),
                       prefix=TOKEN[:10]))

    def make(path: str, method: str, custom: dict, company: str, title: str, **kw: Any) -> int:
        url = ats_base + path
        db = SessionLocal()
        try:
            app_id = make_application(db, url=url, method=method, status="needs_review", company=company,
                                      questions=answers_for(extract_form(url, method), PROFILE_ANSWERS, custom), **kw)
            app = db.get(Application, app_id)
            job = db.scalar(select(Job).where(Job.id == app.job_id))
            job.title = title
            app.prepared_at = app.created_at
            db.commit()
            return app_id
        finally:
            db.close()

    return {
        "prefilled": make("/greenhouse/acme/jobs/4012345", "greenhouse", GH_CUSTOM, "Acme Robotics (demo)",
                          "AI Engineer", with_cover_letter=True),
        "extension": make("/ashby/acme/9f8e/application", "ashby", ASHBY_CUSTOM, "Zeta Labs (demo)",
                          "Senior LLM Engineer"),
        "code": make("/greenhouse/acme/jobs/4012345?variant=emailcode", "greenhouse", GH_CUSTOM,
                     "Trivia Travel (demo)", "AI Platform Engineer"),
    }


def start_api() -> Any:
    import uvicorn

    from app.main import create_app

    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name="demo-api").start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.1)
    raise SystemExit(f"the demo API didn't start on port {PORT} (is it in use?)")


def demo_worker() -> Any:
    """The real worker, cut down: no scheduler (no discovery, no Claude) and only submission tasks."""
    from collections import Counter

    from app.orchestrator import queue
    from app.orchestrator.registry import TASKS
    from app.orchestrator.worker import Worker

    class DemoWorker(Worker):
        def _fill_capacity(self) -> bool:
            claimed = False
            while len(self.running) < 2 and not self.stop_event.is_set():
                busy = Counter(t.kind for t, _, _ in self.running.values())
                if busy["application.submit"] >= TASKS["application.submit"].concurrency:
                    break
                task = queue.claim(self.worker_id, {"application.submit"})
                if task is None:
                    break
                claimed = True
                self.running[task.id] = (task, self.executor.submit(self._execute, task), time.monotonic())
            return claimed

    w = DemoWorker(threads=2, poll_seconds=1)
    w.scheduler.tick = lambda: None
    return w


def launch_extension_browser(p: Any, *, headless: bool) -> tuple[Any, Any]:
    """Chromium with the extension loaded (its own throwaway profile), already connected to the demo Atlas Apply."""
    ctx = p.chromium.launch_persistent_context(
        str(DEMO / "chrome-with-extension"), channel="chromium", headless=headless, no_viewport=True,
        args=[f"--disable-extensions-except={EXTENSION}", f"--load-extension={EXTENSION}"])
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15_000)
    sw.evaluate("([b, t]) => chrome.storage.local.set({base: b, token: t})", [BASE, TOKEN])
    return ctx, sw


# --- selftest -------------------------------------------------------------------------------------------------------


def selftest(apps: dict[str, int], ats_base: str) -> None:
    import httpx
    from playwright.sync_api import sync_playwright

    from app.db import session_scope
    from app.models import Application

    SCREENS.mkdir(parents=True, exist_ok=True)
    for old in SCREENS.glob("*.png"):
        old.unlink()
    api = httpx.Client(base_url=BASE, headers={"X-Atlas-CSRF": "1"}, timeout=30)
    assert api.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 200

    def status(app_id: int) -> Application:
        with session_scope() as s:
            row = s.get(Application, app_id)
            s.expunge(row)
            return row

    def wait_handoff(app_id: int, kind: str | None = None, timeout: float = 90) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for h in api.get("/api/handoffs/active").json():
                if h["application_id"] == app_id and (kind is None or h["kind"] == kind):
                    return h
            time.sleep(1)
        raise AssertionError(f"no hand-off for application {app_id}: {status(app_id).status} {status(app_id).status_reason}")

    with sync_playwright() as p:
        ui_browser = p.chromium.launch(headless=True)
        ui = ui_browser.new_context(viewport={"width": 1360, "height": 1000})
        ui.add_cookies([{"name": "atlas_session", "value": api.cookies.get("atlas_session"), "url": BASE}])
        page = ui.new_page()

        # 1. Open prefilled form
        page.goto(f"{BASE}/applications/{apps['prefilled']}")
        page.get_by_role("button", name="Open prefilled form").wait_for()
        page.screenshot(path=str(SCREENS / "1a-open-prefilled-form-button.png"))
        page.get_by_role("button", name="Open prefilled form").click()
        page.get_by_role("dialog").get_by_role("button", name="Open prefilled form").wait_for()
        page.wait_for_timeout(500)  # let the dialog finish fading in
        page.screenshot(path=str(SCREENS / "1b-confirm.png"))
        page.get_by_role("dialog").get_by_role("button", name="Open prefilled form").click()
        h = wait_handoff(apps["prefilled"], "assisted")
        page.get_by_text("Waiting for you").first.wait_for(timeout=30_000)
        live = page.get_by_alt_text("The waiting application page")
        live.wait_for(timeout=30_000)  # live view (no window here)
        page.wait_for_function("() => { const i = document.querySelector('img[alt=\"The waiting application page\"]');"
                               " return i && i.complete && i.naturalWidth > 0; }", timeout=15_000)  # really shown
        page.wait_for_timeout(1000)
        page.screenshot(path=str(SCREENS / "1c-waiting-for-you-live-view.png"), full_page=True)
        # in the demo you click Submit in the window or the live view; the selftest stops waiting instead
        page.get_by_role("button", name="Stop waiting").click()
        for _ in range(30):
            if status(apps["prefilled"]).status == "needs_human":
                break
            time.sleep(1)
        row = status(apps["prefilled"])
        assert row.status == "needs_human", (row.status, row.status_reason)
        print(f"1. Open prefilled form: filled, waited for you (hand-off {h['id']}), stop → {row.status}: "
              f"{(row.status_reason or '')[:120]}")

        # 3. Emailed code (the Trivago case)
        page.goto(f"{BASE}/applications/{apps['code']}")
        page.get_by_role("button", name="Approve & apply").click()
        page.get_by_role("dialog").get_by_role("button", name="Approve & apply").click()
        h = wait_handoff(apps["code"], "code")
        page.get_by_label("Verification code").wait_for(timeout=30_000)
        page.screenshot(path=str(SCREENS / "3a-code-requested.png"), full_page=True)
        page.get_by_label("Verification code").fill("AB12-CD99")  # a wrong code first
        page.get_by_role("button", name="Submit code").click()
        page.get_by_text("Incorrect security code").wait_for(timeout=30_000)
        page.screenshot(path=str(SCREENS / "3b-wrong-code.png"), full_page=True)
        page.get_by_label("Verification code").fill(CODE)
        page.get_by_role("button", name="Submit code").click()
        for _ in range(60):
            if status(apps["code"]).status == "submitted":
                break
            time.sleep(1)
        row = status(apps["code"])
        assert row.status == "submitted", (row.status, row.status_reason)
        page.goto(f"{BASE}/applications/{apps['code']}")
        page.get_by_text("Submission confirmed", exact=True).wait_for(timeout=15_000)
        page.screenshot(path=str(SCREENS / "3c-submitted-with-evidence.png"), full_page=True)
        print(f"3. Emailed code: wrong code shown as wrong, right code accepted → {row.status} "
              f"({row.submission_evidence.get('text', '')[:60]!r})")

        # 2. The extension
        ctx, sw = launch_extension_browser(p, headless=True)
        form = ctx.pages[0] if ctx.pages else ctx.new_page()
        form.set_viewport_size({"width": 1280, "height": 1100})
        form.goto(ats_base + "/ashby/acme/9f8e/application")
        form.bring_to_front()
        tab = sw.evaluate("async () => { const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true});"
                          " return {id: t.id, windowId: t.windowId, url: t.url}; }")
        ext_id = sw.url.split("/")[2]
        # The popup as you'd see it after clicking the icon on the form's tab (opened as a page here, so it is
        # told which tab "the current tab" is).
        popup = ctx.new_page()
        popup.add_init_script(f"chrome.tabs.query = async () => [{json.dumps(tab)}];")
        popup.set_viewport_size({"width": 360, "height": 640})
        popup.goto(f"chrome-extension://{ext_id}/popup.html")
        popup.get_by_text("Matched to this page.").wait_for(timeout=15_000)
        popup.screenshot(path=str(SCREENS / "2a-extension-popup.png"))
        popup.get_by_role("button", name="Fill this form").click()
        popup.locator("#report b").wait_for(timeout=60_000)
        popup.screenshot(path=str(SCREENS / "2b-extension-report.png"))
        popup.close()
        report = sw.evaluate("async (t) => (await chrome.storage.session.get('report:' + t))['report:' + t]", tab["id"])
        assert report["formFound"] and not report["problems"], report
        form.bring_to_front()
        form.screenshot(path=str(SCREENS / "2c-extension-filled-form.png"), full_page=True)
        form.get_by_role("button", name="Submit Application").click()  # you do this
        form.wait_for_function("() => /submitted|thank/i.test(document.body.innerText)", timeout=10_000)
        form.screenshot(path=str(SCREENS / "2d-portal-confirmation.png"))
        rec = sw.evaluate("async ([t, w, a]) => await record(t, w, a, false)", [tab["id"], tab["windowId"],
                                                                                 apps["extension"]])
        row = status(apps["extension"])
        assert row.status == "submitted" and row.submission_evidence["type"] == "browser_extension", rec
        ctx.close()
        page.goto(f"{BASE}/applications/{apps['extension']}")
        page.get_by_text("Submission confirmed", exact=True).wait_for(timeout=15_000)
        page.screenshot(path=str(SCREENS / "2e-recorded-in-atlas.png"), full_page=True)
        print(f"2. Extension: matched the page, filled {report['filled']} fields "
              f"(uploaded {', '.join(report['uploaded'])}), you submitted, recorded → {row.status} "
              f"(confirmation {rec.get('text', '')[:60]!r}, screenshot saved: {rec.get('screenshot_saved')})")
        ui_browser.close()
    print(f"\nScreenshots: {SCREENS}")


# --- main ------------------------------------------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--selftest", action="store_true", help="run every flow automatically and save screenshots")
    args = parser.parse_args()
    isolate(args.selftest)

    from tests.mock_ats.server import MockATS

    ats = MockATS().start()
    print("Setting up the demo (reading the mock forms the way Atlas Apply prepares an application)…", flush=True)
    apps = seed(ats.base_url)
    if args.selftest:
        import app.automation.submit as submit_mod

        submit_mod.mac_notify = lambda *a, **k: None
    start_api()
    worker = demo_worker()

    if args.selftest:
        threading.Thread(target=worker.run_forever, daemon=True, name="demo-worker").start()
        try:
            selftest(apps, ats.base_url)
        finally:
            worker.stop_event.set()
            ats.stop()
        return

    from playwright.sync_api import sync_playwright

    stop = threading.Event()

    def extension_window() -> None:
        with sync_playwright() as p:
            ctx, _ = launch_extension_browser(p, headless=False)
            tab = ctx.pages[0] if ctx.pages else ctx.new_page()
            tab.goto(ats.base_url + "/ashby/acme/9f8e/application")
            while not stop.is_set() and ctx.pages:
                time.sleep(0.5)
            ctx.close()

    threading.Thread(target=extension_window, daemon=True, name="demo-extension").start()
    print(f"""
Atlas Apply demo is running (nothing here reaches a real employer; your real Atlas Apply is untouched).

  Demo Atlas Apply:  {BASE}    sign in with {EMAIL} / {PASSWORD}

  1. Open prefilled form   → Applications → "Acme Robotics (demo)" → Open prefilled form.
     A browser window opens and Atlas Apply fills the form, then stops. Click "Submit application" in that window,
     or in the live view under "Waiting for you". Atlas Apply records the confirmation page.
  2. Extension             → the separate Chromium window already shows Zeta Labs' form. Click the puzzle
     icon → "Fill with Atlas Apply" → Fill this form. Check it, click "Submit Application", then open the
     extension again → "I submitted it: record in Atlas Apply".
  3. Emailed code          → "Trivia Travel (demo)" → Approve & apply. Atlas Apply fills and submits; the portal asks
     for an emailed code. Paste {CODE} in the "Waiting for you" panel (try a wrong one first).

Press Ctrl-C here to stop the demo.
""", flush=True)
    worker.install_signal_handlers()
    try:
        worker.run_forever()
    finally:
        stop.set()
        ats.stop()


if __name__ == "__main__":
    main()
