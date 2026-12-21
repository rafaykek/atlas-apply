"""Read-only inspection of application forms → ``FormSchema``.

``extract_form(url, method)`` opens the application page, finds the form (main page or an embedded
iframe such as Greenhouse's ``#grnhse_iframe``), and describes every visible question: label, type,
required marker, options (native selects, radio/checkbox groups, React-select comboboxes — opened and
closed with Escape to read their options), file inputs and custom questions. Known fields get a
``standard_key`` (see ``STANDARD_KEYS``). It also flags CAPTCHA integrations and account/sign-in walls.

It never submits: the only interactions are navigation and opening/closing combobox menus.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.automation.adapters import Adapter, detect_from_dom, get_adapter
from app.automation.browser import BrowserSession
from app.automation.pagestate import (
    CAPTCHA_FRAME_RE,
    blocked_page,
    captcha_present,
    collect_state,
    sign_in_wall,
)
from app.automation.schema import STANDARD_KEYS, FormField, FormSchema
from app.core.netguard import blocked_reason

log = logging.getLogger("atlas.forms")

COMBOBOX_OPTION_LIMIT = 300
MAX_COMBOBOX_PROBES = 40

VISIBLE_CONTROLS_JS = r"""
() => {
  const vis = (el) => { const st = getComputedStyle(el); if (st.visibility === 'hidden' || st.display === 'none') return false;
    const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
  return [...document.querySelectorAll('input:not([type=hidden]):not([type=password]), select, textarea, [role=combobox]')]
    .filter(vis).length;
}
"""

EXTRACT_JS = r"""
(cfg) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2;
  };
  const q = (sel, base) => { try { return (base || document).querySelector(sel); } catch (e) { return null; } };
  let root = null;
  for (const s of cfg.formSelectors) {
    const el = q(s);
    if (el && el.querySelector('input, select, textarea, [role=combobox]')) { root = el; break; }
  }
  root = root || document.body;
  const cleanText = (el) => {
    if (!el) return '';
    const c = el.cloneNode(true);
    c.querySelectorAll('select, option, input, textarea, button, script, style, svg, [role=listbox], [class*="menu"]')
      .forEach(n => n.remove());
    return norm(c.textContent);
  };
  const byIds = (ids) => norm((ids || '').split(/\s+/).map(i => cleanText(document.getElementById(i))).join(' '));
  const labelFor = (el) => el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
  const ownLabel = (el) => {
    const l = labelFor(el); if (l) { const t = cleanText(l); if (t) return t; }
    const by = el.getAttribute('aria-labelledby'); if (by) { const t = byIds(by); if (t) return t; }
    const wrap = el.closest('label');
    if (wrap) {
      const inner = [...wrap.querySelectorAll(cfg.labelSelector)].find(l => l !== wrap && !l.contains(el));
      const t = cleanText(inner || wrap); if (t) return t;
    }
    return norm(el.getAttribute('aria-label') || '');
  };
  const containerOf = (el) => el.closest(cfg.containerSelector) || el.parentElement;
  const questionLabel = (container, members) => {
    if (!container) return '';
    if (container.tagName === 'FIELDSET') { const lg = container.querySelector('legend'); if (lg) return cleanText(lg); }
    const grp = container.closest('[role=radiogroup], [role=group]');
    if (grp && grp.getAttribute('aria-labelledby')) { const t = byIds(grp.getAttribute('aria-labelledby')); if (t) return t; }
    for (const l of container.querySelectorAll(cfg.labelSelector)) {
      if (members.some(m => l.contains(m) || (m.id && l.getAttribute('for') === m.id))) continue;
      const t = cleanText(l); if (t) return t;
    }
    return '';
  };
  const lca = (els) => {
    let node = els[0].parentElement;
    while (node && !els.every(e => node.contains(e))) node = node.parentElement;
    return node || document.body;
  };
  const MARK = /(?:\s*(?:[*✱]|\(required\)))+\s*$/i;
  const markedRequired = (container) => {
    if (!container) return false;
    const m = container.querySelector('.required, .asterisk, [class*="required"]');
    return !!(m && /[*✱]|required/i.test(m.textContent || ''));
  };
  // Ashby marks a required question with a class on its title (`_required_f7cvd_91`) and draws the asterisk
  // in CSS, so there is no "*" in the text. Only consulted when the container holds this one question (a
  // wrapper around several fields would lend one field's marker to all of them).
  const REQ_CLASS = /(^|\s)_?required(_|\s|$)/i;
  const titleRequired = (el, container, members) => {
    if (!container || !el.closest(cfg.containerSelector)) return false;
    const group = new Set(members || [el]);
    const own = el.name || el.id;
    const others = [...container.querySelectorAll('input:not([type=hidden]), select, textarea')]
      .filter(x => !group.has(x) && !/recaptcha|captcha/i.test((x.name || '') + ' ' + (x.id || ''))
        && !(own && (x.name || x.id) === own));
    if (others.length) return false;
    const t = container.querySelector(cfg.labelSelector);
    return !!(t && REQ_CLASS.test(t.getAttribute('class') || ''));
  };
  // Buttons that act as answer choices. A <button> without a type attribute inside a <form> is a submit
  // button, so an untyped one only counts when it is in no form (Ashby renders no <form> element).
  const choiceButtons = (box, anyButton) => [...box.querySelectorAll('button, [role=button]')].filter(b =>
    anyButton || b.getAttribute('role') === 'button' || (b.getAttribute('type') || '').toLowerCase() === 'button'
    || (!b.getAttribute('type') && !b.form));
  const describe = (el, container) => {
    const by = el.getAttribute('aria-describedby');
    if (by) {
      const t = norm(by.split(/\s+/).filter(i => !/error/i.test(i)).map(i => cleanText(document.getElementById(i))).join(' '));
      if (t) return t;
    }
    const d = container && q('.description, .help-text, .helper-text:not(.helper-text--error), .application-description, small', container);
    return d ? cleanText(d) || null : null;
  };
  const cssFor = (el) => {
    if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) return '#' + CSS.escape(el.id);
    if (el.name) return `${el.tagName.toLowerCase()}[name="${el.name.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"]`;
    return null;
  };
  const section = (el) => {
    const s = el.closest('[id*="eeo" i], [class*="eeo" i], [class*="demographic" i], [id*="demographic" i], [class*="self-identification" i]');
    return s ? 'eeo' : null;
  };
  const atsQuestionId = (el, container) => {
    const m = /(question_\d+)/.exec(el.id || '') || /(question_\d+)/.exec(el.name || '');
    if (m) return m[1];
    const hid = container && q('input[type=hidden][name$="[question_id]"]', container);
    return hid ? hid.value : null;
  };
  const out = []; const seen = new Set();
  for (const el of root.querySelectorAll('input, select, textarea, [role=combobox]')) {
    const tag = el.tagName.toLowerCase();
    let type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag;
    if (['hidden', 'submit', 'button', 'reset', 'image', 'password'].includes(type)) continue;
    if (/recaptcha|captcha|turnstile/i.test((el.name || '') + ' ' + (el.id || ''))) continue;
    // Greenhouse mirrors each react-select in a hidden `requiredInput` for native validation: not a question
    if (/requiredInput/.test((el.className || '').toString())) continue;
    if (seen.has(el)) continue;
    const container = containerOf(el);
    const isCombo = el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') === 'list'
      || /select__input/.test(el.className || '');
    if (type === 'radio' || type === 'checkbox') {
      const lab = labelFor(el) || el.closest('label');
      // Yes/No style button group backed by an input (Ashby: `.ashby-application-form-input-yesno`, whose
      // option buttons carry no type attribute). Inside an explicit yes/no widget every button is a choice.
      const ynBox = el.closest('[class*="yesno" i]');
      const btnHost = ynBox && choiceButtons(ynBox, true).length >= 2 ? ynBox
        : (!vis(el) && container && choiceButtons(container, false).length >= 2 ? container : null);
      if (btnHost) {
        seen.add(el);
        const buttons = choiceButtons(btnHost, btnHost === ynBox).filter(vis);
        const raw = ownLabel(el) || questionLabel(container, [el]) || questionLabel(btnHost, [el]);
        out.push({control: 'buttons', type: 'radio', name: el.name || null, id: el.id || null, css: null,
          rawLabel: raw, options: buttons.map(b => norm(b.innerText)).filter(Boolean),
          required: el.required || MARK.test(raw) || markedRequired(btnHost) || titleRequired(el, container),
          description: describe(el, container || btnHost), section: section(el),
          atsQuestionId: atsQuestionId(el, container || btnHost)});
        continue;
      }
      if (!vis(el) && !(lab && vis(lab))) continue;
      let members = [el];
      if (el.name) members = [...root.querySelectorAll(`input[type="${type}"][name="${CSS.escape(el.name)}"]`)];
      const fs = el.closest('fieldset, [role=group], [role=radiogroup]');
      if (fs) {
        // Ashby names each checkbox after its option ("Yes", "No"): the same name recurs in other questions,
        // so a group never reaches outside its own fieldset.
        members = members.filter(m => fs.contains(m));
        if (members.length === 1 && type === 'checkbox') {
          const ms = [...fs.querySelectorAll('input[type=checkbox]')]; if (ms.length > 1) members = ms;
        }
      }
      members.forEach(m => seen.add(m));
      if (type === 'radio' || members.length > 1) {
        const groupBox = lca(members).closest(cfg.containerSelector + ', fieldset') || lca(members);
        const raw = questionLabel(groupBox, members);
        // Members named per option can't be addressed by name: use the question's field path (Ashby) instead.
        const perOption = new Set(members.map(m => m.name)).size > 1;
        const pathEl = el.closest('[data-field-path]');
        const path = perOption && pathEl ? pathEl.getAttribute('data-field-path') : null;
        const esc = (v) => v.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
        out.push({control: type === 'radio' ? 'radio-group' : 'checkbox-group', type: type === 'radio' ? 'radio' : 'multiselect',
          name: perOption ? null : (el.name || null), id: path || el.id || null,
          css: path ? `[data-field-path="${esc(path)}"] input[type="${type}"]`
            : (el.name && !perOption ? `input[name="${esc(el.name)}"]` : null),
          rawLabel: raw, options: members.map(m => ownLabel(m) || m.value).filter(Boolean),
          required: members.some(m => m.required || m.getAttribute('aria-required') === 'true') || MARK.test(raw)
            || markedRequired(groupBox) || titleRequired(el, groupBox, members),
          description: describe(el, groupBox), section: section(el), atsQuestionId: atsQuestionId(el, groupBox)});
        continue;
      }
      const raw = ownLabel(el) || questionLabel(container, [el]);
      out.push({control: 'checkbox', type: 'checkbox', name: el.name || null, id: el.id || null, css: cssFor(el),
        rawLabel: raw, options: [], required: el.required || el.getAttribute('aria-required') === 'true' || MARK.test(raw),
        description: describe(el, container), section: section(el), atsQuestionId: atsQuestionId(el, container)});
      continue;
    }
    if (type === 'file') {
      if (!vis(el) && !(container && vis(container))) continue;
    } else if (!vis(el)) continue;
    seen.add(el);
    let raw = ownLabel(el) || questionLabel(container, [el]);
    let control = 'text', ftype = type, options = [], multiple = false;
    if (type === 'file') { control = 'file'; }
    else if (tag === 'select') {
      control = 'native-select'; multiple = el.multiple; ftype = multiple ? 'multiselect' : 'select';
      options = [...el.options].filter(o => o.value !== '' && !/^\s*(select|choose|please select|--)/i.test(o.text)).map(o => norm(o.text));
    } else if (isCombo) {
      control = 'combobox';
      const box = el.closest('[class*="select__container"], [class*="container"]') || container;
      multiple = el.getAttribute('aria-multiselectable') === 'true' || !!(box && /multi/i.test(box.className || ''));
      ftype = multiple ? 'multiselect' : 'select';
    } else if (tag === 'textarea') { control = 'textarea'; ftype = 'textarea'; }
    else if (type === 'date') { control = 'date'; }
    else if (!['text', 'email', 'tel', 'url', 'number', 'search'].includes(type)) { ftype = 'text'; }
    if (ftype === 'search') ftype = 'text';
    if (!raw) raw = norm(el.getAttribute('placeholder') || '');
    out.push({control, type: ftype, name: el.name || null, id: el.id || null, css: cssFor(el), rawLabel: raw, options,
      required: el.required || el.getAttribute('aria-required') === 'true' || MARK.test(raw)
        || (type === 'file' && markedRequired(container)) || titleRequired(el, container),
      description: describe(el, container), section: section(el), atsQuestionId: atsQuestionId(el, container),
      autocomplete: el.getAttribute('autocomplete') || null, accept: el.getAttribute('accept') || null, multiple});
  }
  return out;
}
"""

# --- classification ---------------------------------------------------------------------------------

_REQ_MARK = re.compile(r"(?:\s*(?:[*✱]|\(required\)))+\s*$", re.I)  # "Email *", "First Name * (required)"

# Order matters: legal/eligibility questions before generic location/country rules.
_RULES: list[tuple[str, re.Pattern[str]]] = [
    (k, re.compile(p, re.I))
    for k, p in (
        ("requires_sponsorship", r"sponsor"),
        ("work_authorization", r"authori[sz]ed to work|work authori[sz]ation|right to work|eligible to work|"
                               r"work permit|legally (?:able|allowed|permitted) to work"),
        ("willing_to_relocate", r"relocat"),
        ("salary_expectation", r"salary|compensation expectation|expected (?:pay|compensation)|desired (?:pay|salary)|"
                               r"pay expectation|expected (?:annual )?(?:base|rate)"),
        ("notice_period", r"notice period"),
        ("start_date", r"start date|earliest (?:start|date)|when (?:can|could) you start|available to start"),
        ("years_experience", r"years? of (?:professional |relevant |work |industry )?experience|how many years"),
        ("how_did_you_hear", r"how did you (?:hear|find|learn)|where did you (?:hear|find)|hear about"),
        ("referral", r"\breferr|who referred"),
        ("pronouns", r"pronoun"),
        ("gender", r"\bgender\b|\bsex\b"),
        ("race_ethnicity", r"\brace\b|ethnicit|hispanic|latin[oax]"),
        ("veteran_status", r"veteran"),
        ("disability_status", r"disabilit"),
        ("privacy_consent", r"privacy|consent|gdpr|data (?:processing|protection)|i agree|i have read|terms"),
        ("cover_letter", r"cover[\s_-]*letter"),
        ("resume", r"\b(?:resume|résumé|cv|curriculum vitae)\b|^resume|_resume$"),
        ("preferred_name", r"preferred[\s_-]*(?:first[\s_-]*)?name|nickname"),
        ("first_name", r"\b(?:first|given)[\s_-]*name\b|^first_?name$|^firstname$"),
        ("last_name", r"\b(?:last|family|sur)[\s_-]*name\b|^last_?name$|^lastname$|\bsurname\b"),
        ("full_name", r"^(?:full[\s_-]*|legal[\s_-]*|your[\s_-]*)?name$|\bfull[\s_-]*name\b|_systemfield_name$"),
        ("email", r"\be-?mail\b|_systemfield_email"),
        ("phone", r"\bphone\b|\bmobile\b|\btelephone\b|\bcell\b"),
        ("linkedin", r"linked\s*in"),
        ("github", r"git\s*hub"),
        ("portfolio", r"\bportfolio\b"),
        ("website", r"\bwebsite\b|personal (?:site|url)|\bblog\b|urls\[other\]|^url$"),
        ("current_company", r"current (?:company|employer)|^org$|^company$|organi[sz]ation"),
        ("current_title", r"current (?:job )?title|current (?:role|position)|^(?:job )?title$|headline"),
        ("education_degree", r"\bdegree\b|highest (?:level of )?education"),
        ("education_school", r"\bschool\b|universit|college|institution"),
        ("city", r"\bcity\b"),
        ("country", r"\bcountry\b"),
        ("location", r"\blocation\b|where are you (?:currently )?(?:located|based)|\baddress\b|candidate-location"),
    )
]
# Long free-text questions only map to "question-like" keys (a long essay mentioning "website" is custom).
_QUESTION_KEYS = {
    "requires_sponsorship", "work_authorization", "willing_to_relocate", "salary_expectation", "notice_period",
    "start_date", "years_experience", "how_did_you_hear", "referral", "gender", "race_ethnicity",
    "veteran_status", "disability_status", "privacy_consent", "cover_letter", "pronouns",
}
EEO_KEYS = {"gender", "race_ethnicity", "veteran_status", "disability_status"}
DOCUMENT_KEYS = {"resume", "cover_letter"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:60] or "field"


def standard_key_for(label: str, name: str | None, el_id: str | None, ftype: str,
                     autocomplete: str | None = None) -> str | None:
    auto = {"given-name": "first_name", "family-name": "last_name", "email": "email", "tel": "phone",
            "name": "full_name", "organization": "current_company", "organization-title": "current_title",
            "country-name": "country", "address-level2": "city", "url": "website"}
    if autocomplete and autocomplete.split()[-1] in auto:
        return auto[autocomplete.split()[-1]]
    haystacks = [label or ""]
    for raw in (name, el_id):
        if raw:
            haystacks.append(re.sub(r"[\[\]_]+", " ", raw).strip())
            haystacks.append(raw)
    long_label = len(label or "") > 80
    for key, pattern in _RULES:
        if key not in STANDARD_KEYS:
            continue
        if long_label and key not in _QUESTION_KEYS:
            continue
        if key in DOCUMENT_KEYS and ftype not in ("file", "textarea"):
            continue
        if key == "resume" and ftype == "textarea" and not re.search(r"resume|cv", label or "", re.I):
            continue
        if any(pattern.search(h) for h in haystacks if h):
            return key
    if ftype == "file":
        return "resume" if re.search(r"resume|cv", " ".join(haystacks), re.I) else None
    return None


def classify_field(raw: dict[str, Any]) -> FormField:
    raw_label = (raw.get("rawLabel") or "").strip()
    label = _REQ_MARK.sub("", raw_label).strip() or raw.get("name") or raw.get("id") or "Field"
    ftype = raw.get("type") or "text"
    if ftype not in {"text", "textarea", "email", "tel", "url", "select", "multiselect", "radio", "checkbox", "file",
                     "date", "number"}:
        ftype = "text"
    key = standard_key_for(label, raw.get("name"), raw.get("id"), ftype, raw.get("autocomplete"))
    if raw.get("section") == "eeo" and key not in EEO_KEYS and key not in {"pronouns"}:
        key = key if key in STANDARD_KEYS and key not in DOCUMENT_KEYS else None
    if key in EEO_KEYS or (raw.get("section") == "eeo" and key is None):
        kind = "eeo"
    elif key in DOCUMENT_KEYS and ftype == "file":
        kind = "document"
    elif ftype == "file":
        kind = "document"
    elif key == "privacy_consent" and ftype in ("checkbox", "multiselect", "radio"):
        kind = "consent"
    elif key:
        kind = "standard"
    else:
        kind = "custom"
    ref: dict[str, Any] = {"label": label, "control": raw.get("control")}
    for src, dst in (("name", "name"), ("css", "css"), ("atsQuestionId", "ats_question_id")):
        if raw.get(src):
            ref[dst] = raw[src]
    if raw.get("id") and not ref.get("css"):
        ref["css"] = f"[id=\"{raw['id']}\"]"
    field_id = raw.get("name") or raw.get("id") or _slug(label)
    if raw.get("accept"):
        ref["accept"] = raw["accept"]
    return FormField(
        id=str(field_id),
        label=label,
        type=ftype,  # type: ignore[arg-type]
        required=bool(raw.get("required")),
        options=[o for o in raw.get("options") or [] if o],
        description=raw.get("description") or None,
        kind=kind,  # type: ignore[arg-type]
        standard_key=key,
        field_ref=ref,
    )


# --- scope discovery --------------------------------------------------------------------------------


def _control_count(frame: Any) -> int:
    try:
        return int(frame.evaluate(VISIBLE_CONTROLS_JS))
    except Exception:  # noqa: BLE001
        return 0


def locate_form_frame(page: Any, timeout_s: float = 15.0) -> Any | None:
    """The frame holding the application form (main page or an embedded ATS iframe)."""
    deadline = time.monotonic() + timeout_s
    while True:
        best, best_count = None, 0
        for frame in page.frames:
            try:
                if frame is not page.main_frame and CAPTCHA_FRAME_RE.search(frame.url or ""):
                    continue
            except Exception:  # noqa: BLE001
                continue
            count = _control_count(frame)
            if count > best_count:
                best, best_count = frame, count
        if best is not None and best_count >= 2:
            return best
        if time.monotonic() >= deadline:
            return best if best_count else None
        page.wait_for_timeout(400)


def resolve_adapter(adapter: Adapter, frame: Any) -> Adapter:
    if adapter.name == "generic_form":
        return detect_from_dom(frame) or adapter
    return adapter


def settle(page: Any, timeout_ms: int = 6000) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - long-polling pages never go idle; that's fine
        pass


# Cookie banners: Atlas Apply only ever *declines* optional cookies (reject all / necessary only), never accepts, and only
# in a fixed banner or dialog outside the application form. A banner offering no such choice is left alone.
COOKIE_REJECT_SELECTORS = (
    "#onetrust-reject-all-handler",  # OneTrust
    "#CybotCookiebotDialogBodyButtonDecline",  # Cookiebot
    "#didomi-notice-disagree-button",  # Didomi
    "[data-testid='uc-deny-all-button']",  # Usercentrics
    ".osano-cm-denyAll",  # Osano
    ".cky-btn-reject",  # CookieYes
    "[data-tid='banner-decline']",  # Termly
    ".cmplz-deny",  # Complianz
    ".iubenda-cs-reject-btn",  # iubenda
)
COOKIE_REJECT_TEXT = (r"^(?:reject|decline|deny|refuse)(?: all| optional)?(?: cookies)?$|"
                      r"^(?:only|use only|accept only|allow only|use) (?:strictly )?(?:necessary|essential|required)"
                      r"(?: cookies)?(?: only)?$|^(?:strictly )?(?:necessary|essential) (?:cookies )?only$|"
                      r"^continue without accepting$")
COOKIE_JS = r"""
(cfg) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
    const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2;
  };
  const inForm = (el) => !!el.closest('form, [class*="application-form" i], #application-form, #application_form');
  const overlay = (el) => {
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      const pos = getComputedStyle(n).position;
      if (pos === 'fixed' || pos === 'sticky' || /^(alert)?dialog$/.test(n.getAttribute('role') || '')
          || n.tagName === 'DIALOG') return true;
    }
    return false;
  };
  for (const sel of cfg.selectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (vis(el) && !inForm(el)) { el.click(); return sel; }
    }
  }
  const re = new RegExp(cfg.text, 'i');
  const boxes = document.querySelectorAll('[id*="cookie" i], [class*="cookie" i], [id*="consent" i], ' +
    '[class*="consent" i], [aria-label*="cookie" i], [aria-label*="consent" i], [role=dialog], [role=alertdialog], dialog');
  for (const box of boxes) {
    if (!vis(box) || inForm(box) || !overlay(box)) continue;
    if (!/cookie|consent|tracking/i.test(box.innerText || '')) continue;
    for (const b of box.querySelectorAll('button, [role=button], a, input[type=button]')) {
      const t = norm(b.innerText || b.value || b.getAttribute('aria-label'));
      if (t && vis(b) && re.test(t)) { b.click(); return 'button: ' + t; }
    }
  }
  return null;
}
"""


def decline_cookie_banner(page: Any) -> str | None:
    """Dismiss a cookie banner by declining optional cookies (so it can't cover the form or the submit button).
    Returns what was clicked, or None."""
    try:
        clicked = page.main_frame.evaluate(COOKIE_JS, {"selectors": list(COOKIE_REJECT_SELECTORS),
                                                       "text": COOKIE_REJECT_TEXT})
    except Exception:  # noqa: BLE001 - navigating / detached: nothing to dismiss
        return None
    if clicked:
        log.info("cookie banner: declined optional cookies (%s)", clicked)
        try:
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            pass
    return clicked


def raw_fields(frame: Any, adapter: Adapter) -> list[dict[str, Any]]:
    cfg = {
        "formSelectors": list(adapter.form_selectors) + ["form"],
        "containerSelector": adapter.container_selector,
        "labelSelector": adapter.label_selector,
    }
    return frame.evaluate(EXTRACT_JS, cfg)


def probe_combobox_options(frame: Any, css: str) -> list[str]:
    """Open a combobox, read its options, close it with Escape (nothing is selected)."""
    loc = frame.locator(css).first
    try:
        loc.click(timeout=3000)
        frame.page.wait_for_timeout(350)
        options = frame.locator("[role=option]:visible").all_inner_texts()
    except Exception:  # noqa: BLE001
        options = []
    finally:
        try:
            loc.press("Escape", timeout=1500)
            loc.evaluate("e => e.blur()")
        except Exception:  # noqa: BLE001
            pass
    cleaned: list[str] = []
    for o in options[:COMBOBOX_OPTION_LIMIT]:
        o = " ".join(o.split())
        if o and o not in cleaned and not re.match(r"^(no options|loading)", o, re.I):
            cleaned.append(o)
    return cleaned


def extract_form(url: str, method: str, *, open_comboboxes: bool = True, timeout_s: float = 20.0) -> FormSchema:
    """Inspect the application form at ``url`` (READ-ONLY). ``method`` is the SubmissionMethod."""
    adapter = get_adapter(method, url)
    target = adapter.form_url(url)
    if adapter.automation_blocked:
        return FormSchema(url=target, method=method, fields=[],
                          notes=[f"{adapter.automation_blocked}: Atlas Apply doesn't open its pages; apply via the link"])
    if adapter.requires_account:
        return FormSchema(
            url=target, method=method, fields=[], requires_account=True,
            notes=[f"{adapter.label} requires a candidate account: sign in once "
                   "(python -m app.automation.browser login <url>) and complete it in assisted mode."],
        )
    blocked = blocked_reason(target)
    if blocked:
        return FormSchema(url=target, method=method, fields=[],
                          notes=[f"Atlas Apply won't open this link: {blocked}. Apply via the posting if it is genuine."])
    notes: list[str] = []
    with BrowserSession(lock_timeout_s=300) as bs:
        page = bs.page
        page.goto(target, wait_until="domcontentloaded")
        settle(page)
        block = blocked_page(collect_state(page))
        if block:
            return FormSchema(url=target, method=method, fields=[], notes=[
                f"The portal blocked the automated browser (“{block}”): apply via the link"])
        decline_cookie_banner(page)
        frame = locate_form_frame(page, timeout_s=timeout_s)
        state = collect_state(page)
        has_captcha = captcha_present(state)
        if has_captcha:
            notes.append("CAPTCHA integration detected: submission may require a human step")
        if frame is None or sign_in_wall(state):
            requires_account = sign_in_wall(state)
            notes.append("Sign-in required before the form is available" if requires_account
                         else "No application form found on the page (posting may be closed)")
            return FormSchema(url=target, method=method, fields=[], requires_account=requires_account,
                              has_captcha=has_captcha, notes=notes)
        if frame is not page.main_frame:
            notes.append(f"Form is embedded in an iframe ({frame.url.split('?')[0]})")
        adapter = resolve_adapter(adapter, frame)
        raws = raw_fields(frame, adapter)
        if open_comboboxes:
            probes = 0
            for raw in raws:
                if raw.get("control") == "combobox" and not raw.get("options") and raw.get("css"):
                    if probes >= MAX_COMBOBOX_PROBES:
                        break
                    raw["options"] = probe_combobox_options(frame, raw["css"])
                    probes += 1
    fields: list[FormField] = []
    ids: set[str] = set()
    for raw in raws:
        f = classify_field(raw)
        if f.id in ids:
            f.id = f"{f.id}_{len(ids)}"
        ids.add(f.id)
        fields.append(f)
    accepts_cover = any(f.standard_key == "cover_letter" for f in fields)
    return FormSchema(url=target, method=method if method else adapter.name, fields=fields,
                      accepts_cover_letter=accepts_cover, requires_account=False, has_captcha=has_captcha,
                      notes=notes)
