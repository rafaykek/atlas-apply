/*
 * Fill with Atlas Apply: the in-page filler. Injected by the extension into every frame of the tab the user is on (the form
 * can sit in an iframe, e.g. a Greenhouse embed on a company's careers page). It mirrors Atlas Apply's own filler
 * (backend/app/automation/filler.py): find each prepared answer's field, fill it the way the widget expects, and
 * report what happened.
 *
 * It never clicks Submit and never touches a CAPTCHA: the user reviews the form and submits it themselves.
 */
(() => {
  if (window.__atlas) return;

  const LABEL_MARKS = /(?:\s*(?:[*✱]|\((?:required|optional)\)))+\s*$/i;
  const TRUTHY = new Set(["yes", "y", "true", "1", "on", "checked", "agree", "i agree", "accept", "i accept", "confirmed"]);
  const FALSY = new Set(["no", "n", "false", "0", "off", "unchecked", "decline", "disagree"]);
  const SYNONYMS = { true: "yes", false: "no", y: "yes", n: "no", 1: "yes", 0: "no" };

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const squash = (s) => (s || "").replace(/\s+/g, " ").trim();
  const norm = (s) => (s || "").toLowerCase().replace(/[^a-z0-9+]+/g, " ").trim();
  const clean = (s) => squash(s).replace(LABEL_MARKS, "").trim();
  const esc = (s) => (window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&"));
  const attr = (s) => String(s).replace(/\\/g, "\\\\").replace(/"/g, '\\"');

  function visible(el) {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function q(sel, root = document) {
    try {
      return [...root.querySelectorAll(sel)];
    } catch {
      return []; // a stale or invalid selector from the prepared answer
    }
  }

  /** The accessible name of a control, roughly as Playwright's get_by_label sees it. */
  function labelOf(el) {
    const parts = [];
    const by = el.getAttribute("aria-labelledby");
    if (by) parts.push(by.split(/\s+/).map((i) => (document.getElementById(i) || {}).textContent || "").join(" "));
    if (el.id) q(`label[for="${attr(el.id)}"]`).forEach((l) => parts.push(l.textContent));
    const wrap = el.closest("label");
    if (wrap) parts.push(wrap.textContent);
    if (el.getAttribute("aria-label")) parts.push(el.getAttribute("aria-label"));
    return parts.map(clean).filter(Boolean);
  }

  /** The text that names one choice (a radio / checkbox option). */
  function optionLabel(el) {
    if (el.id) {
      const l = document.querySelector(`label[for="${attr(el.id)}"]`);
      if (l) return squash(l.textContent);
    }
    const w = el.closest("label");
    if (w) return squash(w.textContent);
    if (el.getAttribute("aria-label")) return squash(el.getAttribute("aria-label"));
    const sib = el.nextElementSibling;
    if (sib && sib.tagName !== "INPUT") return squash(sib.textContent);
    return squash(el.value);
  }

  /** Index of the option that best represents `answer` (null when not confident). Port of filler.match_option. */
  function matchOption(answer, options, allowFuzzy = true) {
    if (!options.length) return null;
    let a = norm(answer);
    const normed = options.map(norm);
    let i = normed.indexOf(a);
    if (i >= 0) return i;
    if (a in SYNONYMS) {
      i = normed.indexOf(SYNONYMS[a]);
      if (i >= 0) return i;
      a = SYNONYMS[a];
    }
    if (a) {
      const prefixed = normed.map((o, k) => [o, k]).filter(([o]) => o.startsWith(a + " ") || o.startsWith(a));
      if (prefixed.length) return prefixed.sort((x, y) => x[0].length - y[0].length)[0][1];
      const contained = normed.map((o, k) => [o, k]).filter(([o]) => o && (o.includes(a) || a.includes(o)) && Math.min(o.length, a.length) >= 3);
      if (contained.length === 1) return contained[0][1];
    }
    if (allowFuzzy && a) {
      // conservative token overlap (Atlas Apply's server uses rapidfuzz WRatio >= 90)
      const words = new Set(a.split(" "));
      let best = null;
      normed.forEach((o, k) => {
        const ow = new Set(o.split(" "));
        const inter = [...words].filter((w) => ow.has(w)).length;
        const score = inter / Math.max(words.size, ow.size);
        if (score >= 0.8 && (!best || score > best[0])) best = [score, k];
      });
      if (best) return best[1];
    }
    return null;
  }

  function values(answer) {
    if (answer === null || answer === undefined) return [];
    if (Array.isArray(answer)) return answer.map((x) => String(x).trim()).filter(Boolean);
    const t = String(answer).trim();
    return t ? [t] : [];
  }

  function isoDate(value) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
    if (m) return m[0];
    const d = new Date(value);
    if (isNaN(d.getTime())) return null;
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  // --- locating --------------------------------------------------------------------------------------------------

  function containerByText(label) {
    const want = norm(clean(label));
    const sels = ["fieldset", ".application-question", ".ashby-application-form-field-entry", ".field", "[role=radiogroup]", "[role=group]"];
    for (const sel of sels) {
      for (const host of q(sel)) {
        const heads = q("legend, label, .application-label, .label, span, p, div", host);
        if (heads.some((h) => norm(clean(h.textContent)) === want)) return host;
      }
    }
    return null;
  }

  /** The control(s) for a prepared answer: [elements] (first is the main one), or a question container. */
  function locate(f) {
    const ref = f.field_ref || {};
    const tries = [];
    if (ref.css) tries.push(() => q(ref.css));
    if (ref.name) tries.push(() => q(`[name="${attr(ref.name)}"]`));
    if (ref.ats_question_id) {
      const qid = attr(ref.ats_question_id);
      tries.push(() => q(`[id="${qid}"]`), () => q(`[name="${qid}"]`), () => q(`[name*="[${qid}]"]`));
    }
    if (f.id) tries.push(() => q(`[id="${attr(f.id)}"]`), () => q(`[name="${attr(f.id)}"]`));
    const label = squash(ref.label || f.label || "");
    if (label) {
      const want = norm(clean(label));
      tries.push(() =>
        q("input, select, textarea, [role=combobox], [contenteditable=true]").filter((el) => labelOf(el).some((l) => norm(l) === want)),
      );
      tries.push(() => q(`[aria-label="${attr(label)}"]`));
    }
    for (const t of tries) {
      const found = t();
      if (found.length) return { els: found };
    }
    const host = label ? containerByText(label) : null;
    return host ? { host } : null;
  }

  // --- filling -----------------------------------------------------------------------------------------------------

  function fire(el, ...types) {
    for (const t of types) el.dispatchEvent(new Event(t, { bubbles: true }));
  }

  /** Set a value so React / Vue see it (the native setter, then input + change). */
  function setValue(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value);
    else el.value = value;
    fire(el, "input", "change");
  }

  function press(el) {
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup"]) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    }
    el.click();
  }

  function text(el, vals, typ) {
    let value = vals.length > 1 ? vals.join(", ") : vals[0];
    if (typ === "date") {
      value = isoDate(value);
      if (!value) return `could not read ${JSON.stringify(vals[0])} as a date`;
    }
    el.focus();
    if (el.isContentEditable) {
      el.textContent = value;
      fire(el, "input", "change");
    } else {
      setValue(el, value);
    }
    fire(el, "blur");
    el.blur();
    const shown = el.isContentEditable ? el.innerText : el.value;
    return squash(shown) === squash(value) ? null : `value did not stick (field shows ${JSON.stringify(String(shown).slice(0, 60))})`;
  }

  function nativeSelect(el, vals, f) {
    const usable = [...el.options].filter((o) => o.value !== "" && !o.disabled);
    const chosen = [];
    for (const v of vals) {
      let i = matchOption(v, usable.map((o) => squash(o.text)), !f.sensitive);
      if (i === null) i = matchOption(v, usable.map((o) => o.value), false);
      if (i === null) return `no option matches ${JSON.stringify(v)} (options: ${usable.slice(0, 12).map((o) => squash(o.text)).join(", ")})`;
      chosen.push(usable[i].value);
    }
    if (el.multiple) {
      [...el.options].forEach((o) => (o.selected = chosen.includes(o.value)));
      fire(el, "input", "change");
    } else {
      setValue(el, chosen[0]);
    }
    return null;
  }

  function clickChoice(input) {
    if (input.checked) return;
    const lab = input.id ? document.querySelector(`label[for="${attr(input.id)}"]`) : input.closest("label");
    if (visible(input)) input.click();
    else if (lab) lab.click();
    else input.click();
  }

  function radio(group, value, f) {
    const labels = group.map(optionLabel);
    const i = matchOption(value, labels, !f.sensitive);
    if (i === null) return `no choice matches ${JSON.stringify(value)} (choices: ${labels.slice(0, 12).join(", ")})`;
    clickChoice(group[i]);
    return group[i].checked ? null : "choice did not stay selected";
  }

  function checkbox(el, value) {
    const v = norm(value);
    const lab = norm(optionLabel(el));
    if (!TRUTHY.has(v) && !FALSY.has(v) && lab !== v) return `unclear checkbox answer ${JSON.stringify(value)}`;
    const want = TRUTHY.has(v) || (!FALSY.has(v) && lab === v);
    if (el.checked !== want) {
      if (want) clickChoice(el);
      else el.click();
    }
    return el.checked === want ? null : "checkbox state did not stick";
  }

  function checkboxGroup(group, vals, f) {
    const wanted = vals.length > 1 ? vals : vals[0].split(/[;,\n]/).map((s) => s.trim()).filter(Boolean);
    const labels = group.map(optionLabel);
    const missing = [];
    for (const v of wanted) {
      const i = matchOption(v, labels, !f.sensitive);
      if (i === null) missing.push(v);
      else clickChoice(group[i]);
    }
    return missing.length ? `no choice matches ${missing.join(", ")}` : null;
  }

  function buttonHost(el) {
    let n = el.parentElement;
    for (let i = 0; n && i < 6; i++, n = n.parentElement) {
      if ((n.tagName === "DIV" || n.tagName === "FIELDSET") && n.querySelector("button")) return n;
    }
    return null;
  }

  async function buttons(host, value, f) {
    if (!host) return "choice buttons not found";
    const btns = q("button, [role=button]", host).filter(visible);
    const labels = btns.map((b) => squash(b.innerText));
    const i = matchOption(value, labels, !f.sensitive);
    if (i === null) return `no choice matches ${JSON.stringify(value)} (choices: ${labels.slice(0, 12).join(", ")})`;
    btns[i].click();
    for (let k = 0; k < 10; k++) {
      const pressed = btns[i].getAttribute("aria-pressed");
      if (pressed === null || pressed === "true") return null;
      await sleep(100);
    }
    return `choice ${JSON.stringify(labels[i])} did not stay selected`;
  }

  function comboValue(el) {
    const SEL = '[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"], [class*="multiValue"], [class*="selected-value"], [data-selected-value]';
    let box = el.parentElement;
    for (let i = 0; box && i < 8 && !box.querySelector(SEL + ", input[type=hidden]"); i++) box = box.parentElement;
    const parts = [];
    if (box) {
      q(SEL, box).forEach((n) => parts.push(squash(n.textContent)));
      q("input[type=hidden]", box).forEach((n) => n.value && parts.push(squash(n.value)));
    }
    if (el.value) parts.push(squash(el.value));
    return parts.filter(Boolean).join(" | ");
  }

  function selectionShown(chosen, shown) {
    const want = norm(chosen);
    if (want && norm(shown).includes(want)) return true;
    return (shown || "").split(" | ").some((p) => {
      const got = norm(p);
      return got && new RegExp(`(?:^|\\s)${got.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:$|\\s)`).test(want);
    });
  }

  function visibleOptions(el) {
    const id = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
    if (id) {
      const scoped = q(`[id="${attr(id)}"] [role=option]`).filter(visible);
      if (scoped.length) return scoped;
    }
    return q("[role=option]").filter(visible);
  }

  async function waitOptions(el, ms = 3000) {
    for (let waited = 0; waited <= ms; waited += 150) {
      const opts = visibleOptions(el);
      if (opts.length) return opts;
      await sleep(150);
    }
    return [];
  }

  async function combobox(el, vals, f) {
    for (const v of vals) {
      el.focus();
      press(el);
      setValue(el, v.slice(0, 40));
      let opts = await waitOptions(el);
      let labels = opts.map((o) => squash(o.innerText));
      let i = matchOption(v, labels, !f.sensitive);
      if (i === null) {
        setValue(el, "");
        el.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
        opts = await waitOptions(el, 1500);
        labels = opts.map((o) => squash(o.innerText));
        i = matchOption(v, labels, !f.sensitive);
      }
      if (i === null) {
        el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        return `no option matches ${JSON.stringify(v)}` + (labels.length ? ` (options: ${labels.slice(0, 12).join(", ")})` : "");
      }
      const chosen = labels[i];
      press(opts[i]);
      await sleep(120);
      if (!selectionShown(chosen, comboValue(el))) return `selection ${JSON.stringify(chosen)} did not stick`;
    }
    el.blur();
    return null;
  }

  function fileFor(f, files) {
    const t = `${f.standard_key || ""} ${f.label || ""} ${f.id || ""}`.toLowerCase();
    if (f.standard_key === "cover_letter" || t.includes("cover")) return files.cover_letter ? "cover_letter" : null;
    if (f.standard_key === "resume" || /resume|cv|curriculum/.test(t)) return files.resume ? "resume" : null;
    return null;
  }

  function upload(input, file) {
    const bytes = Uint8Array.from(atob(file.b64), (c) => c.charCodeAt(0));
    const dt = new DataTransfer();
    dt.items.add(new File([bytes], file.name, { type: file.type || "application/pdf" }));
    input.files = dt.files;
    fire(input, "input", "change");
    return input.files.length ? null : "the page did not accept the file";
  }

  async function container(host, vals, f) {
    const radios = q("input[type=radio]", host);
    if (radios.length) return radio(radios, vals[0], f);
    const boxes = q("input[type=checkbox]", host);
    if (boxes.length) return boxes.length > 1 ? checkboxGroup(boxes, vals, f) : checkbox(boxes[0], vals[0]);
    const sel = host.querySelector("select");
    if (sel) return nativeSelect(sel, vals, f);
    const combo = host.querySelector("[role=combobox]");
    if (combo) return combobox(combo, vals, f);
    if (host.querySelector("button")) return buttons(host, vals[0], f);
    const t = host.querySelector("textarea, input:not([type=hidden])");
    if (t) return text(t, vals, (t.getAttribute("type") || "").toLowerCase());
    return "no fillable control inside the question";
  }

  async function fillOne(f, data, used) {
    const files = data.files || {};
    if (f.type === "file") {
      const key = fileFor(f, files);
      if (!key) return f.required ? { status: "error", detail: "no document available for this upload" } : { status: "skipped" };
      const loc = locate(f);
      if (!loc) return { status: "not_found" };
      let input = loc.els ? loc.els[0] : loc.host;
      if ((input.getAttribute("type") || "").toLowerCase() !== "file") input = input.querySelector("input[type=file]");
      if (!input) return { status: "not_found" };
      const err = upload(input, files[key]);
      if (!err) used.add(key);
      return err ? { status: "error", detail: err } : { status: "filled", uploaded: files[key].name };
    }
    let vals = values(f.answer);
    if (f.standard_key === "cover_letter" && !vals.length && data.cover_letter_text) vals = [data.cover_letter_text];
    if (!vals.length) return f.required ? { status: "error", detail: "no answer prepared" } : { status: "skipped" };
    const loc = locate(f);
    if (!loc) return { status: "not_found" };
    let detail;
    if (loc.host) {
      detail = await container(loc.host, vals, f);
    } else {
      const els = loc.els;
      const el = els[0];
      const tag = el.tagName.toLowerCase();
      const typ = (el.getAttribute("type") || "").toLowerCase();
      const control = (f.field_ref || {}).control;
      if (tag === "select") detail = nativeSelect(el, vals, f);
      else if (typ === "file") {
        const key = fileFor(f, files);
        detail = key ? upload(el, files[key]) : "no document available for this upload";
      } else if (typ === "radio") {
        const group = el.name ? q(`input[type=radio][name="${attr(el.name)}"]`) : els;
        detail = radio(group, vals[0], f);
      } else if (typ === "checkbox") {
        const hidden = !visible(el);
        if (control === "buttons" || (hidden && buttonHost(el))) detail = await buttons(buttonHost(el), vals[0], f);
        else if (control === "checkbox-group" && els.length > 1) detail = checkboxGroup(els, vals, f);
        else {
          const group = el.name ? q(`input[type=checkbox][name="${attr(el.name)}"]`) : els;
          detail = group.length > 1 || f.type === "multiselect" ? checkboxGroup(group, vals, f) : checkbox(el, vals[0]);
        }
      } else if (el.getAttribute("role") === "combobox" || el.getAttribute("aria-autocomplete") === "list" || String(el.className).includes("select__input")) {
        detail = await combobox(el, vals, f);
      } else if (tag === "input" || tag === "textarea" || el.isContentEditable) {
        detail = text(el, vals, typ);
      } else {
        detail = await container(el, vals, f);
      }
    }
    return detail ? { status: "error", detail } : { status: "filled" };
  }

  /** Upload the CV / cover letter to file inputs no prepared answer covered (ensure_documents). */
  function ensureDocuments(data, used, report) {
    const files = data.files || {};
    const inputs = q("input[type=file]");
    for (const el of inputs) {
      if (el.files && el.files.length) continue;
      const desc = [el.id, el.name, el.getAttribute("aria-label"), optionLabel(el)].filter(Boolean).join(" ").toLowerCase();
      let key = desc.includes("cover") ? "cover_letter" : /resume|cv|curriculum/.test(desc) ? "resume" : null;
      if (!key && inputs.length === 1) key = "resume";
      if (!key || !files[key] || used.has(key)) continue;
      if (!upload(el, files[key])) {
        used.add(key);
        report.push({ id: `auto:${key}`, label: key === "resume" ? "Resume" : "Cover letter", status: "filled", detail: "uploaded automatically", uploaded: files[key].name });
      }
    }
  }

  function hasForm() {
    return q("input:not([type=hidden]), select, textarea").filter(visible).length > 0;
  }

  async function fill(data) {
    const out = { frame: location.href, form: hasForm(), fields: [] };
    if (!out.form) return out;
    const used = new Set();
    const ordered = [...(data.fields || [])].sort((a, b) => (a.type === "file" || a.kind === "document" ? 0 : 1) - (b.type === "file" || b.kind === "document" ? 0 : 1));
    for (const f of ordered) {
      let r;
      try {
        r = await fillOne(f, data, used);
      } catch (e) {
        r = { status: "error", detail: `${e && e.name}: ${String((e && e.message) || e).slice(0, 200)}` };
      }
      out.fields.push({ id: f.id, label: f.label, required: !!f.required, ...r });
      if (f.type === "file") await sleep(300);
    }
    ensureDocuments(data, used, out.fields);
    return out;
  }

  const CONFIRM_RE = /thank(?:s| you)[^.!\n]{0,40}(?:appl|submi|interest)|application (?:has been |was )?(?:submitted|received|sent)|we(?:'ve| have) received your application|successfully (?:submitted|applied)|your application (?:is|has been) (?:in|on its way|complete)/i;

  /** The confirmation message the page shows after the user submitted, if any. */
  function confirmation() {
    const body = squash(document.body ? document.body.innerText : "");
    const m = CONFIRM_RE.exec(body);
    if (!m) return null;
    const start = Math.max(0, m.index - 80);
    return body.slice(start, m.index + 220);
  }

  window.__atlas = { fill, confirmation, hasForm, matchOption };
})();
