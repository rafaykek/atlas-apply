"""Layout-aware CV fitting: decide which optional lines to keep and which spacing to use so the PDF fills
its pages instead of spilling a few lines onto a mostly empty last page.

The tailoring step writes a little more than fits and marks every bullet with a priority (1 = core
evidence, always kept; 2 = supporting; 3 = optional detail). The fitter measures real renders (Chromium →
PDF → position of the lowest line of text) and:

1. keeps everything when it fits on one page, loosening the spacing so the page is filled;
2. otherwise aims for two well-filled pages — cutting the lowest-priority lines only if the CV overflows two
   pages, and loosening the spacing when the second page is thin;
3. if the second page would still be thin, prefers one full page when that needs only optional cuts.

The template, fonts, headings and section order never change — only which optional lines are kept and the
spacing (``render.DENSITIES``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.profile.schema import CVData

log = logging.getLogger("atlas.documents.fit")

DENSITY_ORDER = ("compact", "normal", "relaxed", "spacious")
GOOD_LAST_PAGE_FILL = 0.5  # a last page at least half full looks intentional
FULL_PAGE_FILL = 0.85  # a one-page CV at least this full needs no extra spacing
THIN_SECOND_PAGE = 0.4  # below this, cutting supporting (priority-2) lines to reach one page is allowed


@dataclass(frozen=True)
class Layout:
    pages: int
    fill: float  # fraction of the last page's text area in use (0..1)


@dataclass(frozen=True)
class Cut:
    """Removing one optional unit: a bullet (``highlight_id``) or a whole project (``highlight_id`` None)."""

    item_id: str
    highlight_id: str | None
    priority: int
    label: str


@dataclass
class FitResult:
    cv: CVData
    density: str
    layout: Layout
    cuts: list[Cut] = field(default_factory=list)
    renders: int = 0
    trace: list[str] = field(default_factory=list)


Measure = Callable[[CVData, str], Layout]


def plan_cuts(cv: CVData, priorities: dict[str, int], *, min_projects: int = 2) -> list[Cut]:
    """Removal order, least valuable first: priority-3 bullets, then extra projects, then priority-2 bullets.
    Within a priority, bottom of the page first (education, last project, oldest role; last bullet first).
    Priority-1 bullets are never cut; every item keeps at least one bullet and the current role two."""
    units: list[tuple[str, list]] = []  # (item_id, highlights) in page order
    units += [(e.id, e.highlights) for e in cv.experience]
    units += [(p.id, p.highlights) for p in cv.projects]
    units += [(ed.id, ed.highlights) for ed in cv.education]
    floor = {item_id: 1 for item_id, _ in units}
    for ed in cv.education:
        floor[ed.id] = 0  # education bullets are extras; the degree line stays regardless
    if cv.experience:
        floor[cv.experience[0].id] = min(2, len(cv.experience[0].highlights))
    remaining = {item_id: len(hl) for item_id, hl in units}

    plan: list[Cut] = []

    def bullets(prio: int) -> None:
        for item_id, hl in reversed(units):
            for h in reversed(hl):
                if priorities.get(h.id, 2) == prio and remaining[item_id] > floor[item_id]:
                    plan.append(Cut(item_id, h.id, prio, f"{h.id} (priority {prio})"))
                    remaining[item_id] -= 1

    bullets(3)
    for p in reversed(cv.projects[min_projects:]):
        plan.append(Cut(p.id, None, 2, f"project {p.id}"))
    bullets(2)
    return plan


def apply_cuts(cv: CVData, cuts: list[Cut]) -> CVData:
    if not cuts:
        return cv
    drop_h = {c.highlight_id for c in cuts if c.highlight_id}
    drop_p = {c.item_id for c in cuts if c.highlight_id is None}

    def keep(hl: list) -> list:
        return [h for h in hl if h.id not in drop_h]

    return cv.model_copy(update={
        "experience": [e.model_copy(update={"highlights": keep(e.highlights)}) for e in cv.experience],
        "projects": [p.model_copy(update={"highlights": keep(p.highlights)}) for p in cv.projects
                     if p.id not in drop_p],
        "education": [ed.model_copy(update={"highlights": keep(ed.highlights)}) for ed in cv.education],
    })


def choose_layout(cv: CVData, cuts: list[Cut], measure: Measure, *, max_pages: int = 2) -> FitResult:
    """Pick (number of cuts, density) for the best-filled layout. ``measure(cv, density)`` renders and
    measures; results are cached, so this costs roughly 4–12 renders."""
    cache: dict[tuple[int, str], Layout] = {}
    trace: list[str] = []

    def m(k: int, density: str) -> Layout:
        key = (k, density)
        if key not in cache:
            cache[key] = measure(apply_cuts(cv, cuts[:k]), density)
            trace.append(f"cuts={k} {density}: {cache[key].pages}p, last page {cache[key].fill:.0%}")
        return cache[key]

    def min_cuts(target_pages: int, density: str, *, limit: int) -> int | None:
        """Fewest cuts (≤ limit) that bring the CV to ``target_pages`` at ``density`` (binary search)."""
        if m(0, density).pages <= target_pages:
            return 0
        if limit == 0 or m(limit, density).pages > target_pages:
            return None
        lo, hi = 0, limit
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if m(mid, density).pages <= target_pages:
                hi = mid
            else:
                lo = mid
        return hi

    def loosest(k: int, density: str, pages: int, good: float) -> str:
        """Loosen the spacing while the page count holds; stop at the first density that is full enough."""
        best = density
        if m(k, density).fill >= good:
            return best
        for nxt in DENSITY_ORDER[DENSITY_ORDER.index(density) + 1:]:
            lay = m(k, nxt)
            if lay.pages != pages:
                break
            best = nxt
            if lay.fill >= good:
                break
        return best

    def done(k: int, density: str, why: str) -> FitResult:
        trace.append(f"chose cuts={k} {density}: {why}")
        return FitResult(cv=apply_cuts(cv, cuts[:k]), density=density, layout=m(k, density), cuts=cuts[:k],
                         renders=len(cache), trace=trace)

    n = len(cuts)
    n_optional = sum(1 for c in cuts if c.priority >= 3)
    base = m(0, "normal")
    if base.pages <= 1:
        return done(0, loosest(0, "normal", 1, FULL_PAGE_FILL), "fits on one page")

    # Two pages: cut only if the full content overflows.
    k2, dens2 = 0, "normal"
    if base.pages > max_pages:
        found = min_cuts(max_pages, "normal", limit=n)
        if found is None:
            found = min_cuts(max_pages, "compact", limit=n)
            dens2 = "compact"
        k2 = found if found is not None else n
    # Loosen the spacing towards a full last page while the page count holds (keeps every line).
    two = m(k2, dens2)
    stretched = loosest(k2, dens2, two.pages, FULL_PAGE_FILL)
    if m(k2, stretched).fill >= GOOD_LAST_PAGE_FILL:
        why = "two well-filled pages" if stretched == dens2 else "spacing loosened to fill the last page"
        return done(k2, stretched, why)

    # Still thin: one full page is better if it costs only optional lines (or supporting ones when the
    # second page is nearly empty).
    limit = n if m(k2, stretched).fill < THIN_SECOND_PAGE else n_optional
    for density in ("normal", "compact"):
        k1 = min_cuts(1, density, limit=limit)
        if k1 is not None:
            return done(k1, loosest(k1, density, 1, FULL_PAGE_FILL), "one full page instead of a thin second page")
    return done(k2, stretched, "kept all priority content on two pages; spacing loosened")


def fit_cv_pdf(cv: CVData, path: Path, *, priorities: dict[str, int] | None = None, theme: str = "classic",
               max_pages: int = 2) -> FitResult:
    """Fit and render ``cv`` to ``path`` in one Chromium session. Raises ``PdfRenderError``."""
    from app.documents import pdf
    from app.documents.render import density_values, render_cv_html

    cuts = plan_cuts(cv, priorities or {})
    probe = path.with_name(path.stem + ".fit.pdf")

    def job(render) -> FitResult:
        def measure(variant: CVData, density: str) -> Layout:
            render(render_cv_html(variant, theme=theme, density=density), probe)
            top, _, bottom, _ = density_values(density)["margin"]
            pages, fill = pdf.last_page_fill(probe, top_margin_mm=top, bottom_margin_mm=bottom)
            return Layout(pages, fill)

        try:
            result = choose_layout(cv, cuts, measure, max_pages=max_pages)
            render(render_cv_html(result.cv, theme=theme, density=result.density), path)
        finally:
            probe.unlink(missing_ok=True)
        return result

    result = pdf.run_pdf_job(job)
    log.debug("CV fit: %s", "; ".join(result.trace))
    return result
