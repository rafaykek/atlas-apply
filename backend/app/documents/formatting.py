"""Small, dependency-free formatting helpers shared by the HTML, DOCX and Markdown renderers."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from app.profile.schema import Basics, Certification, Education

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

EMPLOYMENT_TYPE_LABELS = {
    "part_time": "Part-time",
    "contract": "Contract",
    "internship": "Internship",
    "temporary": "Temporary",
    "freelance": "Freelance",
}


def slugify(value: str | None, max_len: int = 40, default: str = "item") -> str:
    """ASCII, lowercase, hyphen-separated slug suitable for directory and file names."""
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return (text[:max_len].strip("-") or default)


def fmt_month(value: str | None, *, present: str = "Present") -> str:
    """'2025-07' -> 'Jul 2025'; None/'' -> 'Present'; anything else is returned unchanged."""
    if not value:
        return present
    v = value.strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})(?:-\d{1,2})?", v)
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
    return v


def fmt_range(start: str | None, end: str | None, *, open_ended: bool = True) -> str:
    """Date range with an en dash. ``open_ended`` renders a missing end as 'Present'."""
    if not start and not end:
        return ""
    if not start:
        return fmt_month(end, present="")
    if not end and not open_ended:
        return fmt_month(start)
    return f"{fmt_month(start)} – {fmt_month(end)}"


def education_dates(ed: Education) -> str:
    return fmt_range(ed.start, ed.end, open_ended=False)


def cert_date(cert: Certification) -> str:
    return f"Issued {fmt_month(cert.date)}" if cert.date else ""


def cert_line(cert: Certification) -> str:
    """'AWS Certified Machine Learning – Specialty | Amazon Web Services (Credential ID: abc123xyz)'."""
    line = cert.name
    if cert.issuer:
        line += f" | {cert.issuer}"
    if cert.credential_id:
        line += f" (Credential ID: {cert.credential_id})"
    return line


def display_url(url: str) -> str:
    """'https://www.linkedin.com/in/x/' -> 'linkedin.com/in/x'."""
    out = re.sub(r"^[a-z]+://", "", url.strip(), flags=re.I)
    out = re.sub(r"^www\.", "", out, flags=re.I)
    return out.rstrip("/")


def contact_items(basics: Basics) -> list[dict[str, str | None]]:
    """Ordered contact line items: location, email, phone, links. ``href`` is None for plain text."""
    items: list[dict[str, str | None]] = []
    loc = ", ".join(p for p in (basics.city, basics.country) if p)
    if loc:
        items.append({"text": loc, "href": None, "kind": "location"})
    if basics.email:
        items.append({"text": basics.email, "href": f"mailto:{basics.email}", "kind": "email"})
    if basics.phone:
        tel = re.sub(r"[^\d+]", "", basics.phone)
        items.append({"text": basics.phone, "href": f"tel:{tel}", "kind": "phone"})
    for link in basics.links:
        if link.url:
            href = link.url if re.match(r"^[a-z]+://", link.url, re.I) else f"https://{link.url}"
            items.append({"text": display_url(link.url), "href": href, "kind": link.label.lower()})
    return items


def education_detail(ed: Education) -> str | None:
    """'Honors: 2x Dean’s Honor List (GPA: 3.4/4.0)' style line, or None."""
    honors = "; ".join(ed.honors)
    if honors and ed.gpa:
        return f"Honors: {honors} (GPA: {ed.gpa})"
    if honors:
        return f"Honors: {honors}"
    if ed.gpa:
        return f"GPA: {ed.gpa}"
    return None


def long_date(d: date | None = None) -> str:
    d = d or date.today()
    return f"{d.day} {['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][d.month - 1]} {d.year}"


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w’'’.-]+\b", text or ""))


def first_last(name: str) -> tuple[str, str]:
    parts = (name or "").split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return " ".join(parts[:-1]), parts[-1]
