"""Playwright (sync API) browser sessions for form inspection and submission.

* **Persistent profile** in ``settings.browser_profile_dir`` so the user can sign in once to portals that
  need an account (Workday, …): ``python -m app.automation.browser login <url>`` opens a visible
  browser on that profile; cookies are reused by later automation sessions.
* **Headless** per ``settings.browser_headless``; callers request a headed window when a human step is
  needed (assisted submission, CAPTCHA hand-off). Without a display the session falls back to headless
  and reports ``headed = False``. ``park=True`` keeps a headed window minimized ("parked") while Atlas Apply works;
  ``show()`` brings that same page to the front when a portal check needs the user, ``park()`` hides it again.
* **One automation session at a time**: a process-wide lock plus an advisory file lock on the profile
  directory (Chromium cannot share a profile between processes). A busy lock raises ``BrowserBusy``
  (a ``DeferTask``: the calling task is re-queued without consuming an attempt).
* **Evidence**: ``capture()`` stores a full-page screenshot + HTML under
  ``settings.artifacts_dir/<application_id>/`` and returns paths relative to ``settings.data_dir``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.orchestrator.errors import DeferTask

log = logging.getLogger("atlas.browser")

_PROCESS_LOCK = threading.Lock()
DEFAULT_VIEWPORT = {"width": 1280, "height": 1000}
DEFAULT_TIMEOUT_MS = 15_000
NAVIGATION_TIMEOUT_MS = 45_000


class BrowserBusy(DeferTask):
    """Another automation session holds the browser; retry the task a little later."""

    def __init__(self, reason: str = "another browser automation session is running", minutes: int = 3):
        super().__init__(datetime.now(UTC) + timedelta(minutes=minutes), reason)


class BrowserUnavailable(RuntimeError):
    """Playwright/Chromium is not installed or cannot start."""


def display_available() -> bool:
    """Can a headed (visible) browser window be shown on this machine? (``ATLAS_NO_DISPLAY=1``: never, e.g. tests)"""
    if os.environ.get("ATLAS_NO_DISPLAY", "").strip().lower() in {"1", "true", "yes"}:
        return False
    if sys.platform == "darwin" or sys.platform.startswith("win"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@contextlib.contextmanager
def automation_lock(timeout_s: float = 120.0) -> Iterator[None]:
    """Process-wide + cross-process exclusive lock for browser automation."""
    if not _PROCESS_LOCK.acquire(timeout=max(0.0, timeout_s)):
        raise BrowserBusy()
    handle = None
    try:
        handle = _acquire_file_lock(timeout_s)
        yield
    finally:
        if handle is not None:
            _release_file_lock(handle)
        _PROCESS_LOCK.release()


def _acquire_file_lock(timeout_s: float):  # noqa: ANN202
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        return None
    profile = Path(get_settings().browser_profile_dir)
    profile.parent.mkdir(parents=True, exist_ok=True)
    handle = open(profile.parent / f".{profile.name}.atlas-lock", "a+")  # noqa: SIM115
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                raise BrowserBusy("browser profile is in use by another Atlas Apply process") from None
            time.sleep(0.5)


def _release_file_lock(handle) -> None:  # noqa: ANN001
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001  # pragma: no cover
        pass
    handle.close()


class BrowserSession:
    """``with BrowserSession() as bs: bs.page.goto(url)``

    ``headless=None`` uses ``settings.browser_headless``. ``persistent=False`` uses a throw-away profile
    (still serialised by the automation lock).
    """

    def __init__(
        self,
        *,
        headless: bool | None = None,
        persistent: bool = True,
        lock_timeout_s: float = 120.0,
        viewport: dict[str, int] | None = None,
        park: bool = False,
    ) -> None:
        settings = get_settings()
        requested_headless = settings.browser_headless if headless is None else headless
        self.headed = (not requested_headless) and display_available()
        if not requested_headless and not self.headed:
            log.warning("headed browser requested but no display is available; running headless")
        self.persistent = persistent
        self.park_on_start = park and self.headed
        self._cdp: Any = None
        self._window_id: int | None = None
        self.lock_timeout_s = lock_timeout_s
        self.viewport = viewport or DEFAULT_VIEWPORT
        self._lock_cm: contextlib.AbstractContextManager[None] | None = None
        self._pw: Any = None
        self._browser: Any = None
        self.context: Any = None
        self.page: Any = None

    def __enter__(self) -> BrowserSession:
        self._lock_cm = automation_lock(self.lock_timeout_s)
        self._lock_cm.__enter__()
        try:
            self._start()
        except BaseException:
            self._stop()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop()

    def _start(self) -> None:
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise BrowserUnavailable("Playwright is not installed (pip install playwright)") from exc
        settings = get_settings()
        # No stealth/anti-detection flags on purpose: Atlas Apply never hides that it is automated (rule 4).
        args = ["--no-first-run", "--no-default-browser-check"]
        if self.headed:  # a minimized (parked) window must keep rendering and running timers
            args += ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                     "--disable-background-timer-throttling"]
        common: dict[str, Any] = {"headless": not self.headed, "args": args}
        ctx_opts: dict[str, Any] = {
            "viewport": self.viewport,
            "locale": "en-US",
            "accept_downloads": False,
        }
        self._pw = sync_playwright().start()
        try:
            if self.persistent:
                profile = Path(settings.browser_profile_dir)
                profile.mkdir(parents=True, exist_ok=True)
                self.context = self._pw.chromium.launch_persistent_context(str(profile), **common, **ctx_opts)
            else:
                self._browser = self._pw.chromium.launch(**common)
                self.context = self._browser.new_context(**ctx_opts)
        except PlaywrightError as exc:
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message:
                raise BrowserUnavailable(
                    "Chromium for Playwright is missing — run `python -m playwright install chromium`"
                ) from exc
            raise BrowserUnavailable(f"browser failed to start: {message.splitlines()[0][:300]}") from exc
        self.context.set_default_timeout(DEFAULT_TIMEOUT_MS)
        self.context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        if not settings.allow_private_network:
            # SSRF guard: a posting's page (or a redirect from it) must not open this computer or the local
            # network. Only navigations are checked; page sub-resources are left to Chromium's own rules.
            self.context.route("**/*", _guard_navigation)
        pages = list(self.context.pages)
        self.page = pages[0] if pages else self.context.new_page()
        if self.park_on_start:
            self.park()

    # -- the visible window (headed sessions) -------------------------------------------------------
    def _window(self) -> int | None:
        if not self.headed or self.page is None:
            return None
        if self._window_id is None:
            try:
                self._cdp = self.context.new_cdp_session(self.page)
                self._window_id = int(self._cdp.send("Browser.getWindowForTarget")["windowId"])
            except Exception as exc:  # noqa: BLE001 - window control is a convenience
                log.warning("window control unavailable: %s", exc)
                return None
        return self._window_id

    def _set_window_state(self, state: str) -> bool:
        wid = self._window()
        if wid is None:
            return False
        try:
            self._cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": state}})
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("could not set the browser window to %s: %s", state, exc)
            return False

    def park(self) -> bool:
        """Minimize the window (headed sessions): Atlas Apply keeps working in it, out of the user's way."""
        return self._set_window_state("minimized")

    def show(self) -> bool:
        """Restore the window and bring this page to the front, so the user can act on it."""
        ok = self._set_window_state("normal")
        try:
            if self.page is not None and not self.page.is_closed():
                self.page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        if ok and sys.platform == "darwin":
            _activate_chromium_on_macos()
        return ok

    def _stop(self) -> None:
        for closer in (
            lambda: self.context and self.context.close(),
            lambda: self._browser and self._browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:  # noqa: BLE001 - shutting down; nothing useful to do
                pass
        self.context = self.page = self._browser = self._pw = self._cdp = None
        self._window_id = None
        if self._lock_cm is not None:
            cm, self._lock_cm = self._lock_cm, None
            cm.__exit__(None, None, None)

    def new_page(self) -> Any:
        return self.context.new_page()


def _activate_chromium_on_macos() -> None:
    """Raise the automation browser above other apps (it is "Google Chrome for Testing" / "Chromium")."""
    import subprocess

    for name in ("Google Chrome for Testing", "Chromium"):
        try:
            # "if … is running": never launches a second browser, only raises the one Atlas Apply started
            script = f'if application "{name}" is running then tell application "{name}" to activate'
            done = subprocess.run(["osascript", "-e", script], timeout=5, capture_output=True)
            if done.returncode == 0:
                return
        except Exception:  # noqa: BLE001 - best effort
            continue


# --- evidence ---------------------------------------------------------------------------------


def artifact_dir(application_id: int | str | None) -> Path:
    settings = get_settings()
    path = settings.artifacts_dir / (str(application_id) if application_id is not None else "misc")
    path.mkdir(parents=True, exist_ok=True)
    return path


def relative_to_data(path: Path) -> str:
    data_dir = Path(get_settings().data_dir).resolve()
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(data_dir))
    except ValueError:
        return str(resolved)


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40] or "page"


def capture(page: Any, application_id: int | str | None, label: str, *, frame: Any = None,
            full_page: bool = True) -> dict[str, str | None]:
    """Screenshot + HTML snapshot. Returns ``{"screenshot_path", "html_path"}`` relative to data_dir
    (None for parts that could not be captured, e.g. the page was closed)."""
    folder = artifact_dir(application_id)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")[:-3] + "Z"
    base = folder / f"{stamp}-{_slug(label)}"
    out: dict[str, str | None] = {"screenshot_path": None, "html_path": None}
    try:
        page.screenshot(path=str(base.with_suffix(".png")), full_page=full_page, timeout=20_000)
        out["screenshot_path"] = relative_to_data(base.with_suffix(".png"))
    except Exception as exc:  # noqa: BLE001 - evidence capture is best effort
        log.warning("screenshot failed (%s): %s", label, exc)
    try:
        source = frame if frame is not None else page
        html = source.content()
        base.with_suffix(".html").write_text(html, encoding="utf-8")
        out["html_path"] = relative_to_data(base.with_suffix(".html"))
    except Exception as exc:  # noqa: BLE001
        log.warning("html snapshot failed (%s): %s", label, exc)
    return out


def _guard_navigation(route: Any) -> None:
    from app.core.netguard import blocked_reason

    request = route.request
    if request.is_navigation_request():
        reason = blocked_reason(request.url)
        if reason:
            log.warning("blocked browser navigation to %s: %s", request.url, reason)
            route.abort("blockedbyclient")
            return
    route.fallback()


# --- one-time sign-in helper -----------------------------------------------------------------


def open_for_login(url: str, wait_s: int = 900) -> None:
    """Open a visible browser on the automation profile so the user can sign in to a portal once."""
    if not display_available():
        raise BrowserUnavailable("A display is required to sign in (run this on your desktop)")
    with BrowserSession(headless=False, lock_timeout_s=60) as bs:
        bs.page.goto(url)
        print(f"Sign in at {url} in the browser window, then close the window (timeout {wait_s}s).")
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if bs.page.is_closed() or not bs.context.pages:
                break
            try:
                bs.page.wait_for_timeout(1000)
            except Exception:  # noqa: BLE001 - window closed by the user
                break
    print("Saved. Atlas Apply will reuse this sign-in for automated applications.")


def _main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] in {"login", "open"}:
        open_for_login(argv[1], int(argv[2]) if len(argv) > 2 else 900)
        return 0
    print("usage: python -m app.automation.browser login <url> [wait_seconds]")
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv[1:]))
