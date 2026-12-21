"""ATS adapters: URL normalisation (job page → application form), DOM landmarks and submit buttons for
Greenhouse (new job-boards + legacy boards/embed), Lever, Ashby, Workable, Workday and a generic
label-based fallback.

Adapter choice: the ``method`` (SubmissionMethod) when it names an ATS, else the URL host, else DOM
signatures (``detect_from_dom``), else generic. Selectors are deliberately layered — ATS-specific
landmarks first, then semantic fallbacks (``button[type=submit]``, accessible names) — so small markup
changes degrade to the generic path instead of failing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse, urlunparse


@dataclass(frozen=True)
class Adapter:
    name: str
    label: str
    hosts: tuple[str, ...] = ()
    form_selectors: tuple[str, ...] = ("form",)
    container_selector: str = ".form-group, .field, .form-field, fieldset, li, p, div"
    label_selector: str = "label, legend, .label"
    submit_selectors: tuple[str, ...] = ()
    signatures: tuple[str, ...] = ()
    requires_account: bool = False
    # Set when the portal turns automated browsers away (bot protection): Atlas Apply doesn't open it at all — getting
    # around bot protection is out of scope — and the user applies via the link with the prepared documents.
    automation_blocked: str | None = None

    def matches_host(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def form_url(self, url: str) -> str:
        return url


GENERIC_SUBMITS = (
    "button[type=submit]:visible",
    "input[type=submit]:visible",
    "button:visible:text-matches('^\\s*(submit|send)( my)? application\\s*$', 'i')",
    "button:visible:text-matches('^\\s*(submit|apply|apply now|send)\\s*$', 'i')",
)


class _Lever(Adapter):
    def form_url(self, url: str) -> str:
        p = urlparse(url)
        parts = [x for x in p.path.split("/") if x]
        if self.matches_host(url) and len(parts) == 2:  # /<company>/<posting-id>
            return urlunparse(p._replace(path=f"/{parts[0]}/{parts[1]}/apply"))
        return url


class _Ashby(Adapter):
    def form_url(self, url: str) -> str:
        p = urlparse(url)
        parts = [x for x in p.path.split("/") if x]
        if self.matches_host(url) and len(parts) == 2:  # /<org>/<job-id>
            return urlunparse(p._replace(path=f"/{parts[0]}/{parts[1]}/application"))
        return url


class _Workable(Adapter):
    def form_url(self, url: str) -> str:
        p = urlparse(url)
        if self.matches_host(url) and re.search(r"/j/[^/]+/?$", p.path):
            return urlunparse(p._replace(path=p.path.rstrip("/") + "/apply/"))
        return url


GREENHOUSE = Adapter(
    name="greenhouse",
    label="Greenhouse",
    hosts=("greenhouse.io",),
    form_selectors=("#application-form", "#application_form", "form[action*='job_application']", "form"),
    container_selector=".field, .text-input-wrapper, .input-wrapper, .select__container, .file-upload, "
    ".checkbox, fieldset, .question",
    label_selector="label, legend, .label, .upload-label",
    submit_selectors=("#submit_app", "#application-form button[type=submit]", "button:has-text('Submit application')"),
    signatures=("#application_form", "#application-form", "#grnhse_app", "#grnhse_iframe"),
)
LEVER = _Lever(
    name="lever",
    label="Lever",
    hosts=("lever.co",),
    form_selectors=("#application-form", "form.application-form", "form[action*='/apply']", "form"),
    container_selector=".application-question, li, fieldset",
    label_selector=".application-label, label, legend",
    submit_selectors=("#btn-submit", "button[data-qa='btn-submit']", "button.template-btn-submit"),
    signatures=(".application-question", "#btn-submit", "[data-qa='btn-submit']"),
)
ASHBY = _Ashby(
    name="ashby",
    label="Ashby",
    hosts=("ashbyhq.com",),
    form_selectors=(".ashby-application-form-container", "form"),
    container_selector=".ashby-application-form-field-entry, fieldset",
    label_selector=".ashby-application-form-question-title, label, legend",
    submit_selectors=("button.ashby-application-form-submit-button", "button:has-text('Submit Application')"),
    signatures=(".ashby-application-form-field-entry", "[id^='_systemfield_']"),
)
WORKABLE = _Workable(
    name="workable",
    label="Workable",
    hosts=("workable.com",),
    form_selectors=("form[data-ui='application-form']", "form"),
    container_selector="[data-ui$='-field'], [data-ui^='QA_'], .styles--field, fieldset, div",
    label_selector="label, legend",
    submit_selectors=("button[data-ui='apply-button']", "button:has-text('Submit application')"),
    signatures=("[data-ui='application-form']",),
)
WORKDAY = Adapter(
    name="workday",
    label="Workday",
    hosts=("myworkdayjobs.com", "myworkdaysite.com", "workday.com"),
    signatures=("[data-automation-id='signInLink']", "[data-automation-id='applyManually']"),
    requires_account=True,
)
SMARTRECRUITERS = Adapter(
    name="smartrecruiters", label="SmartRecruiters", hosts=("smartrecruiters.com",),
    # Dec 2026: every job and oneclick-ui apply page answered an automated browser with "Access is temporarily
    # restricted … Automated (bot) activity on your network".
    automation_blocked="SmartRecruiters blocks automated browsers",
)
GENERIC = Adapter(name="generic_form", label="the company site")

ADAPTERS: dict[str, Adapter] = {
    a.name: a for a in (GREENHOUSE, LEVER, ASHBY, WORKABLE, WORKDAY, SMARTRECRUITERS, GENERIC)
}


def get_adapter(method: str | None, url: str | None = None) -> Adapter:
    if method and method in ADAPTERS:
        return ADAPTERS[method]
    if url:
        for adapter in ADAPTERS.values():
            if adapter.hosts and adapter.matches_host(url):
                return adapter
    return GENERIC


def detect_from_dom(frame: Any) -> Adapter | None:
    """Identify the ATS of an unknown host from DOM landmarks (custom domains, embeds)."""
    for adapter in (GREENHOUSE, LEVER, ASHBY, WORKABLE, WORKDAY):
        for sel in adapter.signatures:
            try:
                if frame.locator(sel).count():
                    return adapter
            except Exception:  # noqa: BLE001
                continue
    return None


def submit_candidates(adapter: Adapter) -> tuple[str, ...]:
    return tuple(adapter.submit_selectors) + GENERIC_SUBMITS
