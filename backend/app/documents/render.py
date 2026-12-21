"""CV and letter renderers: HTML (for PDF), DOCX and Markdown — same content, same order.

Design goals (ATS-friendly): one column, standard section headings, real selectable text, no tables,
images or multi-column layout. Title/date pairs use a flex row (HTML) or a right-aligned tab stop
(DOCX), both of which keep the text on one line in reading order.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, Field

from app.documents.formatting import (
    EMPLOYMENT_TYPE_LABELS,
    cert_date,
    cert_line,
    contact_items,
    display_url,
    education_dates,
    education_detail,
    fmt_range,
)
from app.profile.schema import Basics, CVData

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
THEMES = ("classic", "modern")
SECTION_TITLES = {
    "summary": "Summary",
    "skills": "Technical Skills",
    "experience": "Experience",
    "projects": "Projects",
    "education": "Education",
    "certifications": "Certifications",
}
DEFAULT_SECTION_ORDER = ["summary", "skills", "experience", "projects", "education", "certifications"]

Density = Literal["compact", "normal", "relaxed", "spacious"]
# One design at four spacings (tightest first). The CV fitter picks the one that fills the pages best; the
# fonts, colours, headings and section layout never change. margin = (top, right, bottom, left) in mm.
DENSITIES: dict[str, dict] = {
    "compact": {"margin": (10, 12.5, 9, 12.5), "font": "9.3pt", "line": "1.18", "name": "20pt", "headline": "11pt",
                "contact": "9pt", "masthead_gap": "5pt", "contact_gap": "3pt", "section_gap": "5pt", "h2": "10.2pt",
                "h2_gap": "3pt", "entry_gap": "3pt", "entry_title": "10pt", "entry_date": "9.2pt", "ul_gap": "1.5pt",
                "li_gap": "0.3pt"},
    "normal": {"margin": (13, 15, 13, 15), "font": "9.9pt", "line": "1.26", "name": "23pt", "headline": "11.6pt",
               "contact": "9.4pt", "masthead_gap": "7pt", "contact_gap": "4pt", "section_gap": "7.5pt", "h2": "10.6pt",
               "h2_gap": "4pt", "entry_gap": "5pt", "entry_title": "10.4pt", "entry_date": "9.6pt", "ul_gap": "2pt",
               "li_gap": "0.9pt"},
    "relaxed": {"margin": (14, 15.5, 14, 15.5), "font": "10.2pt", "line": "1.31", "name": "23.5pt",
                "headline": "11.9pt", "contact": "9.6pt", "masthead_gap": "9pt", "contact_gap": "4.5pt",
                "section_gap": "10pt", "h2": "10.9pt", "h2_gap": "5pt", "entry_gap": "7pt", "entry_title": "10.7pt",
                "entry_date": "9.8pt", "ul_gap": "2.5pt", "li_gap": "1.5pt"},
    "spacious": {"margin": (15, 16, 15, 16), "font": "10.5pt", "line": "1.36", "name": "24pt", "headline": "12.2pt",
                 "contact": "9.8pt", "masthead_gap": "10pt", "contact_gap": "5pt", "section_gap": "12pt",
                 "h2": "11.2pt", "h2_gap": "5.5pt", "entry_gap": "8.5pt", "entry_title": "11pt", "entry_date": "10pt",
                 "ul_gap": "3pt", "li_gap": "2pt"},
}
for _d in DENSITIES.values():
    _d["margin_css"] = " ".join(f"{m:g}mm" for m in _d["margin"])
    _d["content_mm"] = round(210 - _d["margin"][1] - _d["margin"][3], 1)  # A4 text width


def density_values(density: str) -> dict:
    return DENSITIES.get(density) or DENSITIES["normal"]

_env: Environment | None = None


def _jinja() -> Environment:
    global _env
    if _env is None:
        env = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=select_autoescape(["html", "j2"]),
            trim_blocks=False,
            lstrip_blocks=False,
        )
        env.globals.update(
            fmt_range=fmt_range,
            education_dates=education_dates,
            education_detail=education_detail,
            cert_line=cert_line,
            cert_date=cert_date,
            display_url=display_url,
            employment_label=lambda t: EMPLOYMENT_TYPE_LABELS.get(t or ""),
        )
        _env = env
    return _env


def section_order(cv: CVData) -> list[str]:
    order = [k for k in (cv.section_order or DEFAULT_SECTION_ORDER) if k in SECTION_TITLES]
    order += [k for k in DEFAULT_SECTION_ORDER if k not in order]
    return order


# --------------------------------------------------------------------------- CV


def render_cv_html(cv: CVData, *, theme: str = "classic", density: Density = "normal") -> str:
    """Render the CV as a self-contained HTML document (inline CSS, no external resources)."""
    if theme not in THEMES:
        theme = "classic"
    return _jinja().get_template("cv.html.j2").render(
        cv=cv, contact=contact_items(cv.basics), sections=section_order(cv), theme=theme, density=density,
        d=density_values(density),
    )


def cv_to_markdown(cv: CVData) -> str:
    b = cv.basics
    lines: list[str] = [f"# {b.name}"]
    if b.headline:
        lines.append(f"**{b.headline}**  ")
    contact = []
    for item in contact_items(b):
        if item["href"] and item["kind"] not in ("email", "phone"):
            contact.append(f"[{item['text']}]({item['href']})")
        else:
            contact.append(str(item["text"]))
    if contact:
        lines.append(" · ".join(contact))
    for key in section_order(cv):
        block: list[str] = []
        if key == "summary" and cv.summary:
            block = [cv.summary]
        elif key == "skills" and cv.skills:
            block = [f"- **{g.name}:** {', '.join(g.skills)}" for g in cv.skills if g.skills]
        elif key == "experience" and cv.experience:
            for e in cv.experience:
                sub = e.company + (f", {e.location}" if e.location else "")
                label = EMPLOYMENT_TYPE_LABELS.get(e.employment_type or "")
                if label:
                    sub += f" · {label}"
                block += [f"### {e.title} — {sub}", f"*{fmt_range(e.start, e.end)}*", ""]
                block += [f"- {h.text}" for h in e.highlights]
                block.append("")
        elif key == "projects" and cv.projects:
            for p in cv.projects:
                block += [f"### {p.name}" + (f" ({p.url})" if p.url else ""), ""]
                block += [f"- {h.text}" for h in p.highlights]
                block.append("")
        elif key == "education" and cv.education:
            for ed in cv.education:
                sub = ed.institution + (f", {ed.location}" if ed.location else "")
                block += [f"### {ed.degree} — {sub}"]
                dates = education_dates(ed)
                if dates:
                    block.append(f"*{dates}*")
                block.append("")
                detail = education_detail(ed)
                if detail:
                    block.append(f"- {detail}")
                block += [f"- {h.text}" for h in ed.highlights]
                block.append("")
        elif key == "certifications" and cv.certifications:
            block = [f"- {cert_line(c)}" + (f" — {cert_date(c)}" if c.date else "") for c in cv.certifications]
        if block:
            while block and block[-1] == "":
                block.pop()
            lines += ["", f"## {SECTION_TITLES[key]}", "", *block]
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- DOCX helpers


def _docx_base(title: str, author: str):
    from docx import Document as DocxDocument
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt

    doc = DocxDocument()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = Mm(15)
    sec.top_margin = sec.bottom_margin = Mm(13)
    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        from docx.oxml import OxmlElement

        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), "Arial")
    pf = normal.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.1
    bullet = doc.styles["List Bullet"]
    bullet.font.size = Pt(10)
    bullet.paragraph_format.space_after = Pt(1)
    bullet.paragraph_format.space_before = Pt(0)
    doc.core_properties.title = title
    doc.core_properties.author = author
    doc.core_properties.subject = title
    return doc


def _text_width(doc):
    sec = doc.sections[0]
    return sec.page_width - sec.left_margin - sec.right_margin


def _bottom_border(paragraph) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    ppr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "222222")
    bdr.append(bottom)
    # CT_PPr child order matters for strict consumers: pBdr precedes shd/tabs/spacing/ind/jc/rPr.
    ppr.insert_element_before(
        bdr, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct",
        "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid",
        "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc",
        "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle",
        "w:rPr", "w:sectPr", "w:pPrChange",
    )


def _add_hyperlink(paragraph, url: str, text: str) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "1D4F91")
    rpr.append(color)
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _masthead(doc, basics: Basics) -> None:
    from docx.shared import Pt

    p = doc.add_paragraph()
    r = p.add_run(basics.name)
    r.bold = True
    r.font.size = Pt(21)
    if basics.headline:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(1)
        r = p.add_run(basics.headline)
        r.bold = True
        r.font.size = Pt(11.5)
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(3)
    p.paragraph_format.space_after = Pt(4)
    for i, item in enumerate(contact_items(basics)):
        if i:
            sep = p.add_run("  |  ")
            sep.font.size = Pt(9)
        if item["href"] and item["kind"] not in ("phone",):
            _add_hyperlink(p, str(item["href"]), str(item["text"]))
        else:
            run = p.add_run(str(item["text"]))
            run.font.size = Pt(9.5)
    for run in p.runs:
        run.font.size = Pt(9.5)


def _heading(doc, text: str) -> None:
    from docx.shared import Pt

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text.upper())
    r.bold = True
    r.font.size = Pt(10.5)
    _bottom_border(p)


def _entry_head(doc, left: str, right: str) -> None:
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.shared import Pt

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.tab_stops.add_tab_stop(_text_width(doc), WD_TAB_ALIGNMENT.RIGHT)
    r = p.add_run(left)
    r.bold = True
    r.font.size = Pt(10.5)
    if right:
        p.add_run("\t")
        rr = p.add_run(right)
        rr.italic = True
        rr.font.size = Pt(9.5)


def _sub(doc, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    r.italic = True


def _bullet(doc, text: str, bold_prefix: str | None = None) -> None:
    p = doc.add_paragraph(style="List Bullet")
    if bold_prefix:
        p.add_run(bold_prefix).bold = True
    p.add_run(text)


def cv_to_docx(cv: CVData, path: str | Path) -> Path:
    """Write the CV as an ATS-friendly DOCX (same content and order as the PDF)."""
    from docx.shared import Pt

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = _docx_base(f"{cv.basics.name} — CV", cv.basics.name)
    _masthead(doc, cv.basics)
    for key in section_order(cv):
        if key == "summary" and cv.summary:
            _heading(doc, SECTION_TITLES[key])
            doc.add_paragraph(cv.summary)
        elif key == "skills" and cv.skills:
            _heading(doc, SECTION_TITLES[key])
            for g in cv.skills:
                if g.skills:
                    _bullet(doc, ", ".join(g.skills), bold_prefix=f"{g.name}: ")
        elif key == "experience" and cv.experience:
            _heading(doc, SECTION_TITLES[key])
            for e in cv.experience:
                _entry_head(doc, e.title, fmt_range(e.start, e.end))
                sub = e.company + (f", {e.location}" if e.location else "")
                label = EMPLOYMENT_TYPE_LABELS.get(e.employment_type or "")
                _sub(doc, sub + (f" · {label}" if label else ""))
                for h in e.highlights:
                    _bullet(doc, h.text)
        elif key == "projects" and cv.projects:
            _heading(doc, SECTION_TITLES[key])
            for p in cv.projects:
                _entry_head(doc, p.name, display_url(p.url) if p.url else "")
                for h in p.highlights:
                    _bullet(doc, h.text)
        elif key == "education" and cv.education:
            _heading(doc, SECTION_TITLES[key])
            for ed in cv.education:
                _entry_head(doc, ed.degree, education_dates(ed))
                _sub(doc, ed.institution + (f", {ed.location}" if ed.location else ""))
                detail = education_detail(ed)
                if detail and detail.startswith("Honors:"):
                    _bullet(doc, detail[len("Honors:"):], bold_prefix="Honors:")
                elif detail:
                    _bullet(doc, detail)
                for h in ed.highlights:
                    _bullet(doc, h.text)
        elif key == "certifications" and cv.certifications:
            _heading(doc, SECTION_TITLES[key])
            for c in cv.certifications:
                p = doc.add_paragraph(style="List Bullet")
                from docx.enum.text import WD_TAB_ALIGNMENT

                p.paragraph_format.tab_stops.add_tab_stop(_text_width(doc), WD_TAB_ALIGNMENT.RIGHT)
                p.add_run(cert_line(c))
                if c.date:
                    p.add_run("\t")
                    r = p.add_run(cert_date(c))
                    r.italic = True
                    r.font.size = Pt(9.5)
    tmp = path.with_suffix(path.suffix + ".tmp")
    doc.save(str(tmp))
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------- letters & short documents


class QAItem(BaseModel):
    question: str
    answer: str


class LetterContent(BaseModel):
    """Content of a cover/motivation letter or a short supporting document (bio, technical intro, Q&A)."""

    kind: str = "cover_letter"
    is_letter: bool = True  # letter layout (date, recipient, salutation, sign-off) vs. titled document
    title: str | None = None  # document title for non-letters, e.g. "Technical introduction"
    date: str | None = None
    recipient: list[str] = Field(default_factory=list)  # ["Hiring Team", "Acme GmbH", "Berlin, Germany"]
    subject: str | None = None
    salutation: str | None = None
    paragraphs: list[str] = Field(default_factory=list)
    qa: list[QAItem] = Field(default_factory=list)
    closing: str | None = None  # "Kind regards,"
    signature: str | None = None

    def body_text(self) -> str:
        parts = list(self.paragraphs)
        for item in self.qa:
            parts += [item.question, item.answer]
        return "\n\n".join(parts)


DOC_TITLES = {
    "cover_letter": "Cover Letter",
    "motivation_letter": "Motivation Letter",
    "technical_intro": "Technical Introduction",
    "bio": "Professional Bio",
    "questionnaire": "Application Questions",
    "salary_response": "Salary Expectations",
}


def render_letter_html(letter: LetterContent, basics: Basics, *, theme: str = "classic",
                       density: Density = "normal") -> str:
    if theme not in THEMES:
        theme = "classic"
    return _jinja().get_template("letter.html.j2").render(
        letter=letter, basics=basics, contact=contact_items(basics), theme=theme, density=density,
        d=density_values(density), doc_title=letter.title or DOC_TITLES.get(letter.kind, "Document"),
    )


def letter_to_markdown(letter: LetterContent, basics: Basics) -> str:
    lines = [f"# {basics.name}"]
    if basics.headline:
        lines.append(f"**{basics.headline}**  ")
    lines.append(" · ".join(str(i["text"]) for i in contact_items(basics)))
    lines.append("")
    if letter.is_letter:
        if letter.date:
            lines += [letter.date, ""]
        if letter.recipient:
            lines += [*(f"{r}  " for r in letter.recipient), ""]
        if letter.subject:
            lines += [f"**{letter.subject}**", ""]
        if letter.salutation:
            lines += [letter.salutation, ""]
    else:
        if letter.title:
            lines += [f"## {letter.title}", ""]
        if letter.subject:
            lines += [f"**{letter.subject}**", ""]
    for para in letter.paragraphs:
        lines += [para, ""]
    for item in letter.qa:
        lines += [f"**{item.question}**", "", item.answer, ""]
    if letter.closing:
        lines += [letter.closing, letter.signature or basics.name]
    return "\n".join(lines).strip() + "\n"


def letter_to_docx(letter: LetterContent, basics: Basics, path: str | Path) -> Path:
    from docx.shared import Pt

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = _docx_base(f"{basics.name} — {letter.title or DOC_TITLES.get(letter.kind, 'Document')}", basics.name)
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.2
    _masthead(doc, basics)

    def para(text: str, *, before: float = 8, bold: bool = False) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(before)
        r = p.add_run(text)
        r.bold = bold

    if letter.is_letter:
        if letter.date:
            para(letter.date, before=12)
        for i, line in enumerate(letter.recipient):
            para(line, before=8 if i == 0 else 0)
        if letter.subject:
            para(letter.subject, before=10, bold=True)
        if letter.salutation:
            para(letter.salutation, before=12)
    else:
        if letter.title:
            _heading(doc, letter.title)
        if letter.subject:
            para(letter.subject, before=6, bold=True)
    for text in letter.paragraphs:
        para(text)
    for item in letter.qa:
        para(item.question, before=9, bold=True)
        para(item.answer, before=2)
    if letter.closing:
        para(letter.closing, before=12)
        para(letter.signature or basics.name, before=2, bold=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    doc.save(str(tmp))
    tmp.replace(path)
    return path
