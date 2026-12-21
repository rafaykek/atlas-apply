"""Document generation: CV / letter rendering (HTML→PDF, DOCX, Markdown), storage and anti-fabrication
validation. Public entry points::

    from app.documents import render_cv_html, html_to_pdf, cv_to_docx, cv_to_markdown
"""

from app.documents.pdf import PdfRenderError, html_to_pdf
from app.documents.render import (
    LetterContent,
    QAItem,
    cv_to_docx,
    cv_to_markdown,
    letter_to_docx,
    letter_to_markdown,
    render_cv_html,
    render_letter_html,
)

__all__ = [
    "LetterContent",
    "PdfRenderError",
    "QAItem",
    "cv_to_docx",
    "cv_to_markdown",
    "html_to_pdf",
    "letter_to_docx",
    "letter_to_markdown",
    "render_cv_html",
    "render_letter_html",
]
