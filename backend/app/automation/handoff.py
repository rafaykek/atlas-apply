"""Human hand-off for portal checks (CAPTCHA, emailed / texted codes, "verify you're human").

When a portal puts a check in front of the application, Atlas Apply keeps that *same* browser page open and hands it to
the user — it never completes the check itself:

* **Visible window** (this machine): the parked submission window is restored and raised (``BrowserSession.show``)
  and a macOS notification is shown.
* **Paste a code**: for an emailed / texted code the user pastes it in Atlas Apply; Atlas Apply types it into the waiting page
  (one box or eight one-character boxes) and presses the form's submit button.
* **Live view** (Atlas Apply dashboard, any device that reaches Atlas Apply): screenshots of the page are streamed while
  someone is watching, and clicks / keys / scrolls the user makes there are replayed on the page.

The page lives in the worker process; the dashboard talks to it through two tables: ``BrowserHandoff`` (state,
shown in the UI) and ``BrowserHandoffEvent`` (input from the user, consumed in order by the waiting worker).
Frames are JPEG files under ``data_dir/live/`` that the API serves and the worker deletes afterwards.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("atlas.handoff")

VIEWER_ACTIVE_S = 6.0  # the live view counts as open while it fetched a frame this recently
FRAME_INTERVAL_S = 0.4
CODE_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
ALLOWED_KEYS = {"Enter", "Backspace", "Tab", "Escape", "Delete", "Space", "ArrowUp", "ArrowDown", "ArrowLeft",
                "ArrowRight", "PageUp", "PageDown", "Home", "End"}


def _now() -> datetime:
    return datetime.now(UTC)


def mask_email(address: str | None) -> str | None:
    """"jane.doe@gmail.com" -> "ja…e@gmail.com" (enough to recognise the inbox, not to harvest it)."""
    if not address or "@" not in address:
        return None
    local, _, domain = address.strip().strip(".,;:").partition("@")
    shown = local[:2] + "…" + local[-1:] if len(local) > 3 else local[:1] + "…"
    return f"{shown}@{domain}"[:200]


def normalize_code(raw: str) -> str | None:
    """A pasted code without spaces / dashes, or None when it doesn't look like one."""
    code = re.sub(r"[\s\-–—]", "", raw or "")
    return code if CODE_RE.match(code) else None


def mac_notify(title: str, message: str) -> None:
    """A macOS notification with a sound (best effort; silently skipped elsewhere)."""
    if sys.platform != "darwin" or os.environ.get("PYTEST_CURRENT_TEST"):
        return  # never pop a real banner (and sound) from a test run

    def q(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"')[:220]

    script = f'display notification "{q(message)}" with title "Atlas Apply" subtitle "{q(title)}" sound name "Glass"'
    try:
        subprocess.run(["osascript", "-e", script], timeout=5, capture_output=True)
    except Exception as exc:  # noqa: BLE001
        log.debug("mac notification failed: %s", exc)


# --- code entry ------------------------------------------------------------------------------------

CODE_ENTRY_JS = r"""
() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2;
  };
  const labelOf = (el) => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t += ' ' + l.textContent; }
    const by = el.getAttribute('aria-labelledby');
    if (by) t += ' ' + by.split(/\s+/).map(i => (document.getElementById(i) || {}).textContent || '').join(' ');
    return norm(t + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.placeholder || '') + ' ' +
                (el.name || '') + ' ' + (el.id || ''));
  };
  const CODE = /(?:security|verification|one[- ]?time|confirmation|access|auth\w*|login|sms|email)[\s_-]*code|\botp\b|passcode|^code$/i;
  const inputs = [...document.querySelectorAll('input')].filter(vis).filter(el => {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (!['text', 'tel', 'number', 'password'].includes(t)) return false;
    if (el.autocomplete === 'one-time-code' || /^security-input-\d+$/.test(el.id)) return true;
    return CODE.test(labelOf(el));
  });
  if (!inputs.length) return null;
  // eight one-character boxes share a container; a single code field stands alone
  const box = inputs[0].closest('fieldset') || inputs[0].parentElement;
  let group = inputs.filter(i => box.contains(i));
  const segmented = group.length > 1 && group.every(i => i.maxLength === 1);
  if (!segmented) group = [inputs[0]];
  group.forEach((el, i) => el.setAttribute('data-atlas-code', String(i)));
  const context = norm((box.closest('fieldset, form, [role=dialog], main') || box).innerText || '').slice(0, 2000);
  const mail = /(?:sent|emailed)\s+(?:a\s+[\w-]+\s+)?(?:code\s+)?to\s+([^\s,;]+@[^\s,;]+)/i.exec(context);
  const len = /(\d{1,2})[- ](?:character|digit|letter)/i.exec(context);
  return {count: group.length, segmented, length: segmented ? group.length : (len ? parseInt(len[1], 10) : null),
          sentTo: mail ? mail[1].replace(/[.)]+$/, '') : null};
}
"""

CODE_STATE_JS = r"""
() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const boxes = [...document.querySelectorAll('[data-atlas-code]')];
  if (!boxes.length) return {present: false, value: '', error: ''};
  const value = boxes.map(b => b.value || '').join('');
  let error = '';
  for (const b of boxes) {
    const ref = b.getAttribute('aria-errormessage') || b.getAttribute('aria-describedby') || '';
    for (const id of ref.split(/\s+/).filter(Boolean)) {
      const el = document.getElementById(id); if (el && norm(el.textContent)) { error = norm(el.textContent); break; }
    }
    if (!error && b.getAttribute('aria-invalid') === 'true') error = 'The portal marked the code as invalid';
  }
  if (!error) {
    const box = boxes[0].closest('fieldset, form, [role=dialog]') || document.body;
    const alert = [...box.querySelectorAll('[role=alert], .error, [class*="error" i]')].map(e => norm(e.textContent))
      .find(t => t && t.length < 300 && /invalid|incorrect|expired|wrong|try again|doesn.t match|not valid/i.test(t));
    if (alert) error = alert;
  }
  return {present: boxes.some(b => b.isConnected), value, error};
}
"""


@dataclass
class CodeEntry:
    frame: Any
    count: int
    segmented: bool
    length: int | None = None
    sent_to: str | None = None


def find_code_entry(page: Any) -> CodeEntry | None:
    """The visible code field(s) of a verification step, in any frame of the page."""
    frames = [page.main_frame] + [f for f in page.frames if f is not page.main_frame]
    for frame in frames:
        try:
            found = frame.evaluate(CODE_ENTRY_JS)
        except Exception:  # noqa: BLE001 - detached / cross-origin navigation
            continue
        if found:
            return CodeEntry(frame=frame, count=int(found["count"]), segmented=bool(found["segmented"]),
                             length=found.get("length"), sent_to=found.get("sentTo"))
    return None


def code_state(entry: CodeEntry) -> dict[str, Any]:
    try:
        return entry.frame.evaluate(CODE_STATE_JS)
    except Exception:  # noqa: BLE001 - the page moved on (e.g. to the confirmation)
        return {"present": False, "value": "", "error": ""}


def enter_code(entry: CodeEntry, code: str) -> bool:
    """Type the user's code into the waiting field(s). Returns whether the field(s) now hold it."""
    boxes = entry.frame.locator("[data-atlas-code]")
    try:
        if entry.segmented:
            for i in range(boxes.count()):
                boxes.nth(i).fill("")
            boxes.nth(0).click()
            entry.frame.page.keyboard.type(code, delay=40)  # these widgets move focus box to box on each key
            if code_state(entry)["value"].lower() != code.lower()[: boxes.count()]:
                for i, ch in enumerate(code[: boxes.count()]):  # a widget that doesn't advance: one box at a time
                    boxes.nth(i).fill(ch)
        else:
            boxes.nth(0).fill(code)
    except Exception as exc:  # noqa: BLE001
        log.warning("could not type the code: %s", exc)
        return False
    expected = code[: entry.count] if entry.segmented else code
    return code_state(entry)["value"].lower() == expected.lower()


# --- live view input -------------------------------------------------------------------------------


def dispatch_input(page: Any, kind: str, payload: dict[str, Any]) -> None:
    """Replay one input the user made in the live view (coordinates in CSS pixels of the viewport)."""
    if kind == "click":
        page.mouse.click(float(payload["x"]), float(payload["y"]))
    elif kind == "type":
        text = str(payload.get("text") or "")[:500]
        if text:
            page.keyboard.type(text, delay=25)
    elif kind == "key":
        key = str(payload.get("key") or "")
        if key in ALLOWED_KEYS:
            page.keyboard.press(" " if key == "Space" else key)
    elif kind == "scroll":
        page.mouse.move(float(payload.get("x", 640)), float(payload.get("y", 400)))
        page.mouse.wheel(0, max(-3000.0, min(3000.0, float(payload.get("dy", 0)))))


def write_frame(page: Any, path: Path) -> bool:
    """The current viewport as a JPEG, replaced atomically (the API may be reading the previous one)."""
    try:
        data = page.screenshot(type="jpeg", quality=60, scale="css", timeout=5000)
    except Exception as exc:  # noqa: BLE001
        log.debug("live frame failed: %s", exc)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


# --- the channel between the waiting page and the user -------------------------------------------------


@dataclass
class HandoffEvent:
    id: int
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


class HandoffBridge(Protocol):
    id: int | None

    def open(self, *, kind: str, detail: str, window: bool, live: bool, code_length: int | None,
             code_sent_to: str | None, submit_clicked: bool, wait_s: float) -> None: ...
    def events(self) -> list[HandoffEvent]: ...
    def update(self, **fields: Any) -> None: ...
    def viewer_active(self) -> bool: ...
    def frame_path(self) -> Path | None: ...
    def close(self, status: str, outcome: str | None = None) -> None: ...


def frame_file(handoff_id: int) -> Path:
    from app.config import get_settings

    return Path(get_settings().data_dir) / "live" / f"handoff-{handoff_id}.jpg"


class DbHandoffBridge:
    """``HandoffBridge`` backed by the ``browser_handoffs`` / ``browser_handoff_events`` tables."""

    def __init__(self, application_id: int, task_id: int | None = None) -> None:
        self.application_id = application_id
        self.task_id = task_id
        self.id: int | None = None
        self._viewer_checked = 0.0
        self._viewer = False

    def open(self, *, kind: str, detail: str, window: bool, live: bool, code_length: int | None,
             code_sent_to: str | None, submit_clicked: bool, wait_s: float) -> None:
        from sqlalchemy import select

        from app.db import session_scope
        from app.models import BrowserHandoff

        with session_scope() as s:
            for old in s.scalars(select(BrowserHandoff).where(BrowserHandoff.application_id == self.application_id,
                                                              BrowserHandoff.status.in_(("waiting", "checking_code")))):
                old.status, old.resolved_at, old.outcome = "expired", _now(), "superseded by a new hand-off"
            row = BrowserHandoff(application_id=self.application_id, task_id=self.task_id, kind=kind,
                                 detail=detail[:500], window=window, live=live, code_length=code_length,
                                 code_sent_to=code_sent_to, submit_clicked=submit_clicked, status="waiting",
                                 deadline=_now() + timedelta(seconds=wait_s))
            s.add(row)
            s.flush()
            self.id = row.id

    def events(self) -> list[HandoffEvent]:
        from sqlalchemy import select

        from app.db import session_scope
        from app.models import BrowserHandoffEvent

        if self.id is None:
            return []
        out: list[HandoffEvent] = []
        with session_scope() as s:
            rows = s.scalars(select(BrowserHandoffEvent).where(BrowserHandoffEvent.handoff_id == self.id,
                                                               BrowserHandoffEvent.consumed_at.is_(None))
                             .order_by(BrowserHandoffEvent.id).limit(50)).all()
            for row in rows:
                out.append(HandoffEvent(row.id, row.kind, dict(row.payload or {})))
                row.consumed_at = _now()
                if row.kind == "code":  # a one-time code is not kept once used
                    row.payload = {"length": len(str((row.payload or {}).get("code") or ""))}
        return out

    def update(self, **fields: Any) -> None:
        from app.db import session_scope
        from app.models import BrowserHandoff

        if self.id is None:
            return
        with session_scope() as s:
            row = s.get(BrowserHandoff, self.id)
            if row is not None:
                for k, v in fields.items():
                    setattr(row, k, v)

    def viewer_active(self) -> bool:
        from app.db import session_scope
        from app.models import BrowserHandoff

        if self.id is None:
            return False
        if time.monotonic() - self._viewer_checked >= 1.0:
            self._viewer_checked = time.monotonic()
            with session_scope() as s:
                row = s.get(BrowserHandoff, self.id)
                seen = row.viewer_seen_at if row is not None else None
            self._viewer = bool(seen and (_now() - seen).total_seconds() < VIEWER_ACTIVE_S)
        return self._viewer

    def frame_path(self) -> Path | None:
        return frame_file(self.id) if self.id is not None else None

    def close(self, status: str, outcome: str | None = None) -> None:
        self.update(status=status, resolved_at=_now(), outcome=(outcome or "")[:300] or None)
        path = self.frame_path()
        if path is not None:
            for p in (path, path.with_suffix(".tmp")):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
