"""Fills an application form from ``PreparedAnswer``s (text, textarea, native select, React-select /
combobox, radio groups, checkboxes, Yes/No button groups, dates, file uploads) and verifies the result.

Locating a field (first hit wins): ``field_ref.css`` → ``name`` → ``ats_question_id`` → ``xpath`` →
answer id → accessible label (exact, then "label + required marker") → ``aria-label`` → a question
container whose text matches the label. Answers are matched to options exactly first, then by prefix /
containment, then by a conservative fuzzy match — fuzzy matching is disabled for ``sensitive`` answers
(legal / EEO / salary), which instead become errors for a human to resolve.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.automation.schema import PreparedAnswer

log = logging.getLogger("atlas.filler")

TRUTHY = {"yes", "y", "true", "1", "on", "checked", "agree", "i agree", "accept", "i accept", "confirmed"}
FALSY = {"no", "n", "false", "0", "off", "unchecked", "decline", "disagree"}
# What may follow a question's text on the page: "Email *", "First Name * (required)", "Phone (optional)"
LABEL_MARKS = r"(?:\s*(?:[*✱]|\((?:required|optional)\)))*"

INFO_JS = r"""
(e) => ({tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(),
  role: e.getAttribute('role'), multiple: !!e.multiple, auto: e.getAttribute('aria-autocomplete'),
  cls: (e.className && e.className.toString()) || '', editable: !!e.isContentEditable,
  name: e.getAttribute('name'), hiddenInput: e.type === 'hidden' || getComputedStyle(e).display === 'none'})
"""

OPTION_LABEL_JS = r"""
(e) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) return norm(l.textContent); }
  const w = e.closest('label'); if (w) return norm(w.textContent);
  const al = e.getAttribute('aria-label'); if (al) return norm(al);
  const sib = e.nextElementSibling; if (sib && sib.tagName !== 'INPUT') return norm(sib.textContent);
  return norm(e.value);
}
"""

COMBO_VALUE_JS = r"""
(e) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const VALUE_SEL = '[class*="single-value"], [class*="singleValue"], [class*="multi-value"], [class*="multiValue"], [class*="placeholder"], [data-selected-value], input[type=hidden]';
  let box = e.parentElement;
  for (let i = 0; box && i < 8 && !box.querySelector(VALUE_SEL); i++) box = box.parentElement;
  const parts = [];
  if (box) {
    box.querySelectorAll('[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"], [class*="multiValue"], [class*="selected-value"], [data-selected-value]')
      .forEach(n => parts.push(norm(n.textContent)));
    box.querySelectorAll('input[type=hidden]').forEach(n => { if (n.value) parts.push(norm(n.value)); });
  }
  if (e.value) parts.push(norm(e.value));
  return parts.filter(Boolean).join(' | ');
}
"""

REQUIRED_SCAN_JS = r"""
(rootSel) => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => { if (!el || !el.isConnected) return false; const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return false; const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2; };
  let root = null;
  for (const s of rootSel) { try { const el = document.querySelector(s); if (el && el.querySelector('input,select,textarea')) { root = el; break; } } catch (e) {} }
  root = root || document.body;
  const labelOf = (el) => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return norm(l.textContent); }
    const by = el.getAttribute('aria-labelledby');
    if (by) return norm(by.split(/\s+/).map(i => (document.getElementById(i) || {}).textContent || '').join(' '));
    const box = el.closest('fieldset, .application-question, .ashby-application-form-field-entry, .field, label');
    if (box) { const l = box.querySelector('legend, .application-label, label, .label'); if (l) return norm(l.textContent); }
    return el.getAttribute('aria-label') || el.name || el.id || 'field';
  };
  const missing = []; const groups = new Set();
  // Ashby puts no `required` attribute on Yes/No groups or the location combobox: the question title carries
  // a `_required_…` class instead (the asterisk is drawn in CSS).
  const REQ_CLASS = /(^|\s)_?required(_|\s|$)/i;
  const titleRequired = (el) => {
    const box = el.closest('.ashby-application-form-field-entry, fieldset[class*="ashby-application-form-input"]');
    const t = box && box.querySelector('.ashby-application-form-question-title, label, legend');
    return !!(t && REQ_CLASS.test(t.getAttribute('class') || ''));
  };
  const comboFilled = (el) => {
    const VALUE_SEL = '[class*="single-value"], [class*="singleValue"], [class*="multi-value"], [class*="multiValue"], [class*="placeholder"], [data-selected-value], input[type=hidden]';
    let box = el.parentElement;
    for (let i = 0; box && i < 8 && !box.querySelector(VALUE_SEL); i++) box = box.parentElement;
    if (el.value) return true;
    if (!box) return false;
    if ([...box.querySelectorAll('[class*="single-value"], [class*="singleValue"], [class*="multi-value"], [class*="multiValue"], [data-selected-value]')].some(n => norm(n.textContent))) return true;
    return [...box.querySelectorAll('input[type=hidden]')].some(n => n.value);
  };
  for (const el of root.querySelectorAll('input, select, textarea, [role=combobox]')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) continue;
    // React-select's validation mirror (Greenhouse): unlabelled; the combobox itself is checked below.
    if (/requiredInput/.test((el.className || '').toString())) continue;
    const req = el.required || el.getAttribute('aria-required') === 'true' || titleRequired(el);
    if (!req) continue;
    if (type === 'radio' || type === 'checkbox') {
      // An Ashby choice group is one question even though each checkbox is named after its option.
      const ashbyGroup = el.closest('fieldset.ashby-application-form-input-checkbox-group, fieldset.ashby-application-form-input-radio-group');
      const key = ashbyGroup || (type + ':' + (el.name || labelOf(el)));
      if (groups.has(key)) continue; groups.add(key);
      const members = ashbyGroup ? [...ashbyGroup.querySelectorAll(`input[type=${type}]`)]
        : el.name ? [...root.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)] : [el];
      if (!members.some(m => m.checked)) {
        const box = el.closest('fieldset, .application-question, .ashby-application-form-field-entry');
        const pressed = box && box.querySelector('[aria-pressed="true"], button[class*="active" i], button[class*="selected" i]');
        const title = ashbyGroup && ashbyGroup.querySelector('.ashby-application-form-question-title, legend');
        if (!pressed) missing.push(norm(title ? title.textContent : labelOf(el)));
      }
      continue;
    }
    if (type === 'file') {
      const box = el.closest('.file-upload, .application-question, .ashby-application-form-field-entry, .field, div');
      const shown = box && /\.(pdf|docx?|txt|rtf|odt)\b/i.test(box.innerText || '');
      if (!(el.files && el.files.length) && !shown) missing.push(norm(labelOf(el)));
      continue;
    }
    if (!vis(el)) continue;
    if (el.getAttribute('role') === 'combobox' || /select__input/.test(el.className || '')) {
      if (!comboFilled(el)) missing.push(norm(labelOf(el)));
      continue;
    }
    if (!norm(el.value)) missing.push(norm(labelOf(el)));
  }
  const invalid = [];
  const form = root.tagName === 'FORM' ? root : root.querySelector('form');
  if (form) for (const el of form.querySelectorAll('input, select, textarea')) {
    if (el.type === 'hidden' || el.disabled) continue;
    if (/requiredInput/.test((el.className || '').toString())) continue;  // its combobox is checked above
    if (!el.checkValidity()) invalid.push(norm(labelOf(el)) + ': ' + (el.validationMessage || 'invalid'));
  }
  return {missing: [...new Set(missing)].map(s => s.replace(/(?:\s*(?:[*✱]|\(required\)))+\s*$/i, '')), invalid: [...new Set(invalid)]};
}
"""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9+]+", " ", (text or "").lower()).strip()


def selection_shown(chosen: str, shown: str) -> bool:
    """Whether a combobox now shows the option just picked. Some widgets show a short form of it: Greenhouse's
    phone country picker shows a flag and "+92" for "Pakistan +92". A shown value counts when it appears in the
    option as whole words ("+92" in "Pakistan +92", but not "No" inside "None of the above")."""
    want = _norm(chosen)
    if want and want in _norm(shown):
        return True
    for part in (shown or "").split(" | "):
        got = _norm(part)
        if got and re.search(rf"(?:^|\s){re.escape(got)}(?:$|\s)", want):
            return True
    return False


def match_option(answer: str, options: list[str], *, allow_fuzzy: bool = True) -> int | None:
    """Index of the option that best represents ``answer`` (None if not confident)."""
    if not options:
        return None
    a = _norm(answer)
    normed = [_norm(o) for o in options]
    for i, o in enumerate(normed):
        if o == a:
            return i
    synonyms = {"true": "yes", "false": "no", "y": "yes", "n": "no", "1": "yes", "0": "no"}
    if a in synonyms:
        for i, o in enumerate(normed):
            if o == synonyms[a]:
                return i
        a = synonyms[a]
    if a:
        prefixed = [i for i, o in enumerate(normed) if o.startswith(a + " ") or o.startswith(a)]
        if prefixed:
            return min(prefixed, key=lambda i: len(normed[i]))
        contained = [i for i, o in enumerate(normed) if o and (o in a or a in o) and min(len(o), len(a)) >= 3]
        if len(contained) == 1:
            return contained[0]
    if allow_fuzzy and a:
        from rapidfuzz import fuzz, process

        best = process.extractOne(a, normed, scorer=fuzz.WRatio, score_cutoff=90)
        if best is not None:
            return int(best[2])
    return None


def _values(answer: Any) -> list[str]:
    if answer is None:
        return []
    if isinstance(answer, list):
        return [str(a).strip() for a in answer if str(a).strip()]
    text = str(answer).strip()
    return [text] if text else []


def _as_iso_date(value: str) -> str:
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        from dateutil import parser

        return parser.parse(value).date().isoformat()


@dataclass
class FieldOutcome:
    id: str
    label: str
    status: str  # filled | skipped | not_found | error
    detail: str = ""
    required: bool = False


@dataclass
class FillReport:
    outcomes: list[FieldOutcome] = field(default_factory=list)
    uploaded: list[str] = field(default_factory=list)  # file names
    missing_required: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[str]:
        out = [f"{o.label}: {o.detail or o.status}" for o in self.outcomes
               if o.status in ("error", "not_found") and (o.required or o.status == "error")]
        out += [f"Required field not filled: {m}" for m in self.missing_required]
        missing = {m.lower() for m in self.missing_required}
        out += [f"Invalid value — {m}" for m in self.invalid if m.split(":")[0].strip(" *✱").lower() not in missing]
        return out

    def summary(self) -> list[dict[str, Any]]:
        return [{"id": o.id, "label": o.label, "status": o.status, "detail": o.detail} for o in self.outcomes]


class FormFiller:
    def __init__(self, frame: Any, *, form_selectors: tuple[str, ...] = ("form",), files: dict[str, Path] | None = None,
                 cover_letter_text: str | None = None, timeout_ms: int = 6000) -> None:
        self.frame = frame
        self.page = frame.page
        self.form_selectors = form_selectors
        self.files = files or {}  # {"resume": Path, "cover_letter": Path}
        self.cover_letter_text = cover_letter_text
        self.timeout_ms = timeout_ms
        self.report = FillReport()
        self._used_files: set[str] = set()

    # -- locating ------------------------------------------------------------------------------
    @staticmethod
    def _attr(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')

    def locate(self, ans: PreparedAnswer) -> Any | None:
        ref = ans.field_ref or {}
        f = self.frame
        cands: list[Any] = []
        if ref.get("css"):
            cands.append(f.locator(str(ref["css"])))
        if ref.get("name"):
            cands.append(f.locator(f'[name="{self._attr(str(ref["name"]))}"]'))
        qid = ref.get("ats_question_id")
        if qid:
            q = self._attr(str(qid))
            cands += [f.locator(f'[id="{q}"]'), f.locator(f'[name="{q}"]'), f.locator(f'[name*="[{q}]"]')]
        if ref.get("xpath"):
            cands.append(f.locator(f"xpath={ref['xpath']}"))
        if ans.id:
            a = self._attr(ans.id)
            cands += [f.locator(f'[id="{a}"]'), f.locator(f'[name="{a}"]')]
        label = str(ref.get("label") or ans.label or "").strip()
        if label:
            cands += [
                f.get_by_label(label, exact=True),
                f.get_by_label(re.compile(rf"^\s*{re.escape(label)}{LABEL_MARKS}\s*$", re.I)),
                f.locator(f'[aria-label="{self._attr(label)}"]'),
            ]
        for loc in cands:
            try:
                if loc.count() > 0:
                    return loc
            except Exception:  # noqa: BLE001 - invalid selector from a stale ref
                continue
        if label:
            return self._container_by_text(label)
        return None

    def _container_by_text(self, label: str) -> Any | None:
        pattern = re.compile(rf"^\s*{re.escape(label)}{LABEL_MARKS}\s*$", re.I)
        for sel in ("fieldset", ".application-question", ".ashby-application-form-field-entry", ".field",
                    "[role=radiogroup]", "[role=group]", "div"):
            loc = self.frame.locator(sel).filter(
                has=self.frame.locator("legend, label, .application-label, .label, span, p, div").filter(has_text=pattern)
            )
            try:
                n = loc.count()
            except Exception:  # noqa: BLE001
                continue
            if n:
                return loc.last if sel == "div" else loc.first
        return None

    # -- filling ---------------------------------------------------------------------------------
    def fill_all(self, answers: list[PreparedAnswer]) -> FillReport:
        # Documents first: some ATS (Lever) parse the uploaded CV and pre-fill fields we then overwrite.
        ordered = sorted(answers, key=lambda a: 0 if (a.type == "file" or a.kind == "document") else 1)
        for ans in ordered:
            outcome = self._fill_safely(ans)
            self.report.outcomes.append(outcome)
            if ans.type == "file":
                self.page.wait_for_timeout(300)
        self.ensure_documents()
        return self.report

    def _fill_safely(self, ans: PreparedAnswer) -> FieldOutcome:
        out = FieldOutcome(id=ans.id, label=ans.label, status="filled", required=ans.required)
        try:
            detail = self.fill_one(ans)
            if detail == "skipped":
                out.status = "skipped"
            elif detail:
                out.status, out.detail = "error", detail
        except _NotFound as exc:
            out.status, out.detail = "not_found", str(exc)
        except Exception as exc:  # noqa: BLE001 - one bad field must not abort the whole form
            log.warning("filling %r failed: %s", ans.label, exc)
            out.status, out.detail = "error", f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
        return out

    def _file_for(self, ans: PreparedAnswer) -> Path | None:
        text = f"{ans.standard_key or ''} {ans.label} {ans.id}".lower()
        answer = str(ans.answer or "")
        if answer and Path(answer).name and Path(answer).suffix.lower() in (".pdf", ".docx", ".doc", ".txt"):
            for p in self.files.values():
                if p.name == Path(answer).name:
                    return p
        if ans.standard_key == "cover_letter" or "cover" in text:
            return self.files.get("cover_letter")
        if ans.standard_key == "resume" or re.search(r"resume|cv|curriculum", text):
            return self.files.get("resume")
        return None

    def fill_one(self, ans: PreparedAnswer) -> str | None:
        """Fill one field. Returns None on success, "skipped", or an error description."""
        values = _values(ans.answer)
        if ans.type == "file":
            path = self._file_for(ans)
            if path is None:
                return "no document available for this upload" if ans.required else "skipped"
            loc = self.locate(ans)
            if loc is None:
                raise _NotFound("upload field not found")
            return self._upload(loc, path)
        if ans.standard_key == "cover_letter" and not values and self.cover_letter_text:
            values = [self.cover_letter_text]
        if not values:
            return "no answer prepared" if ans.required else "skipped"
        loc = self.locate(ans)
        if loc is None:
            raise _NotFound("field not found on the page")
        first = loc.first
        info = first.evaluate(INFO_JS)
        tag, typ = info["tag"], info["type"]
        control = (ans.field_ref or {}).get("control")
        if tag == "select":
            return self._select_native(first, values, ans)
        if typ == "file":
            path = self._file_for(ans)
            return self._upload(loc, path) if path else "no document available for this upload"
        if typ == "radio":
            return self._radio(loc, first, values[0], ans)
        if typ == "checkbox":
            if control == "buttons" or (info["hiddenInput"] and self._button_host(first) is not None):
                return self._buttons(self._button_host(first), values[0], ans)
            if control == "checkbox-group" and loc.count() > 1:  # located by its own container (Ashby field path)
                return self._checkbox_group(loc, values, ans)
            name = info.get("name")
            group = self.frame.locator(f'input[type=checkbox][name="{self._attr(name)}"]') if name else loc
            if group.count() > 1 or ans.type == "multiselect":
                return self._checkbox_group(group, values, ans)
            return self._checkbox(first, values[0])
        if info["role"] == "combobox" or info["auto"] == "list" or "select__input" in info["cls"]:
            return self._combobox(first, values, ans)
        if tag in ("input", "textarea") or info["editable"]:
            return self._text(first, values, ans, typ)
        return self._container(first, values, ans)

    # -- control handlers ------------------------------------------------------------------------
    def _text(self, el: Any, values: list[str], ans: PreparedAnswer, typ: str) -> str | None:
        value = ", ".join(values) if len(values) > 1 else values[0]
        if typ == "date":
            try:
                value = _as_iso_date(value)
            except (ValueError, OverflowError):
                return f"could not read {value!r} as a date"
        el.fill(value, timeout=self.timeout_ms)
        try:
            el.evaluate("e => e.blur()")
        except Exception:  # noqa: BLE001
            pass
        current = el.input_value() if not el.evaluate("e => e.isContentEditable") else el.inner_text()
        if " ".join(current.split()) != " ".join(value.split()):
            return f"value did not stick (field shows {current[:60]!r})"
        return None

    def _select_native(self, el: Any, values: list[str], ans: PreparedAnswer) -> str | None:
        options = el.evaluate("e => [...e.options].map(o => ({value: o.value, text: o.text.trim(), disabled: o.disabled}))")
        usable = [o for o in options if o["value"] != "" and not o["disabled"]]
        chosen: list[str] = []
        for v in values:
            idx = match_option(v, [o["text"] for o in usable], allow_fuzzy=not ans.sensitive)
            if idx is None:
                idx = match_option(v, [o["value"] for o in usable], allow_fuzzy=False)
            if idx is None:
                return f"no option matches {v!r} (options: {', '.join(o['text'] for o in usable[:12])})"
            chosen.append(usable[idx]["value"])
        el.select_option(value=chosen if len(chosen) > 1 else chosen[0], timeout=self.timeout_ms)
        return None

    def _option_labels(self, loc: Any) -> list[str]:
        return [loc.nth(i).evaluate(OPTION_LABEL_JS) for i in range(loc.count())]

    def _click_choice(self, el: Any) -> None:
        try:
            el.check(timeout=2500)
            return
        except Exception:  # noqa: BLE001 - visually hidden custom radio/checkbox: click its label
            pass
        el_id = el.get_attribute("id")
        label = self.frame.locator(f'label[for="{self._attr(el_id)}"]') if el_id else None
        if label is not None and label.count():
            label.first.click(timeout=2500)
        else:
            el.check(force=True, timeout=2500)

    def _radio(self, loc: Any, first: Any, value: str, ans: PreparedAnswer) -> str | None:
        name = first.get_attribute("name")
        group = self.frame.locator(f'input[type=radio][name="{self._attr(name)}"]') if name else loc
        labels = self._option_labels(group)
        idx = match_option(value, labels, allow_fuzzy=not ans.sensitive)
        if idx is None:
            return f"no choice matches {value!r} (choices: {', '.join(labels[:12])})"
        target = group.nth(idx)
        self._click_choice(target)
        return None if target.is_checked() else "choice did not stay selected"

    def _checkbox(self, el: Any, value: str) -> str | None:
        v = _norm(value)
        label = el.evaluate(OPTION_LABEL_JS)
        want = v in TRUTHY or (v not in FALSY and _norm(label) == v)
        if v not in TRUTHY and v not in FALSY and _norm(label) != v:
            return f"unclear checkbox answer {value!r}"
        if el.is_checked() != want:
            if want:
                self._click_choice(el)
            else:
                el.uncheck(timeout=2500)
        return None if el.is_checked() == want else "checkbox state did not stick"

    def _checkbox_group(self, group: Any, values: list[str], ans: PreparedAnswer) -> str | None:
        wanted = values if len(values) > 1 else [v.strip() for v in re.split(r"[;,\n]", values[0]) if v.strip()]
        labels = self._option_labels(group)
        missing = []
        for v in wanted:
            idx = match_option(v, labels, allow_fuzzy=not ans.sensitive)
            if idx is None:
                missing.append(v)
                continue
            box = group.nth(idx)
            if not box.is_checked():
                self._click_choice(box)
        return f"no choice matches {', '.join(missing)}" if missing else None

    def _button_host(self, el: Any) -> Any | None:
        host = el.locator("xpath=ancestor::*[self::div or self::fieldset][.//button][1]")
        try:
            return host.first if host.count() else None
        except Exception:  # noqa: BLE001
            return None

    def _buttons(self, host: Any | None, value: str, ans: PreparedAnswer) -> str | None:
        if host is None:
            return "choice buttons not found"
        buttons = host.locator("button:visible, [role=button]:visible")
        labels = buttons.all_inner_texts()
        idx = match_option(value, labels, allow_fuzzy=not ans.sensitive)
        if idx is None:
            return f"no choice matches {value!r} (choices: {', '.join(labels[:12])})"
        target = buttons.nth(idx)
        target.click(timeout=self.timeout_ms)
        # Toggle buttons report their state in aria-pressed (Ashby): a click the page ignored must not count.
        for _ in range(10):
            pressed = target.get_attribute("aria-pressed")
            if pressed is None or pressed == "true":
                return None
            self.page.wait_for_timeout(100)
        return f"choice {labels[idx].strip()!r} did not stay selected"

    def _visible_options(self, el: Any) -> Any:
        controls = el.get_attribute("aria-controls") or el.get_attribute("aria-owns")
        if controls:
            scoped = self.frame.locator(f'[id="{self._attr(controls)}"] [role=option]:visible')
            if scoped.count():
                return scoped
        return self.frame.locator("[role=option]:visible")

    def _wait_options(self, el: Any, timeout_ms: int = 3000) -> Any:
        waited = 0
        opts = self._visible_options(el)
        while opts.count() == 0 and waited < timeout_ms:
            self.page.wait_for_timeout(150)
            waited += 150
            opts = self._visible_options(el)
        return opts

    def _combobox(self, el: Any, values: list[str], ans: PreparedAnswer) -> str | None:
        for v in values:
            el.click(timeout=self.timeout_ms)
            el.fill("")
            el.press_sequentially(v[:40], delay=10)
            opts = self._wait_options(el)
            labels = opts.all_inner_texts() if opts.count() else []
            idx = match_option(v, labels, allow_fuzzy=not ans.sensitive)
            if idx is None:  # typed filter found nothing usable: show every option and match again
                el.fill("")
                el.press("ArrowDown")
                opts = self._wait_options(el, 1500)
                labels = opts.all_inner_texts() if opts.count() else []
                idx = match_option(v, labels, allow_fuzzy=not ans.sensitive)
            if idx is None:
                try:
                    el.press("Escape")
                except Exception:  # noqa: BLE001
                    pass
                shown = ", ".join(" ".join(x.split()) for x in labels[:12])
                return f"no option matches {v!r}" + (f" (options: {shown})" if shown else "")
            chosen = " ".join(labels[idx].split())
            opts.nth(idx).click(timeout=self.timeout_ms)
            self.page.wait_for_timeout(100)
            shown_value = el.evaluate(COMBO_VALUE_JS)
            if not selection_shown(chosen, shown_value):
                return f"selection {chosen!r} did not stick"
        try:
            el.evaluate("e => e.blur()")
        except Exception:  # noqa: BLE001
            pass
        return None

    def _container(self, host: Any, values: list[str], ans: PreparedAnswer) -> str | None:
        """A question container located by its text: delegate to the control inside it."""
        for sel, handler in (
            ("input[type=radio]", "radio"), ("input[type=checkbox]", "checkbox"), ("select", "select"),
            ("[role=combobox]", "combobox"), ("button", "buttons"), ("textarea, input:not([type=hidden])", "text"),
        ):
            inner = host.locator(sel)
            if not inner.count():
                continue
            if handler == "radio":
                return self._radio(inner, inner.first, values[0], ans)
            if handler == "checkbox":
                return self._checkbox_group(inner, values, ans) if inner.count() > 1 else self._checkbox(inner.first, values[0])
            if handler == "select":
                return self._select_native(inner.first, values, ans)
            if handler == "combobox":
                return self._combobox(inner.first, values, ans)
            if handler == "buttons":
                return self._buttons(host, values[0], ans)
            typ = (inner.first.get_attribute("type") or "").lower()
            return self._text(inner.first, values, ans, typ)
        return "no fillable control inside the question"

    def _upload(self, loc: Any, path: Path) -> str | None:
        target = loc.first
        if (target.get_attribute("type") or "").lower() != "file":
            inner = loc.first.locator("input[type=file]")
            if not inner.count():
                return "upload control not found"
            target = inner.first
        target.set_input_files(str(path), timeout=self.timeout_ms)
        self._used_files.add(str(path))
        if path.name not in self.report.uploaded:
            self.report.uploaded.append(path.name)
        return None

    def ensure_documents(self) -> None:
        """Upload the CV / cover letter to matching file inputs that no prepared answer covered."""
        inputs = self.frame.locator("input[type=file]")
        for i in range(inputs.count()):
            el = inputs.nth(i)
            try:
                if el.evaluate("e => e.files && e.files.length > 0"):
                    continue
                desc = " ".join(
                    filter(None, [el.get_attribute("id"), el.get_attribute("name"), el.get_attribute("aria-label"),
                                  el.evaluate(OPTION_LABEL_JS)])
                ).lower()
            except Exception:  # noqa: BLE001
                continue
            kind = "cover_letter" if "cover" in desc else ("resume" if re.search(r"resume|cv|curriculum", desc) else None)
            if kind is None and inputs.count() == 1:
                kind = "resume"
            path = self.files.get(kind or "")
            if path is None or str(path) in self._used_files:
                continue
            try:
                el.set_input_files(str(path), timeout=self.timeout_ms)
                self._used_files.add(str(path))
                if path.name not in self.report.uploaded:
                    self.report.uploaded.append(path.name)
                self.report.outcomes.append(FieldOutcome(id=f"auto:{kind}", label=kind.replace("_", " ").title(),
                                                         status="filled", detail="uploaded automatically"))
            except Exception as exc:  # noqa: BLE001
                log.warning("automatic %s upload failed: %s", kind, exc)

    # -- verification ----------------------------------------------------------------------------
    def verify(self) -> FillReport:
        result = self.frame.evaluate(REQUIRED_SCAN_JS, list(self.form_selectors) + ["form"])
        self.report.missing_required = [m for m in result.get("missing", []) if m]
        self.report.invalid = [m for m in result.get("invalid", []) if m]
        return self.report


class _NotFound(Exception):
    pass
