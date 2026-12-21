"""Local mock ATS used by the automation tests (never touch real ATS endpoints).

A Starlette app served by uvicorn on 127.0.0.1:<free port> in a background thread. Pages reproduce the
DOM structure of real application forms:

* ``/greenhouse/{co}/jobs/{id}``           — new job-boards React form (React-select comboboxes, visually
  hidden file inputs, EEO section, GDPR consent, invisible reCAPTCHA badge)
* ``/gh-embed/job_app?for=&token=``        — legacy boards.greenhouse.io embed form (native selects) and
  ``/careers/{co}`` embedding it in ``iframe#grnhse_iframe``
* ``/lever/{co}/{id}/apply``               — Lever (.application-question, cards[...] radios/checkboxes,
  urls[...], eeo[...] selects, hCaptcha)
* ``/ashby/{org}/{id}/application``         — Ashby SPA (Yes/No buttons, async location combobox, fieldsets,
  date input; submits with fetch and swaps in a success message without changing the URL)
* ``/workable/{co}/j/{id}/apply/``          — Workable (extraction only)
* ``/workday/{co}/login``                   — Workday-style sign-in wall
* ``/generic/apply``                        — plain labelled HTML form

Variants (``?variant=``): success (default) | captcha | validation | slow | mfa | uncertain | autoclick
(the page clicks submit by itself ~1.5 s after the last input event once the form is valid — simulates
the user in assisted mode) | checkbox_captcha (visible reCAPTCHA v2 widget) | slow_upload (Ashby: the CV
shows a spinner for 2.5 s and Submit is silently ignored until it finishes). Every POST is recorded in
``MockATS.submissions`` with field values and uploaded file names.
"""

from __future__ import annotations

import asyncio
import html
import json
import socket
import threading
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

CSS = """
body{font-family:sans-serif;margin:20px;max-width:900px}
.visually-hidden{position:absolute!important;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.select__control{border:1px solid #999;padding:4px;min-height:24px;position:relative}
.select__menu{border:1px solid #333;background:#fff}
.select__option{padding:4px;cursor:pointer}
.field,.input-wrapper,.select__container,.file-upload,.application-question,.ashby-application-form-field-entry{margin:10px 0}
.error-message,.helper-text--error,.ashby-application-form-field-error{color:#b00}
.challenge-overlay{position:fixed;top:40px;left:40px;background:#fff;border:2px solid #000;padding:10px}
button._active_{background:#036;color:#fff}
"""

COMBO_JS = r"""
function initCombos(){
  document.querySelectorAll('[data-combo]').forEach(box => {
    const input = box.querySelector('input[role=combobox]');
    const hidden = box.querySelector('input[type=hidden]');
    const single = box.querySelector('.select__single-value');
    const ph = box.querySelector('.select__placeholder');
    const opts = JSON.parse(box.dataset.options || '[]');
    const asyncSrc = box.dataset.async === '1';
    let menu = null, timer = null, selected = [];
    const close = () => { if (menu) { menu.remove(); menu = null; } input.setAttribute('aria-expanded', 'false'); };
    const draw = (list) => {
      close();
      menu = document.createElement('div'); menu.className = 'select__menu'; menu.setAttribute('role', 'listbox');
      menu.id = input.id + '-listbox';
      if (!list.length) { const n = document.createElement('div'); n.textContent = 'No options'; menu.appendChild(n); }
      list.forEach((o, i) => { const d = document.createElement('div'); d.className = 'select__option';
        d.setAttribute('role', 'option'); d.id = input.id + '-option-' + i; d.textContent = o;
        d.addEventListener('mousedown', ev => { ev.preventDefault(); choose(o); }); menu.appendChild(d); });
      box.querySelector('.select__control').after(menu);
      input.setAttribute('aria-expanded', 'true'); input.setAttribute('aria-controls', menu.id);
    };
    const render = () => {
      const q = input.value.toLowerCase();
      if (asyncSrc) { clearTimeout(timer); if (q.length < 2) { close(); return; }
        timer = setTimeout(() => draw(opts.filter(o => o.toLowerCase().includes(q))), 300); return; }
      draw(opts.filter(o => o.toLowerCase().includes(q)));
    };
    const mirror = box.querySelector('.requiredInput');
    const choose = (o) => { selected = [o]; hidden.value = o; if (mirror) mirror.value = o; single.textContent = o;
      if (ph) ph.style.display = 'none';
      input.value = ''; close(); };
    input.addEventListener('focus', render); input.addEventListener('mousedown', render);
    input.addEventListener('input', render);
    input.addEventListener('keydown', ev => {
      if (ev.key === 'Escape') close();
      if (ev.key === 'ArrowDown' && !menu) draw(opts);
      if (ev.key === 'Enter' && menu) { ev.preventDefault(); const f = menu.querySelector('[role=option]'); if (f) choose(f.textContent); }
    });
    input.addEventListener('blur', () => setTimeout(close, 150));
  });
}
"""

AUTOCLICK_JS = r"""
function autoClickWhenReady(formSel, buttonSel){
  let last = Date.now();
  document.addEventListener('input', () => last = Date.now(), true);
  document.addEventListener('change', () => last = Date.now(), true);
  const t = setInterval(() => {
    const f = document.querySelector(formSel);
    const hiddenOk = [...f.querySelectorAll('[data-combo][data-required] input[type=hidden]')].every(h => h.value);
    if (f.checkValidity() && hiddenOk && Date.now() - last > 1500) { clearInterval(t); document.querySelector(buttonSel).click(); }
  }, 300);
}
"""

RECAPTCHA_BADGE = (
    '<div class="grecaptcha-badge"><iframe title="reCAPTCHA" width="256" height="60" '
    'src="/captcha/recaptcha/api2/anchor?k=test&size=invisible"></iframe></div>'
    '<script src="/captcha/recaptcha/enterprise.js?render=test"></script>'
)
RECAPTCHA_CHALLENGE = (
    "const o=document.createElement('div');o.className='challenge-overlay';"
    "o.innerHTML='<iframe title=\"recaptcha challenge expires in two minutes\" width=\"400\" height=\"500\" "
    "src=\"/captcha/recaptcha/api2/bframe?k=test\"></iframe>';document.body.appendChild(o);"
)
MOCK_EMAIL_CODE = "AB12CD34"
# Greenhouse (Dec 2026): after Submit, an inline fieldset asks for an 8-character code emailed to the applicant
# "to confirm you're a human"; Submit stays disabled until every box holds a character; the code is checked by
# the server and a wrong one shows an inline error.
EMAIL_CODE_JS = r"""
(function(){
  const form = document.getElementById('application-form');
  let stage = 0;
  form.addEventListener('submit', async (ev) => {
    if (ev.defaultPrevented) return;
    ev.preventDefault();
    const btn = form.querySelector('button[type=submit]');
    if (stage === 0) {
      stage = 1;
      const fs = document.createElement('fieldset'); fs.id = 'email-verification';
      fs.innerHTML = '<legend>A verification code was sent to zainab@example.com. To submit your application, enter ' +
        'the 8-character code to confirm you\'re a human.</legend><label id="email-verification-label" ' +
        'for="security-input-0">Security code</label><div class="boxes">' +
        [...Array(8)].map((_, i) => `<input id="security-input-${i}" type="text" maxlength="1" aria-required="true" ` +
          `aria-invalid="false" aria-errormessage="email-verification-error" value="">`).join('') +
        '</div><p id="email-verification-error" class="helper-text--error"></p>';
      document.querySelector('.application--submit').before(fs);
      const boxes = [...fs.querySelectorAll('input')];
      const sync = () => { btn.disabled = !boxes.every(x => x.value); btn.setAttribute('aria-disabled', String(btn.disabled)); };
      boxes.forEach((b, i) => b.addEventListener('input', () => { if (b.value && i < 7) boxes[i + 1].focus(); sync(); }));
      sync();
      return;
    }
    const boxes = [...document.querySelectorAll('#email-verification input')];
    const code = boxes.map(b => b.value).join('');
    const u = new URL(form.action); u.pathname = u.pathname.replace(/submit$/, 'verify'); u.search = '?code=' + encodeURIComponent(code);
    const r = await (await fetch(u.toString(), {method: 'POST'})).json();
    if (!r.ok) {
      document.getElementById('email-verification-error').textContent = 'Incorrect security code. Please try again.';
      boxes.forEach(b => b.setAttribute('aria-invalid', 'true'));
      return;
    }
    const h = document.createElement('input'); h.type = 'hidden'; h.name = 'security_code'; h.value = code; form.appendChild(h);
    HTMLFormElement.prototype.submit.call(form);
  });
})();
"""
# An interstitial human check after Submit, with its button at a fixed spot (for live-view click tests).
HUMAN_CHECK_JS = r"""
(function(){
  const form = document.getElementById('application-form');
  form.addEventListener('submit', (ev) => {
    if (ev.defaultPrevented) return;
    ev.preventDefault();
    const o = document.createElement('div'); o.id = 'human-check';
    o.style.cssText = 'position:fixed;inset:0;background:#fff;z-index:99';
    o.innerHTML = '<h2 style="margin:20px">Verify you are human</h2>' +
      '<button id="human-ok" type="button" style="position:fixed;left:100px;top:100px;width:200px;height:80px">I am human</button>';
    document.body.appendChild(o);
    document.getElementById('human-ok').addEventListener('click', () => { o.remove(); HTMLFormElement.prototype.submit.call(form); });
  });
})();
"""
HCAPTCHA_CHALLENGE = (
    "const o=document.createElement('div');o.className='challenge-overlay';"
    "o.innerHTML='<iframe title=\"Main content of the hCaptcha challenge\" width=\"400\" height=\"500\" "
    "src=\"/captcha/hcaptcha/frame?frame=challenge\"></iframe>';document.body.appendChild(o);"
)


def _page(title: str, body: str, script: str = "") -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
        f"<style>{CSS}</style></head><body>{body}<script>{script}</script></body></html>"
    )


def _combo(cid: str, label: str, options: list[str], *, required: bool = True, async_: bool = False) -> str:
    req = '<span aria-hidden="true" class="required">*</span>' if required else ""
    return (
        f'<div class="select__container" data-combo {"data-required" if required else ""} '
        f"data-options='{html.escape(json.dumps(options))}' data-async='{1 if async_ else 0}'>"
        f'<label id="{cid}-label" for="{cid}" class="label select__label">{label}{req}</label>'
        f'<div class="select-shell"><div class="select__control"><div class="select__value-container">'
        f'<div class="select__placeholder">Select...</div><div class="select__single-value"></div>'
        f'<div class="select__input-container"><input class="select__input" id="{cid}" role="combobox" '
        f'aria-expanded="false" aria-haspopup="true" aria-autocomplete="list" aria-labelledby="{cid}-label" '
        f'{"aria-required=\"true\"" if required else ""} type="text" value="" autocomplete="off"></div>'
        f"</div></div></div><input name=\"{cid}\" type=\"hidden\" value=\"\">"
        # the real form's native-validation mirror: unnamed, tiny, transparent, `required` (Dec 2026 markup)
        f'<input class="requiredInput" tabindex="-1" aria-hidden="true" value="" {"required" if required else ""} '
        f'style="position:absolute;left:0;bottom:0;width:4px;height:4px;border:0;padding:0;opacity:.01"></div>'
    )


def _gh_text(fid: str, label: str, *, required: bool = True, typ: str = "text", auto: str = "") -> str:
    req = '<span aria-hidden="true" class="required">*</span>' if required else ""
    return (
        f'<div class="text-input-wrapper"><div class="input-wrapper"><label id="{fid}-label" for="{fid}" '
        f'class="label">{label}{req}</label><input id="{fid}" name="{fid}" class="input" type="{typ}" '
        f'{"aria-required=\"true\"" if required else ""} {f"autocomplete=\"{auto}\"" if auto else ""}>'
        f'<p class="helper-text helper-text--error" id="{fid}-error" style="display:none"></p></div></div>'
    )


def _gh_file(fid: str, label: str, *, required: bool) -> str:
    req = '<span aria-hidden="true" class="required">*</span>' if required else ""
    return (
        f'<div class="file-upload"><div class="label upload-label" id="upload-label-{fid}">{label}{req}</div>'
        f'<div class="button-container"><button type="button" class="btn">Attach</button>'
        f'<button type="button" class="btn">Dropbox</button></div><span class="file-name"></span>'
        f'<input id="{fid}" name="{fid}" type="file" class="visually-hidden" accept=".pdf,.doc,.docx,.txt,.rtf" '
        f'aria-labelledby="upload-label-{fid}" {"aria-required=\"true\"" if required else ""} '
        f"onchange=\"this.parentElement.querySelector('.file-name').textContent = this.files[0] ? this.files[0].name : ''\">"
        f"</div>"
    )


def greenhouse_form(action: str, variant: str, errors: dict[str, str] | None = None) -> tuple[str, str]:
    errors = errors or {}
    banner = ('<div class="application--error" role="alert">There were errors with your submission</div>'
              if errors else "")
    body = [
        '<div class="job__header"><h1 class="section-header">AI Engineer</h1><p>Berlin, Germany</p></div>',
        "<p>We review every application. Thank you for your interest in Acme.</p>",
        '<div class="application--container"><h2>Apply for this job</h2>',
        '<span class="required">*</span> indicates a required field', banner,
        f'<form id="application-form" class="application--form" method="POST" action="{action}" '
        'enctype="multipart/form-data" novalidate><div class="application--questions">',
        _gh_text("first_name", "First Name", auto="given-name"),
        _gh_text("last_name", "Last Name", auto="family-name"),
        _gh_text("preferred_name", "Preferred First Name", required=False),
        _gh_text("email", "Email", typ="text"),
        _gh_text("phone", "Phone", typ="tel"),
        _combo("country", "Country", ["Germany", "Pakistan", "United Kingdom", "United States"]),
        _gh_file("resume", "Resume/CV", required=True),
        _gh_file("cover_letter", "Cover Letter", required=False),
        _gh_text("question_30001", "LinkedIn Profile", required=False),
        _gh_text("question_30002", "Website", required=False),
        _combo("question_30003", "Are you legally authorized to work in Germany?", ["Yes", "No"]),
        _combo("question_30004", "Will you now or in the future require sponsorship for employment visa status?",
               ["Yes", "No"]),
        '<div class="field"><label for="question_30005" id="question_30005-label">Why do you want to join Acme?'
        '<span aria-hidden="true" class="required">*</span></label>'
        '<textarea id="question_30005" name="question_30005" aria-required="true"></textarea></div>',
        '<fieldset class="checkbox-group"><legend>Which of these areas have you worked in?</legend>'
        + "".join(
            f'<div class="checkbox"><input type="checkbox" id="question_30006_{i}" name="question_30006[]" value="{v}">'
            f'<label for="question_30006_{i}">{v}</label></div>'
            for i, v in enumerate(["LLM applications", "Computer vision", "Data engineering", "Robotics"])
        )
        + "</fieldset>",
        '<div class="eeoc__container" id="eeoc_fields"><h3>Voluntary Self-Identification</h3>',
        _combo("gender", "Gender", ["Male", "Female", "Decline to self-identify"], required=False),
        _combo("veteran_status", "Veteran Status", ["I am not a protected veteran", "I don't wish to answer"],
               required=False),
        "</div>",
        '<div class="checkbox__wrapper"><input type="checkbox" id="gdpr_consent" name="gdpr_consent" value="1" '
        'aria-required="true"><label for="gdpr_consent">I have read and agree to the Privacy Policy'
        '<span class="required">*</span></label></div>',
        '</div><div class="application--submit"><button type="submit" class="btn btn--pill">Submit application'
        "</button></div></form></div>",
        "<footer>This site is protected by reCAPTCHA and the Google Privacy Policy and Terms of Service apply.</footer>",
        RECAPTCHA_BADGE,
    ]
    for fid, msg in errors.items():
        body.append(
            f"<script>(function(){{const e=document.getElementById('{fid}');if(e){{e.setAttribute('aria-invalid','true');"
            f"const p=document.getElementById('{fid}-error');if(p){{p.textContent={json.dumps(msg)};p.style.display='block';}}}}}})();</script>"
        )
    challenge = RECAPTCHA_CHALLENGE if variant == "captcha" else ""
    script = COMBO_JS + AUTOCLICK_JS + f"""
initCombos();
document.getElementById('application-form').addEventListener('submit', (ev) => {{
  const missing = [];
  document.querySelectorAll('#application-form [aria-required=true]').forEach(el => {{
    if (el.type === 'checkbox') {{ if (!el.checked) missing.push(el); return; }}
    if (el.type === 'file') {{ if (!el.files.length) missing.push(el); return; }}
    if (el.getAttribute('role') === 'combobox') {{ const h = el.closest('[data-combo]').querySelector('input[type=hidden]'); if (!h.value) missing.push(el); return; }}
    if (!el.value.trim()) missing.push(el);
  }});
  if (missing.length) {{ ev.preventDefault(); missing.forEach(el => el.setAttribute('aria-invalid', 'true'));
    let b = document.getElementById('client-errors'); if (!b) {{ b = document.createElement('div'); b.id = 'client-errors';
    b.setAttribute('role', 'alert'); document.querySelector('.application--container').prepend(b); }}
    b.textContent = 'Please complete all required fields'; return; }}
  {'ev.preventDefault();' + challenge if challenge else ''}
}});
{"autoClickWhenReady('#application-form', '#application-form button[type=submit]');" if variant == "autoclick" else ""}
""" + (EMAIL_CODE_JS if variant == "emailcode" else "") + (HUMAN_CHECK_JS if variant == "humancheck" else "")
    return "".join(body), script


LEVER_CARD = "11111111-2222-3333-4444-555555555555"


def lever_form(action: str, variant: str, errors: dict[str, str] | None = None) -> tuple[str, str]:
    errors = errors or {}

    def text(name: str, label: str, *, required: bool = True, typ: str = "text") -> str:
        err = errors.get(name)
        return (
            f'<li class="application-question custom-question"><label><div class="application-label">{label}'
            f'{"<span class=\"required\">✱</span>" if required else ""}</div><div class="application-field">'
            f'<input type="{typ}" name="{name}" {"required" if required else ""} '
            f'{"aria-invalid=\"true\"" if err else ""}></div></label>'
            f'{f"<div class=\"error-message\">{err}</div>" if err else ""}</li>'
        )

    card = f"cards[{LEVER_CARD}]"
    widget = ('<div class="g-recaptcha" data-sitekey="x"><iframe title="reCAPTCHA" width="304" height="78" '
              'src="/captcha/recaptcha/api2/anchor?k=x&size=normal"></iframe></div>'
              if variant == "checkbox_captcha" else "")
    body = [
        '<div class="posting-headline"><h2>Applied AI Engineer</h2></div>',
        '<div class="application-page"><h4>Submit your application</h4>',
        '<div class="application-error" role="alert">There was an error submitting your application</div>'
        if errors else "",
        f'<form id="application-form" class="application-form" method="POST" action="{action}" '
        'enctype="multipart/form-data"><ul>',
        '<li class="application-question resume"><label><div class="application-label">Resume/CV'
        '<span class="required">✱</span></div><div class="application-field">'
        '<a class="template-btn-utility visible-resume-upload"><input type="file" name="resume" '
        'id="resume-upload-input" class="application-file-input" data-qa="input-resume" required> '
        "ATTACH RESUME/CV</a></div></label></li>",
        text("name", "Full name"),
        text("email", "Email", typ="email"),
        text("phone", "Phone"),
        text("org", "Current company", required=False),
        text("urls[LinkedIn]", "LinkedIn URL", required=False),
        text("urls[GitHub]", "GitHub URL", required=False),
        "</ul><div class=\"application-additional\"><ul>",
        '<li class="application-question custom-question"><div class="application-label full-width">'
        'Are you legally authorized to work in the country this role is in?<span class="required">✱</span></div>'
        '<div class="application-field"><ul data-qa="multiple-choice">'
        + "".join(
            f'<li><label><input type="radio" name="{card}[field0]" value="{v}" required>'
            f'<span class="application-answer-alternative">{v}</span></label></li>'
            for v in ("Yes", "No")
        )
        + "</ul></div></li>",
        f'<li class="application-question custom-question"><label><div class="application-label">'
        f'Why are you interested in this role?<span class="required">✱</span></div><div class="application-field">'
        f'<textarea name="{card}[field1]" required></textarea></div></label></li>',
        f'<li class="application-question custom-question"><label><div class="application-label">'
        f'Years of professional experience<span class="required">✱</span></div><div class="application-field">'
        f'<select name="{card}[field2]" required><option value="">Select...</option><option>0-1</option>'
        f"<option>2-3</option><option>4-6</option><option>7+</option></select></div></label></li>",
        '<li class="application-question custom-question"><div class="application-label">'
        "Which tools have you used in production?</div><div class=\"application-field\"><ul>"
        + "".join(
            f'<li><label><input type="checkbox" name="{card}[field3]" value="{v}">'
            f'<span class="application-answer-alternative">{v}</span></label></li>'
            for v in ("LangChain", "LlamaIndex", "OpenAI API", "Anthropic API")
        )
        + "</ul></div></li>",
        "</ul></div>",
        '<div class="application-additional eeo-section"><h4>U.S. Equal Employment Opportunity information</h4><ul>'
        '<li class="application-question"><label><div class="application-label">Gender</div>'
        '<div class="application-field"><select name="eeo[gender]"><option value="">Select ...</option>'
        "<option>Male</option><option>Female</option><option>Decline to self-identify</option></select></div>"
        "</label></li></ul></div>",
        '<li class="application-question"><label><input type="checkbox" name="consent[store]" value="1" required> '
        "I agree to the privacy notice and consent to Acme storing my data.</label></li>",
        widget,
        '<div id="h-captcha" class="h-captcha" data-sitekey="test" data-size="invisible"></div>',
        '<button type="submit" class="postings-btn template-btn-submit" id="btn-submit" data-qa="btn-submit">'
        "Submit application</button></form></div>",
        '<script src="/captcha/hcaptcha/1/api.js"></script>',
    ]
    script = AUTOCLICK_JS
    if variant == "captcha":
        script += ("document.getElementById('application-form').addEventListener('submit', ev => {"
                   f"ev.preventDefault(); {HCAPTCHA_CHALLENGE} }});")
    if variant == "autoclick":
        script += "autoClickWhenReady('#application-form', '#btn-submit');"
    return "".join(body), script


ASHBY_IDS = {"phone": "a1b2c3d4-phone", "linkedin": "a1b2c3d4-linkedin", "location": "a1b2c3d4-location",
             "sponsorship": "a1b2c3d4-sponsor", "source": "a1b2c3d4-source", "areas": "a1b2c3d4-areas",
             "start": "a1b2c3d4-start", "why": "a1b2c3d4-why", "consent": "a1b2c3d4-consent"}


def _ashby_checks(path: str, label: str, *, required: bool) -> str:
    opts = "".join(
        f'<div class="ashby-application-form-input-checkbox-group-option"><span><input type="checkbox" '
        f'id="{path}-{i}" name="{v}"></span><label for="{path}-{i}" '
        f'class="ashby-application-form-input-checkbox-group-option-label">{v}</label></div>'
        for i, v in enumerate(("Yes", "No")))
    req = " _required_q1" if required else ""
    return (f'<div data-field-path="{path}"><fieldset class="ashby-application-form-input-checkbox-group">'
            f'<label class="ashby-application-form-question-title{req}" for="{path}">{label}</label>{opts}'
            f'<p class="ashby-application-form-field-error"></p></fieldset></div>')


def ashby_form(variant: str) -> tuple[str, str]:
    ids = ASHBY_IDS

    def entry(inner: str) -> str:
        return f'<div class="ashby-application-form-field-entry">{inner}<p class="ashby-application-form-field-error"></p></div>'

    def title(for_id: str, text: str, required: bool = True) -> str:
        star = '<span class="_required_">*</span>' if required else ""
        return f'<label class="ashby-application-form-question-title" for="{for_id}">{text}{star}</label>'

    loc = _combo(ids["location"], "Location", ["Karachi, Pakistan", "Karachi, Sindh",
                                                "Berlin, Germany"], async_=True)
    body = [
        '<style>._required_q1::after{content:"*";color:#b00}'
        "._input_{position:absolute;width:1px;height:1px;clip:rect(0 0 0 0);overflow:hidden}</style>",
        '<div id="root"><div class="ashby-job-posting-right-pane"><h1>Senior LLM Engineer</h1>',
        '<div class="ashby-application-form-container" id="form-container"><form id="ashby-form" onsubmit="return false">',
        entry(title("_systemfield_name", "Name") + '<input id="_systemfield_name" name="_systemfield_name" type="text" required placeholder="Type here...">'),
        entry(title("_systemfield_email", "Email") + '<input id="_systemfield_email" name="_systemfield_email" type="email" required>'),
        entry(title("_systemfield_resume", "Resume") + '<button type="button" class="_uploadButton_">Upload File</button>'
              '<input id="_systemfield_resume" name="_systemfield_resume" type="file" required style="opacity:0;width:1px;height:1px">'),
        entry(title(ids["phone"], "Phone number") + f'<input id="{ids["phone"]}" name="{ids["phone"]}" type="tel" required>'),
        entry(title(ids["linkedin"], "LinkedIn Profile", False) + f'<input id="{ids["linkedin"]}" name="{ids["linkedin"]}" type="url">'),
        f'<div class="ashby-application-form-field-entry">{loc}</div>',
        # As on jobs.ashbyhq.com (Dec 2026): untyped option buttons with aria-pressed, a visually hidden
        # checkbox without id/required inside the widget, and "required" only as a class on the title (the
        # asterisk is CSS).
        entry(f'<label class="ashby-application-form-question-title _required_q1" for="{ids["sponsorship"]}">'
              "Will you now or in the future require visa sponsorship?</label>"
              '<div class="_yesno_ ashby-application-form-input-yesno">'
              '<button class="_option_ ashby-application-form-input-yesno-option" aria-pressed="false" '
              'data-option="yes">Yes</button><button class="_option_ ashby-application-form-input-yesno-option" '
              'aria-pressed="false" data-option="no">No</button>'
              f'<input type="checkbox" class="_input_" tabindex="-1" name="{ids["sponsorship"]}"></div>'),
        '<div class="ashby-application-form-field-entry"><fieldset><legend>How did you hear about us?<span>*</span></legend>'
        + "".join(f'<label><input type="radio" name="{ids["source"]}" value="{v}" required> {v}</label>'
                  for v in ("LinkedIn", "Company website", "Referral", "Other")) + "</fieldset></div>",
        '<div class="ashby-application-form-field-entry"><fieldset><legend>Which areas interest you?</legend>'
        + "".join(f'<label><input type="checkbox" name="{ids["areas"]}" value="{v}"> {v}</label>'
                  for v in ("Agents", "Evaluation", "Infrastructure")) + "</fieldset></div>",
        # Ashby checkbox groups: a fieldset (no field-entry class) whose checkboxes are named after their option,
        # so two questions share the names "Yes" / "No"; "required" is only a class on the title.
        _ashby_checks("reloc-path", "Are you willing to relocate to Berlin?", required=True),
        _ashby_checks("evals-path", "Have you built LLM evaluation pipelines?", required=False),
        entry(title(ids["start"], "Earliest start date") + f'<input id="{ids["start"]}" name="{ids["start"]}" type="date" required>'),
        entry(title(ids["why"], "Why do you want to work at Acme?") + f'<textarea id="{ids["why"]}" name="{ids["why"]}" required></textarea>'),
        entry(f'<label><input type="checkbox" id="{ids["consent"]}" name="{ids["consent"]}" required> '
              "I agree to the processing of my data per the privacy policy</label>"),
        '<button type="submit" class="ashby-application-form-submit-button">Submit Application</button>',
        "</form></div></div></div>",
        RECAPTCHA_BADGE,
    ]
    script = COMBO_JS + f"""
initCombos();
const IDS = {json.dumps(ids)};
const SLOW_UPLOAD = {json.dumps(variant == "slow_upload")};
let uploading = false;
document.getElementById('_systemfield_resume').addEventListener('change', ev => {{
  // Ashby shows the file name with a spinner while it uploads, and ignores Submit until it is done.
  const entry = ev.target.closest('.ashby-application-form-field-entry');
  entry.querySelectorAll('.ashby-application-form-input-file-item').forEach(n => n.remove());
  const item = document.createElement('div'); item.className = 'ashby-application-form-input-file-item';
  item.innerHTML = (SLOW_UPLOAD ? '<svg class="loadingSvg" width="12" height="12"></svg>' : '') + '<span>' + ev.target.files[0].name + '</span>';
  entry.appendChild(item);
  if (SLOW_UPLOAD) {{ uploading = true; setTimeout(() => {{ uploading = false; item.querySelector('svg').remove(); }}, 2500); }}
}});
document.querySelectorAll('._yesno_').forEach(g => g.querySelectorAll('button').forEach(b => b.addEventListener('click', ev => {{
  ev.preventDefault();  // untyped buttons inside this mock's <form> would otherwise submit it (Ashby has no <form>)
  g.querySelectorAll('button').forEach(x => {{ x.classList.remove('_active_'); x.setAttribute('aria-pressed', 'false'); }});
  b.classList.add('_active_'); b.setAttribute('aria-pressed', 'true');
  const cb = g.querySelector('input[type=checkbox]'); cb.checked = b.textContent === 'Yes'; cb.dataset.answered = b.textContent;
}})));
document.getElementById('ashby-form').addEventListener('submit', async () => {{
  const f = document.getElementById('ashby-form');
  if (uploading) return;  // silently ignored, as on Ashby
  if (!f.checkValidity()) {{ f.reportValidity(); return; }}
  const fd = new FormData(f);
  const ynBox = document.querySelector('input[name="' + IDS.sponsorship + '"]');
  const yn = ynBox.dataset.answered;
  if (!yn) {{ ynBox.closest('.ashby-application-form-field-entry').querySelector('.ashby-application-form-field-error')
    .textContent = 'This field is required'; return; }}
  fd.set(IDS.sponsorship, yn);
  fd.delete('Yes'); fd.delete('No');
  for (const fs of document.querySelectorAll('fieldset.ashby-application-form-input-checkbox-group')) {{
    const path = fs.parentElement.dataset.fieldPath;
    const picked = [...fs.querySelectorAll('input:checked')].map(c => fs.querySelector('label[for="' + c.id + '"]').textContent);
    if (!picked.length && fs.querySelector('._required_q1')) {{
      fs.querySelector('.ashby-application-form-field-error').textContent = 'This field is required'; return; }}
    if (picked.length) fd.set(path, picked.join(','));
  }}
  const loc = document.querySelector('input[name="' + IDS.location + '"]'); fd.set(IDS.location, loc.value);
  const btn = document.querySelector('.ashby-application-form-submit-button'); btn.textContent = 'Submitting...';
  const r = await fetch('/ashby/api/submit?variant={variant}', {{method: 'POST', body: fd}});
  const data = await r.json();
  if (data.ok) {{ document.getElementById('form-container').innerHTML =
      '<div class="ashby-application-form-success-container"><h2>Application submitted</h2>' +
      '<p>Thanks for applying to Acme! We will be in touch if there is a fit.</p></div>'; return; }}
  btn.textContent = 'Submit Application';
  Object.entries(data.errors || {{}}).forEach(([k, v]) => {{ const el = document.getElementById(k);
    if (el) {{ el.setAttribute('aria-invalid', 'true'); el.closest('.ashby-application-form-field-entry')
      .querySelector('.ashby-application-form-field-error').textContent = v; }} }});
}});
"""
    return "".join(body), script


def workable_form() -> str:
    def fld(key: str, label: str, typ: str = "text", required: bool = True) -> str:
        return (f'<div data-ui="{key}-field" class="styles--field"><label for="{key}">{label}'
                f'{"<span>*</span>" if required else ""}</label><input id="{key}" name="{key}" type="{typ}" '
                f'data-ui="{key}" {"required" if required else ""}></div>')

    return (
        '<h1>ML Engineer</h1><form data-ui="application-form">'
        + fld("firstname", "First name") + fld("lastname", "Last name") + fld("email", "Email", "email")
        + fld("phone", "Phone", "tel", False)
        + '<div data-ui="resume-field"><label for="resume">Resume<span>*</span></label>'
        '<input id="resume" name="resume" type="file" data-ui="resume" required></div>'
        '<div data-ui="cover_letter-field"><label for="cover_letter">Cover letter</label>'
        '<textarea id="cover_letter" name="cover_letter"></textarea></div>'
        '<div data-ui="QA_1234"><label for="QA_1234">Do you have the right to work in the UK?<span>*</span></label>'
        '<select id="QA_1234" name="QA_1234" required><option value="">Select</option><option>Yes</option>'
        "<option>No</option></select></div>"
        '<button type="submit" data-ui="apply-button">Submit application</button></form>'
        '<iframe title="Widget containing a Cloudflare security challenge" width="300" height="65" '
        'src="/captcha/turnstile/challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile"></iframe>'
    )


def generic_form(action: str) -> str:
    return (
        "<h1>Careers at Example Labs — Python Engineer</h1>"
        f'<form method="POST" action="{action}" enctype="multipart/form-data">'
        '<div class="form-group"><label for="fullname">Full name *</label><input id="fullname" name="fullname" required></div>'
        '<div class="form-group"><label for="mail">E-mail address *</label><input id="mail" name="mail" type="email" required></div>'
        '<div class="form-group"><label for="cv">Upload your CV *</label><input id="cv" name="cv" type="file" required></div>'
        '<div class="form-group"><label for="relocate">Are you willing to relocate to Amsterdam? *</label>'
        '<select id="relocate" name="relocate" required><option value="">Please select</option><option>Yes</option><option>No</option></select></div>'
        '<div class="form-group"><label for="salary">Salary expectation (EUR)</label><input id="salary" name="salary"></div>'
        '<button type="submit">Apply</button></form>'
    )


class MockATS:
    def __init__(self) -> None:
        self.submissions: list[dict[str, Any]] = []
        self.requests: list[str] = []
        self.app = Starlette(routes=self._routes())
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    # -- lifecycle --------------------------------------------------------------------------------
    def start(self) -> MockATS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(self.app, log_level="warning", lifespan="off", access_log=False)
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)

    def reset(self) -> None:
        self.submissions.clear()
        self.requests.clear()

    def url(self, path: str) -> str:
        return self.base_url + path

    # -- helpers ------------------------------------------------------------------------------------
    async def _record(self, request: Request, ats: str, variant: str, accepted: bool) -> dict[str, Any]:
        form = await request.form()
        fields: dict[str, Any] = {}
        files: dict[str, Any] = {}
        for key in dict.fromkeys(form.keys()):
            values = form.getlist(key)
            texts = [v for v in values if isinstance(v, str)]
            for v in values:
                if isinstance(v, UploadFile) and v.filename:
                    content = await v.read()
                    files[key] = {"filename": v.filename, "size": len(content), "content_type": v.content_type}
            if texts:
                fields[key] = texts[0] if len(texts) == 1 else texts
        entry = {"ats": ats, "variant": variant, "fields": fields, "files": files, "accepted": accepted}
        self.submissions.append(entry)
        return entry

    def _routes(self) -> list[Route]:
        return [
            Route("/greenhouse/{co}/jobs/{jid}", self.gh_get),
            Route("/greenhouse/{co}/jobs/{jid}/submit", self.gh_post, methods=["POST"]),
            Route("/greenhouse/{co}/jobs/{jid}/confirmation", self.gh_confirmation),
            Route("/greenhouse/{co}/jobs/{jid}/verify", self.gh_verify, methods=["POST"]),
            Route("/gh-embed/job_app", self.gh_embed_get),
            Route("/gh-embed/submit", self.gh_embed_post, methods=["POST"]),
            Route("/careers/{co}", self.careers_with_iframe),
            Route("/lever/{co}/{jid}/apply", self.lever_get),
            Route("/lever/{co}/{jid}/apply", self.lever_post, methods=["POST"]),
            Route("/lever/{co}/{jid}/thanks", self.lever_thanks),
            Route("/ashby/{org}/{jid}/application", self.ashby_get),
            Route("/ashby/api/submit", self.ashby_post, methods=["POST"]),
            Route("/workable/{co}/j/{jid}/apply/", self.workable_get),
            Route("/workday/{co}/login", self.workday_login),
            Route("/generic/apply", self.generic_get),
            Route("/generic/apply", self.generic_post, methods=["POST"]),
            Route("/captcha/{rest:path}", self.captcha_asset),
            Route("/blocked/{rest:path}", self.blocked),
        ]

    # -- Greenhouse (new job boards) -------------------------------------------------------------
    async def gh_get(self, request: Request) -> HTMLResponse:
        p = request.path_params
        variant = request.query_params.get("variant", "success")
        body, script = greenhouse_form(f"/greenhouse/{p['co']}/jobs/{p['jid']}/submit?variant={variant}", variant)
        return _page("Job Application for AI Engineer at Acme", body, script)

    async def gh_post(self, request: Request):  # noqa: ANN201
        p = request.path_params
        variant = request.query_params.get("variant", "success")
        self.requests.append(f"POST greenhouse {variant}")
        if variant == "validation":
            await self._record(request, "greenhouse", variant, accepted=False)
            body, script = greenhouse_form(
                f"/greenhouse/{p['co']}/jobs/{p['jid']}/submit?variant={variant}", variant,
                errors={"email": "Enter a valid email address", "phone": "Phone number is invalid"},
            )
            return _page("Job Application for AI Engineer at Acme", body, script)
        if variant == "mfa":
            await self._record(request, "greenhouse", variant, accepted=False)
            return _page("Verify your email", (
                "<h2>Confirm your application</h2><p>We sent an 8-character security code to your email. "
                "Enter it below to submit your application.</p><form><label for='security_code'>Security code"
                "</label><input id='security_code' name='security_code' autocomplete='one-time-code'>"
                "<button type='submit'>Submit application</button></form>"))
        if variant == "uncertain":
            await self._record(request, "greenhouse", variant, accepted=False)
            return _page("Processing", "<h2>Processing</h2><p>Please wait while we process your request.</p>")
        if variant == "slow":
            await asyncio.sleep(3)
        await self._record(request, "greenhouse", variant, accepted=True)
        return RedirectResponse(f"/greenhouse/{p['co']}/jobs/{p['jid']}/confirmation", status_code=303)

    async def gh_verify(self, request: Request) -> JSONResponse:
        code = request.query_params.get("code", "")
        self.requests.append(f"POST verify {'ok' if code == MOCK_EMAIL_CODE else 'wrong'}")
        return JSONResponse({"ok": code == MOCK_EMAIL_CODE})

    async def gh_confirmation(self, request: Request) -> HTMLResponse:
        return _page("Application confirmation", (
            '<div class="confirmation"><h1>Thank you for applying.</h1><p>Your application has been received. '
            "If your application seems like a good fit for the position we will contact you soon.</p></div>"))

    # -- Greenhouse legacy embed -------------------------------------------------------------------
    async def gh_embed_get(self, request: Request) -> HTMLResponse:
        variant = request.query_params.get("variant", "success")
        body = (
            '<div id="grnhse_app"><form id="application_form" method="POST" action="/gh-embed/submit?variant='
            f'{variant}" enctype="multipart/form-data">'
            '<div class="field"><label>First Name <span class="asterisk">*</span><br>'
            '<input type="text" id="first_name" name="job_application[first_name]" required></label></div>'
            '<div class="field"><label>Last Name <span class="asterisk">*</span><br>'
            '<input type="text" id="last_name" name="job_application[last_name]" required></label></div>'
            '<div class="field"><label>Email <span class="asterisk">*</span><br>'
            '<input type="text" id="email" name="job_application[email]" required></label></div>'
            '<div class="field" id="resume_fieldset"><label for="resume">Resume/CV <span class="asterisk">*</span></label>'
            '<input type="file" id="resume" name="job_application[resume]" required></div>'
            '<div class="field"><label>Are you willing to relocate? <span class="asterisk">*</span><br>'
            '<select name="job_application[answers_attributes][0][boolean_value]" required><option value="">--</option>'
            '<option value="1">Yes</option><option value="0">No</option></select></label>'
            '<input type="hidden" name="job_application[answers_attributes][0][question_id]" value="98765"></div>'
            '<input type="submit" id="submit_app" value="Submit Application"></form></div>'
        )
        return _page("Greenhouse embed", body)

    async def gh_embed_post(self, request: Request) -> HTMLResponse:
        variant = request.query_params.get("variant", "success")
        self.requests.append(f"POST gh-embed {variant}")
        await self._record(request, "greenhouse_embed", variant, accepted=True)
        return _page("Thanks", "<div id='application_confirmation'><h2>Thank you for applying</h2>"
                               "<p>Your application to Acme has been submitted.</p></div>")

    async def careers_with_iframe(self, request: Request) -> HTMLResponse:
        variant = request.query_params.get("variant", "success")
        return _page("Acme careers", (
            "<h1>Acme careers</h1><nav><a href='/'>Home</a></nav><p>Join our team.</p>"
            f'<iframe id="grnhse_iframe" width="100%" height="900" src="/gh-embed/job_app?for=acme&token=123&variant={variant}">'
            "</iframe>"))

    # -- Lever -----------------------------------------------------------------------------------
    async def lever_get(self, request: Request) -> HTMLResponse:
        p = request.path_params
        variant = request.query_params.get("variant", "success")
        body, script = lever_form(f"/lever/{p['co']}/{p['jid']}/apply?variant={variant}", variant)
        return _page("Acme - Applied AI Engineer", body, script)

    async def lever_post(self, request: Request):  # noqa: ANN201
        p = request.path_params
        variant = request.query_params.get("variant", "success")
        self.requests.append(f"POST lever {variant}")
        if variant == "validation":
            await self._record(request, "lever", variant, accepted=False)
            body, script = lever_form(f"/lever/{p['co']}/{p['jid']}/apply?variant={variant}", variant,
                                      errors={"phone": "Please enter a valid phone number"})
            return _page("Acme - Applied AI Engineer", body, script)
        if variant == "slow":
            await asyncio.sleep(3)
        await self._record(request, "lever", variant, accepted=True)
        return RedirectResponse(f"/lever/{p['co']}/{p['jid']}/thanks", status_code=303)

    async def lever_thanks(self, request: Request) -> HTMLResponse:
        return _page("Acme", "<div class='template-thanks'><h3>Application submitted!</h3>"
                             "<p>Thanks for applying to Acme. We'll review your application shortly.</p></div>")

    # -- Ashby ---------------------------------------------------------------------------------------
    async def ashby_get(self, request: Request) -> HTMLResponse:
        body, script = ashby_form(request.query_params.get("variant", "success"))
        return _page("Senior LLM Engineer @ Acme", body, script)

    async def ashby_post(self, request: Request) -> JSONResponse:
        variant = request.query_params.get("variant", "success")
        self.requests.append(f"POST ashby {variant}")
        if variant == "validation":
            await self._record(request, "ashby", variant, accepted=False)
            return JSONResponse({"ok": False, "errors": {ASHBY_IDS["phone"]: "Phone number is not valid"}})
        if variant == "slow":
            await asyncio.sleep(3)
        await self._record(request, "ashby", variant, accepted=True)
        return JSONResponse({"ok": True})

    # -- others -----------------------------------------------------------------------------------------
    async def workable_get(self, request: Request) -> HTMLResponse:
        return _page("ML Engineer - Acme", workable_form())

    async def workday_login(self, request: Request) -> HTMLResponse:
        return _page("Sign In", (
            "<h2>Sign In</h2><form><label for='email'>Email Address</label><input id='email' type='email'>"
            "<label for='password'>Password</label><input id='password' type='password'>"
            "<button type='button' data-automation-id='signInSubmitButton'>Sign In</button></form>"
            "<a data-automation-id='createAccountLink' href='#'>Create Account</a> <a href='#'>Forgot your password?</a>"))

    async def generic_get(self, request: Request) -> HTMLResponse:
        variant = request.query_params.get("variant", "success")
        body = generic_form(f"/generic/apply?variant={variant}")
        if variant == "cookies":  # a full-screen consent wall over the form: the submit click can't get through
            body = body.replace("</form>", "<input type='hidden' id='cookie_choice' name='cookie_choice' value='none'>"
                                "</form>") + (
                "<div id='cookie-wall' style='position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:999'>"
                "<div class='cookie-consent' role='dialog' style='position:absolute;bottom:0;left:0;right:0;"
                "background:#fff;padding:16px'><p>We use cookies to improve your experience and for tracking.</p>"
                "<button id='accept' onclick=\"pick('accepted')\">Accept all cookies</button> "
                "<button id='reject' onclick=\"pick('rejected')\">Reject all</button></div></div>"
                "<script>function pick(v){document.getElementById('cookie_choice').value=v;"
                "document.getElementById('cookie-wall').remove();}</script>")
        return _page("Python Engineer", body)

    async def generic_post(self, request: Request) -> HTMLResponse:
        variant = request.query_params.get("variant", "success")
        self.requests.append(f"POST generic {variant}")
        if variant == "blocked":  # a WAF rejecting the POST (Cloudflare's block page)
            await self._record(request, "generic", variant, accepted=False)
            return HTMLResponse(
                "<html><head><title>Attention Required! | Cloudflare</title></head><body>"
                "<h1>Sorry, you have been blocked</h1><h2>You are unable to access example.com</h2>"
                "<p>Cloudflare Ray ID: 8f1e2d3c4b5a6978</p></body></html>", status_code=403)
        await self._record(request, "generic", variant, accepted=True)
        return _page("Received", "<h2>We've received your application</h2><p>Our team will be in touch.</p>")

    async def blocked(self, request: Request) -> HTMLResponse:
        """SmartRecruiters' bot-protection page (Dec 2026), served instead of the job / apply page."""
        self.requests.append(f"GET blocked {request.path_params['rest']}")
        return HTMLResponse(
            "<html><head><title>SmartRecruiters</title></head><body><h2>Access is temporarily restricted</h2>"
            "<p>We detected unusual activity from your device or network.</p><p>Reasons may include:</p><ul>"
            "<li>Rapid taps or clicks</li><li>JavaScript disabled or not working</li>"
            "<li>Automated (bot) activity on your network</li><li>Use of developer or inspection tools</li></ul>"
            "<p>Need help? <a href='#'>Submit feedback.</a></p><p>ID: c102bab2-9c9e-0fd0</p></body></html>")

    async def captcha_asset(self, request: Request):  # noqa: ANN201
        rest = request.path_params["rest"]
        if rest.endswith(".js"):
            return HTMLResponse("/* captcha stub */", media_type="application/javascript")
        label = "I'm not a robot" if "anchor" in rest else "Select all images with traffic lights"
        return HTMLResponse(f"<html><body><p>{label}</p></body></html>")
