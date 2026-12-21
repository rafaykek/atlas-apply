"""Rendering: CV/letter → HTML, Markdown, DOCX, and (browser-marked) PDF."""

from __future__ import annotations

import docx
import pytest
from pypdf import PdfReader

from app.documents import (
    LetterContent,
    cv_to_docx,
    cv_to_markdown,
    html_to_pdf,
    letter_to_docx,
    render_cv_html,
    render_letter_html,
)
from app.documents.storage import write_cv_files
from app.profile.service import get_profile

HEADINGS = ["SUMMARY", "TECHNICAL SKILLS", "EXPERIENCE", "PROJECTS", "EDUCATION", "CERTIFICATIONS"]


def test_cv_html_and_markdown_contain_every_section():
    cv = get_profile().cv
    html = render_cv_html(cv)
    assert cv.basics.name in html and "Present" in html
    for h in HEADINGS:
        assert h.lower() in html.lower()
    md = cv_to_markdown(cv)
    assert md.startswith(f"# {cv.basics.name}")
    for e in cv.experience:
        assert e.company in md and e.title in md
        for hl in e.highlights:
            assert hl.text in md
    assert "harbourline" not in md.lower()
    assert "<script" not in render_cv_html(cv.model_copy(update={"summary": "<script>alert(1)</script>"}))


def test_cv_docx_opens_with_all_content(tmp_path):
    cv = get_profile().cv
    path = cv_to_docx(cv, tmp_path / "cv.docx")
    d = docx.Document(str(path))
    text = "\n".join(p.text for p in d.paragraphs)
    assert cv.basics.name in text
    for h in HEADINGS:
        assert h in text.upper()
    assert all(e.company in text for e in cv.experience)
    assert d.sections[0].page_width.mm == pytest.approx(210, abs=1)


def test_letter_docx_and_html(tmp_path):
    basics = get_profile().cv.basics
    letter = LetterContent(kind="cover_letter", date="7 December 2026", recipient=["Acme AI — Hiring Team"],
                           subject="Application: AI Engineer", paragraphs=["First paragraph.", "Second paragraph."])
    html = render_letter_html(letter, basics)
    assert "First paragraph." in html and basics.name in html
    d = docx.Document(str(letter_to_docx(letter, basics, tmp_path / "letter.docx")))
    assert "Second paragraph." in "\n".join(p.text for p in d.paragraphs)


@pytest.mark.browser
def test_cv_pdf_is_one_or_two_pages_with_name_and_headings(tmp_path):
    cv = get_profile().cv
    pages = html_to_pdf(render_cv_html(cv), tmp_path / "cv.pdf")
    assert 1 <= pages <= 2
    reader = PdfReader(str(tmp_path / "cv.pdf"))
    text = "\n".join(p.extract_text() or "" for p in reader.pages)
    assert cv.basics.name in text
    for h in HEADINGS:
        assert h in text
    assert len(reader.pages) == pages


@pytest.mark.browser
def test_write_cv_files_produces_pdf_docx_md(tmp_path):
    from app.config import get_settings

    directory = get_settings().documents_dir / "app-1-acme" / "cv-v1"
    files, info = write_cv_files(get_profile().cv, directory)
    assert set(files) == {"pdf", "docx", "md"} and not info["errors"]
    assert 1 <= info["pages"] <= 2
    assert all(not v.startswith("/") for v in files.values())
    assert (get_settings().data_dir / files["pdf"]).read_bytes()[:5] == b"%PDF-"


def _contact_lines(path) -> list[str]:
    text = PdfReader(str(path)).pages[0].extract_text() or ""
    return [line for line in text.splitlines() if "|" in line]


def test_contact_line_is_kept_on_one_line_when_a_small_shrink_fits(tmp_path):
    from app.documents.render import contact_items

    cv = get_profile().cv
    items = [str(i["text"]) for i in contact_items(cv.basics)]
    html_to_pdf(render_cv_html(cv, density="spacious"), tmp_path / "cv.pdf")
    lines = _contact_lines(tmp_path / "cv.pdf")
    assert len(lines) == 1 and all(item in lines[0] for item in items), lines


def test_contact_line_too_long_to_shrink_wraps_instead_of_overflowing(tmp_path):
    from app.profile.schema import Link

    cv = get_profile().cv
    links = [*cv.basics.links, Link(label="Portfolio", url="https://example.com/a-very-long-portfolio-path/projects")]
    long = cv.model_copy(update={"basics": cv.basics.model_copy(update={"links": links})})
    html_to_pdf(render_cv_html(long, density="spacious"), tmp_path / "cv.pdf")
    text = PdfReader(str(tmp_path / "cv.pdf")).pages[0].extract_text() or ""
    assert "example.com/a-very-long-portfolio-path/projects" in text.replace("\n", "")
    assert len(_contact_lines(tmp_path / "cv.pdf")) == 2  # wrapped at the normal size, nothing cut off
