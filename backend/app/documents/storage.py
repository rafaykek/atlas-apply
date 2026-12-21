"""Where generated documents live and how they are written.

Layout: ``<data_dir>/documents/app-<application_id>-<company-slug>/<kind>-v<version>/<Name>-<Kind>.<ext>``
(or ``job-<job_id>-<company-slug>`` when there is no application yet). ``Document.files`` stores paths
RELATIVE to ``settings.data_dir`` so the data directory can move (Docker volume, backup restore).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from app.config import get_settings
from app.documents.formatting import slugify
from app.documents.render import (
    LetterContent,
    cv_to_docx,
    cv_to_markdown,
    letter_to_docx,
    letter_to_markdown,
    render_letter_html,
)
from app.profile.schema import Basics, CVData

log = logging.getLogger("atlas.documents")

FILE_KIND_LABELS = {
    "tailored_cv": "CV",
    "master_cv": "CV",
    "cover_letter": "Cover-Letter",
    "motivation_letter": "Motivation-Letter",
    "technical_intro": "Technical-Introduction",
    "bio": "Bio",
    "questionnaire": "Application-Answers",
    "salary_response": "Salary-Expectations",
}


def document_dir(*, application_id: int | None = None, job_id: int | None = None, company: str | None = None,
                 kind: str = "document", version: int = 1) -> Path:
    base = get_settings().documents_dir
    company_slug = slugify(company or "company", max_len=40, default="company")
    if application_id is not None:
        parent = base / f"app-{application_id}-{company_slug}"
    elif job_id is not None:
        parent = base / f"job-{job_id}-{company_slug}"
    else:
        parent = base / "general"
    d = parent / f"{slugify(kind, default='document')}-v{version}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def relative_to_data(path: Path) -> str:
    data_dir = get_settings().data_dir.resolve()
    try:
        return str(path.resolve().relative_to(data_dir))
    except ValueError:  # pragma: no cover - only if documents_dir is outside data_dir
        return str(path.resolve())


def absolute_from_data(rel: str) -> Path:
    """Resolve a stored relative path, refusing anything that escapes the data directory."""
    data_dir = get_settings().data_dir.resolve()
    p = (data_dir / rel).resolve()
    if data_dir not in p.parents and p != data_dir:
        raise ValueError(f"path escapes data dir: {rel}")
    return p


def file_stem(name: str, kind: str) -> str:
    person = "-".join(w for w in slugify(name, max_len=60, default="candidate").split("-")).title()
    return f"{person}-{FILE_KIND_LABELS.get(kind, slugify(kind).title())}"


def write_cv_files(cv: CVData, directory: Path, *, kind: str = "tailored_cv", theme: str = "classic",
                   formats: tuple[str, ...] = ("pdf", "docx", "md"), priorities: dict[str, int] | None = None,
                   max_pages: int = 2) -> tuple[dict[str, str], dict]:
    """Fit and render the CV into ``directory``. Returns (files relative to data_dir, render info).

    The PDF is laid out first (``fit.fit_cv_pdf``: which optional bullets to keep — ``priorities`` maps
    highlight id → 1/2/3 — and which spacing fills the pages); the DOCX and Markdown then carry exactly the
    same content. ``info["cv"]`` is the CV as rendered. PDF failures (e.g. Chromium missing) are reported in
    ``info["errors"]`` instead of raising, so the DOCX/Markdown versions are still produced (full content)."""
    from app.documents.fit import fit_cv_pdf
    from app.documents.pdf import PdfRenderError

    directory.mkdir(parents=True, exist_ok=True)
    stem = file_stem(cv.basics.name, kind)
    files: dict[str, str] = {}
    info: dict = {"errors": [], "cv": cv}
    if "pdf" in formats:
        pdf = directory / f"{stem}.pdf"
        try:
            fit = fit_cv_pdf(cv, pdf, priorities=priorities, theme=theme, max_pages=max_pages)
            files["pdf"] = relative_to_data(pdf)
            cv = fit.cv
            info.update(cv=cv, pages=fit.layout.pages, density=fit.density, last_page_fill=fit.layout.fill,
                        cut=[c.label for c in fit.cuts], cut_ids=[c.highlight_id or c.item_id for c in fit.cuts],
                        renders=fit.renders, fit_trace=fit.trace)
        except PdfRenderError as exc:
            log.warning("PDF rendering failed: %s", exc)
            info["errors"].append(f"pdf: {exc}")
    if "md" in formats:
        md = directory / f"{stem}.md"
        md.write_text(cv_to_markdown(cv), encoding="utf-8")
        files["md"] = relative_to_data(md)
    if "docx" in formats:
        try:
            files["docx"] = relative_to_data(cv_to_docx(cv, directory / f"{stem}.docx"))
        except Exception as exc:  # noqa: BLE001
            log.exception("DOCX rendering failed")
            info["errors"].append(f"docx: {exc}")
    return files, info


def write_letter_files(letter: LetterContent, basics: Basics, directory: Path, *, theme: str = "classic",
                       formats: tuple[str, ...] = ("pdf", "docx", "md")) -> tuple[dict[str, str], dict]:
    from app.documents.pdf import PdfRenderError, html_to_pdf_fitted

    directory.mkdir(parents=True, exist_ok=True)
    stem = file_stem(basics.name, letter.kind)
    files: dict[str, str] = {}
    info: dict = {"errors": []}
    if "md" in formats:
        md = directory / f"{stem}.md"
        md.write_text(letter_to_markdown(letter, basics), encoding="utf-8")
        files["md"] = relative_to_data(md)
    if "docx" in formats:
        try:
            files["docx"] = relative_to_data(letter_to_docx(letter, basics, directory / f"{stem}.docx"))
        except Exception as exc:  # noqa: BLE001
            log.exception("DOCX rendering failed")
            info["errors"].append(f"docx: {exc}")
    if "pdf" in formats:
        pdf = directory / f"{stem}.pdf"
        try:
            pages, used = html_to_pdf_fitted(
                [render_letter_html(letter, basics, theme=theme),
                 render_letter_html(letter, basics, theme=theme, density="compact")],
                pdf, max_pages=1 if letter.is_letter else 2,
            )
            files["pdf"] = relative_to_data(pdf)
            info.update(pages=pages, density="compact" if used else "normal")
        except PdfRenderError as exc:
            log.warning("PDF rendering failed: %s", exc)
            info["errors"].append(f"pdf: {exc}")
    return files, info


def preferred_upload(files: dict[str, str]) -> str | None:
    """File to upload to an ATS: PDF, else DOCX."""
    return files.get("pdf") or files.get("docx")


DocFormat = Literal["pdf", "docx", "md"]
