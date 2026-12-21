"""Reading what an application page is showing: confirmation, CAPTCHA challenge, MFA / email-code step,
inline validation errors, sign-in walls. Pure observation — nothing here clicks or types.

Detection is *differential* where it matters: text that was already on the page before submitting
(``baseline``) never counts as a confirmation or an error, so a FAQ that says "thank you for applying"
cannot produce a false "submitted".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# --- JavaScript --------------------------------------------------------------------------------

STATE_JS = r"""
() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };
  const labelOf = (el) => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return norm(l.textContent); }
    const by = el.getAttribute('aria-labelledby');
    if (by) return norm(by.split(/\s+/).map(i => (document.getElementById(i) || {}).textContent || '').join(' '));
    const wrap = el.closest('label'); if (wrap) return norm(wrap.textContent);
    return norm(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || el.id || '');
  };
  const iframes = [...document.querySelectorAll('iframe')].map(f => {
    const r = f.getBoundingClientRect();
    return {src: f.src || '', title: f.title || '', visible: vis(f), w: Math.round(r.width), h: Math.round(r.height)};
  });
  const scripts = [...document.querySelectorAll('script[src]')].map(s => s.src)
    .filter(s => /captcha|turnstile|challenge-platform/i.test(s));
  const widgets = [...document.querySelectorAll('.g-recaptcha, .h-captcha, #h-captcha, .cf-turnstile, [data-sitekey]')]
    .map(el => ({size: el.getAttribute('data-size') || '', visible: vis(el)}));
  const errors = [];
  const errSel = '[aria-invalid="true"], .error, .errors, .field-error, .error-message, .error-text, ' +
    '.invalid-feedback, .helper-text--error, [role="alert"], .application-error, .validation-error, ' +
    '.form-error, .ashby-application-form-field-error, [data-ui="error"]';
  for (const el of document.querySelectorAll(errSel)) {
    if (!vis(el)) continue;
    if (el.matches('[aria-invalid="true"]')) { errors.push({kind: 'invalid', label: labelOf(el), text: el.validationMessage || ''}); continue; }
    if (el.querySelector('[aria-invalid="true"]')) continue;
    const t = norm(el.innerText);
    if (t && t.length < 300) errors.push({kind: 'message', label: '', text: t});
  }
  const otp = [...document.querySelectorAll('input[autocomplete="one-time-code"]')].some(vis);
  const password = [...document.querySelectorAll('input[type="password"]')].some(vis);
  const fields = [...document.querySelectorAll('input:not([type=hidden]):not([type=password]), select, textarea')].filter(vis).length;
  const text = document.body ? document.body.innerText : '';
  return {url: location.href, title: document.title || '', text: text.slice(0, 40000), iframes, scripts,
          widgets, errors: errors.slice(0, 40), otp, password, fields};
}
"""

CAPTCHA_FRAME_RE = re.compile(
    r"recaptcha|hcaptcha|challenges\.cloudflare\.com|turnstile|arkoselabs|funcaptcha|captcha-delivery\.com", re.I)

# --- patterns -------------------------------------------------------------------------------------

CONFIRMATION_TEXT = [
    re.compile(p, re.I)
    for p in (
        r"thank(?:s| you) for (?:applying|your application|submitting your application)",
        r"application (?:has been |was )?(?:successfully )?(?:submitted|received|sent)\b",
        r"(?:we(?:'|’)ve|we have|we) (?:successfully )?received your application",
        r"your application (?:has been|was|is) (?:successfully )?(?:received|submitted|sent|complete)",
        r"successfully (?:submitted|applied)",
        r"you(?:'|’)ve (?:successfully )?applied",
        r"you have (?:successfully )?applied",
    )
]
CONFIRMATION_URL = re.compile(
    r"/(?:confirmation|confirm|thank[-_]?you|thanks|submitted|success|application[-_]?(?:complete|submitted))\b"
    r"|[?&](?:submitted|success|applied)=(?:1|true)",
    re.I,
)
MFA_TEXT = [
    re.compile(p, re.I)
    for p in (
        r"(?:verification|security|confirmation|one[- ]time|access|authentication) code",
        r"enter the (?:\d+[- ]\w+ )?code",
        r"two[- ]factor|2-step verification|\b2fa\b|authenticator app",
        r"verify your (?:email|identity|account)",
        r"confirm your email(?: address)?",
        r"we(?:'|’)ve sent (?:you )?(?:a|an) (?:code|email|link)",
    )
]
PENDING_VERIFICATION = re.compile(
    r"(?:verify|confirm)[^.]{0,80}(?:to (?:complete|finish|submit)|before (?:we|your application))", re.I
)
CAPTCHA_TEXT = re.compile(
    r"verify (?:that )?you(?:'|’)?re (?:a )?human|verify (?:that )?you are (?:a )?human|i(?:'|’)?m not a robot|"
    r"(?:complete|solve) the (?:captcha|security check|challenge)|captcha (?:is )?(?:required|invalid|failed)|"
    r"are you a robot|checking (?:if the site connection is secure|your browser)",
    re.I,
)
ERROR_WORDS = re.compile(
    r"required|invalid|error|please|must|can(?:'|’)?t be blank|cannot be blank|is not valid|isn(?:'|’)t valid|"
    r"failed|try again|too (?:long|short)|enter a valid|not allowed|exceeds",
    re.I,
)
# Bot-protection block pages (SmartRecruiters, Cloudflare, Akamai, Imperva, DataDome, PerimeterX). Atlas Apply never
# tries to get past one; the user applies themselves.
BLOCKED_TEXT = re.compile(
    r"access (?:is )?temporarily restricted|sorry, you have been blocked|you(?:'|’)ve been blocked|"
    r"you have been blocked|unusual (?:activity|traffic) from your (?:device|computer|network)|"
    r"automated \(bot\) activity|access to this page has been denied|request unsuccessful\. incapsula|"
    r"pardon our interruption|you don(?:'|’)t have permission to access .{0,80} on this server|"
    r"please enable js and disable any ad blocker|attention required! \| cloudflare|\berror 1020\b",
    re.I,
)
SIGN_IN_TEXT = re.compile(r"\b(?:sign in|log in|login|create (?:an )?account|forgot (?:your )?password)\b", re.I)
SIGN_IN_URL = re.compile(r"/(?:login|signin|sign-in|log-in|auth(?:enticate)?)(?:[/?#]|$)", re.I)


@dataclass
class PageState:
    url: str = ""
    title: str = ""
    text: str = ""
    iframes: list[dict[str, Any]] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    widgets: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    otp: bool = False
    password: bool = False
    fields: int = 0
    frames: list[tuple[Any, str]] = field(default_factory=list)  # (frame, text) for locating evidence

    def error_messages(self) -> list[str]:
        out: list[str] = []
        for e in self.errors:
            if e.get("kind") == "invalid":
                msg = f"{e.get('label') or 'field'}: {e.get('text') or 'invalid value'}"
            else:
                msg = e.get("text") or ""
                if not ERROR_WORDS.search(msg):
                    continue
            msg = " ".join(msg.split())[:300]
            if msg and msg not in out:
                out.append(msg)
        return out


def collect_state(page: Any) -> PageState:
    """Merge the observable state of the page and its frames (CAPTCHA provider frames excluded from
    text). Robust to navigation in progress: unreadable frames are skipped."""
    state = PageState()
    try:
        state.url = page.url
    except Exception:  # noqa: BLE001
        pass
    texts: list[str] = []
    for frame in list(page.frames):
        try:
            furl = frame.url or ""
        except Exception:  # noqa: BLE001
            continue
        if frame is not page.main_frame and CAPTCHA_FRAME_RE.search(furl):
            continue
        try:
            data = frame.evaluate(STATE_JS)
        except Exception:  # noqa: BLE001 - frame detached / navigating
            continue
        if frame is page.main_frame:
            state.url, state.title = data["url"], data["title"]
        texts.append(data["text"])
        state.frames.append((frame, data["text"]))
        state.iframes += data["iframes"]
        state.scripts += data["scripts"]
        state.widgets += data["widgets"]
        state.errors += data["errors"]
        state.otp = state.otp or data["otp"]
        state.password = state.password or data["password"]
        state.fields += data["fields"]
    state.text = "\n".join(texts)
    return state


# --- classification --------------------------------------------------------------------------------


def _new_lines(text: str, baseline: str) -> str:
    seen = {" ".join(line.split()).lower() for line in baseline.splitlines() if line.strip()}
    keep = [line for line in text.splitlines() if line.strip() and " ".join(line.split()).lower() not in seen]
    return "\n".join(keep)


def find_confirmation(state: PageState, baseline: PageState | None) -> tuple[str, str] | None:
    """(matched description, snippet) when the page now shows a submission confirmation."""
    fresh = _new_lines(state.text, baseline.text) if baseline else state.text
    for pattern in CONFIRMATION_TEXT:
        m = pattern.search(fresh)
        if m:
            start = max(0, m.start() - 160)
            snippet = " ".join(fresh[start : m.end() + 240].split())
            return f"text:{m.group(0).lower()}", snippet
    url_changed = baseline is None or state.url.split("#")[0] != baseline.url.split("#")[0]
    if url_changed and CONFIRMATION_URL.search(state.url or ""):
        snippet = " ".join(fresh.split())[:400]
        return f"url:{CONFIRMATION_URL.search(state.url).group(0)}", snippet  # type: ignore[union-attr]
    return None


def interactive_captcha(state: PageState) -> str | None:
    """A visible CAPTCHA widget/challenge that only a human may solve (Atlas Apply never attempts it)."""
    for f in state.iframes:
        if not f.get("visible"):
            continue
        src = (f.get("src") or "").lower()
        title = (f.get("title") or "").lower()
        if "recaptcha" in src or "recaptcha" in title:
            if "bframe" in src or "challenge" in title:
                return "reCAPTCHA challenge"
            if "anchor" in src and "size=invisible" not in src:
                return "reCAPTCHA checkbox"
        if "hcaptcha" in src or "hcaptcha" in title:
            if "frame=challenge" in src or "challenge" in title:
                return "hCaptcha challenge"
            if "frame=checkbox" in src and "invisible" not in src:
                return "hCaptcha checkbox"
        if "challenges.cloudflare.com" in src or "turnstile" in src:
            return "Cloudflare Turnstile"
        if "arkoselabs" in src or "funcaptcha" in src:
            return "Arkose challenge"
        if "captcha-delivery.com" in src:
            return "DataDome challenge"
    return None


def captcha_present(state: PageState) -> bool:
    """Any CAPTCHA integration on the page (including invisible ones that may challenge on submit)."""
    return bool(
        state.scripts
        or state.widgets
        or any(CAPTCHA_FRAME_RE.search((f.get("src") or "") + " " + (f.get("title") or "")) for f in state.iframes)
    )


def captcha_challenge(state: PageState, baseline: PageState | None) -> str | None:
    found = interactive_captcha(state)
    if found:
        return found
    fresh = _new_lines(state.text, baseline.text) if baseline else state.text
    m = CAPTCHA_TEXT.search(fresh)
    if m:
        return f"CAPTCHA ({m.group(0)})"
    for msg in state.error_messages():
        if "captcha" in msg.lower():
            return f"CAPTCHA ({msg[:80]})"
    return None


def verification_step(state: PageState, baseline: PageState | None) -> str | None:
    if state.otp:
        return "one-time code requested"
    fresh = _new_lines(state.text, baseline.text) if baseline else state.text
    for pattern in MFA_TEXT:
        m = pattern.search(fresh)
        if m:
            return m.group(0)
    return None


def new_errors(state: PageState, baseline: PageState | None) -> list[str]:
    before = set(baseline.error_messages()) if baseline else set()
    return [e for e in state.error_messages() if e not in before]


def blocked_page(state: PageState, baseline: PageState | None = None) -> str | None:
    """The page is a bot-protection block page (a short page with no form that says so)."""
    if state.fields > 3:
        return None
    fresh = _new_lines(state.text, baseline.text) if baseline else state.text
    m = BLOCKED_TEXT.search(state.title or "") or BLOCKED_TEXT.search(fresh[:5000])
    return " ".join(m.group(0).split()) if m else None


def sign_in_wall(state: PageState) -> bool:
    if state.password and SIGN_IN_TEXT.search(state.text) and state.fields <= 5:
        return True
    return bool(SIGN_IN_URL.search(state.url or "")) and state.password


@dataclass
class Outcome:
    kind: str  # confirmed | captcha | verification | blocked | errors | uncertain | closed
    detail: str = ""
    snippet: str = ""
    errors: list[str] = field(default_factory=list)
    frame: Any = None


def classify(state: PageState, baseline: PageState | None) -> Outcome | None:
    """Decide what the page shows after a submit attempt (None = nothing conclusive yet)."""
    verification = verification_step(state, baseline)
    confirmation = find_confirmation(state, baseline)
    if confirmation:
        fresh = _new_lines(state.text, baseline.text) if baseline else state.text
        if state.otp or PENDING_VERIFICATION.search(fresh):
            return Outcome("verification", verification or "verification required to complete the application")
        frame = next((f for f, t in state.frames if confirmation[1][:60] and confirmation[1][:60] in " ".join(t.split())),
                     None)
        return Outcome("confirmed", confirmation[0], confirmation[1], frame=frame)
    if verification:
        return Outcome("verification", verification)
    captcha = captcha_challenge(state, baseline)
    if captcha:
        return Outcome("captcha", captcha)
    blocked = blocked_page(state, baseline)
    if blocked:
        return Outcome("blocked", blocked)
    errors = new_errors(state, baseline)
    if errors:
        return Outcome("errors", "; ".join(errors[:5]), errors=errors)
    return None
