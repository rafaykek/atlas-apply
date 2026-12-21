"""HTML → PDF with Playwright Chromium (sync API).

Robustness choices
* Launch-per-session: each ``pdf_session()`` starts Playwright + Chromium, renders one or more documents
  and shuts everything down. Playwright's sync objects are bound to the thread that created them, so a
  browser cached across the worker's thread pool would break; ~1 s of launch time per document is fine
  at our volume.
* A module-level lock serialises rendering (bounded memory, no Chromium stampede from parallel tasks).
* If the calling thread runs an asyncio loop (sync Playwright refuses to start there) the work is moved
  to a short-lived helper thread.
* Output is written to a temp file and atomically moved into place.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger("atlas.documents.pdf")


_RENDER_LOCK = threading.Lock()
RENDER_TIMEOUT_MS = 60_000


class PdfRenderError(RuntimeError):
    """Chromium unavailable or rendering failed."""


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _off_loop[T](fn: Callable[[], T]) -> T:
    """Run ``fn`` in the current thread, or in a helper thread if this thread runs an event loop."""
    if not _in_event_loop():
        return fn()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="atlas-pdf") as ex:
        return ex.submit(fn).result()


def page_count(path: str | Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(str(path)).pages)


def last_page_chars(path: str | Path) -> tuple[int, int]:
    """(characters on the last page, average characters per page) — used to judge a near-empty page."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    lengths = [len((p.extract_text() or "").strip()) for p in reader.pages]
    if not lengths:
        return 0, 0
    full = lengths[:-1] or lengths
    return lengths[-1], int(sum(full) / max(1, len(full)))


MM_TO_PT = 72 / 25.4


def last_page_fill(path: str | Path, *, top_margin_mm: float, bottom_margin_mm: float) -> tuple[int, float]:
    """(pages, fraction of the last page's text area that is used) measured from where the lowest line of
    text sits on the last page, so a page holding three skill lines reads ~0.1, not "100 characters"."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if not reader.pages:
        return 0, 0.0
    page = reader.pages[-1]
    lows: list[float] = []

    def visit(text, cm, tm, _font, _size) -> None:
        if text and text.strip():
            lows.append(tm[4] * cm[1] + tm[5] * cm[3] + cm[5])  # baseline y in page space (origin bottom-left)

    page.extract_text(visitor_text=visit)
    height = float(page.mediabox.height)
    top, bottom = top_margin_mm * MM_TO_PT, bottom_margin_mm * MM_TO_PT
    area = height - top - bottom
    if not lows or area <= 0:
        return len(reader.pages), 0.0
    used = (height - top) - (min(lows) - 3.0)  # 3 pt ≈ descender below the last baseline
    return len(reader.pages), round(max(0.0, min(1.0, used / area)), 3)


# A line marked data-fit-mm (the contact line) is kept on one line at the page's text width by shrinking its
# font by up to 15%; if it still does not fit it wraps as before. Runs on our own template, never on job content.
FIT_ONE_LINE_JS = """() => {
  for (const el of document.querySelectorAll('[data-fit-mm]')) {
    const width = parseFloat(el.dataset.fitMm);
    if (!width) continue;
    el.style.width = width + 'mm';
    el.style.whiteSpace = 'nowrap';
    const base = parseFloat(getComputedStyle(el).fontSize);
    let size = base;
    while (el.scrollWidth > el.clientWidth && size > base * 0.85) {
      size = Math.round((size - 0.1) * 100) / 100;
      el.style.fontSize = size + 'px';
    }
    if (el.scrollWidth > el.clientWidth) { el.style.fontSize = ''; el.style.whiteSpace = ''; }
    el.style.width = '';
  }
}"""


class _Renderer:
    def __init__(self, browser: Any):
        self.browser = browser

    def __call__(self, html: str, path: str | Path) -> int:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        page = self.browser.new_page()
        try:
            page.set_content(html, wait_until="load", timeout=RENDER_TIMEOUT_MS)
            page.emulate_media(media="print")
            page.evaluate(FIT_ONE_LINE_JS)
            page.pdf(
                path=str(tmp),
                format="A4",
                print_background=True,
                prefer_css_page_size=True,
                outline=False,
                tagged=True,
            )
        finally:
            page.close()
        tmp.replace(path)
        return page_count(path)


@contextmanager
def pdf_session() -> Iterator[_Renderer]:
    """Hold the render lock with a live Chromium; yields ``render(html, path) -> pages``.

    Must be used from a thread without a running asyncio loop (see ``run_pdf_job``)."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise PdfRenderError("playwright is not installed") from exc
    with _RENDER_LOCK:
        try:
            pw_cm = sync_playwright()
            pw = pw_cm.__enter__()
        except Exception as exc:  # noqa: BLE001
            raise PdfRenderError(f"could not start Playwright: {exc}") from exc
        browser = None
        try:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-gpu", "--font-render-hinting=none"])
            except PlaywrightError as exc:
                raise PdfRenderError(
                    f"Chromium is not available ({str(exc).splitlines()[0]}); run "
                    "`python -m playwright install chromium`"
                ) from exc
            yield _Renderer(browser)
        finally:
            try:
                if browser is not None:
                    browser.close()
            finally:
                pw_cm.__exit__(None, None, None)


def run_pdf_job[T](job: Callable[[_Renderer], T]) -> T:
    """Run ``job(render)`` inside a PDF session, safely from any thread."""

    def _go() -> T:
        with pdf_session() as render:
            return job(render)

    try:
        return _off_loop(_go)
    except PdfRenderError:
        raise
    except Exception as exc:  # noqa: BLE001 - normalise Playwright/IO failures
        raise PdfRenderError(f"PDF rendering failed: {exc}") from exc


def html_to_pdf(html: str, path: str | Path) -> int:
    """Render self-contained HTML to an A4 PDF at ``path``. Returns the page count."""
    return run_pdf_job(lambda render: render(html, path))


def html_to_pdf_fitted(variants: list[str], path: str | Path, *, max_pages: int = 2,
                       min_last_page_fill: float = 0.5) -> tuple[int, int]:
    """Render the first variant; if it spills onto a near-empty last page (or exceeds ``max_pages``),
    try the next (denser) variant and keep it when it saves a page.

    Returns ``(pages, index_of_variant_used)``."""
    path = Path(path)

    def job(render: _Renderer) -> tuple[int, int]:
        pages = render(variants[0], path)
        used = 0
        if len(variants) > 1 and pages > 1:
            last, avg = last_page_chars(path)
            sparse = avg > 0 and last < avg * min_last_page_fill
            if pages > max_pages or sparse:
                alt = path.with_name(path.stem + ".alt.pdf")
                alt_pages = render(variants[1], alt)
                if alt_pages < pages:
                    alt.replace(path)
                    pages, used = alt_pages, 1
                else:
                    alt.unlink(missing_ok=True)
        return pages, used

    return run_pdf_job(job)
