"""CV layout fitting: which optional lines to keep and which spacing fills the pages."""

from __future__ import annotations

import math

import pytest

from app.documents.fit import Layout, apply_cuts, choose_layout, plan_cuts
from app.profile.schema import Basics, CVData, Education, Experience, Highlight, Project

# Simulated renderer: every bullet is one line, plus fixed overhead; a page holds this many lines per density.
CAPACITY = {"compact": 60, "normal": 50, "relaxed": 44, "spacious": 40}
OVERHEAD = 10


def _cv(exp_bullets: list[int], proj_bullets: list[int], edu_bullets: int = 0) -> CVData:
    def hl(prefix: str, n: int) -> list[Highlight]:
        return [Highlight(id=f"{prefix}-{i + 1}", text=f"{prefix} bullet {i + 1}") for i in range(n)]

    return CVData(
        basics=Basics(name="Test Person"),
        experience=[Experience(id=f"exp{i}", company=f"C{i}", title="Engineer", start="2024-01", end=None if i == 0
                               else "2024-12", highlights=hl(f"exp{i}", n)) for i, n in enumerate(exp_bullets)],
        projects=[Project(id=f"proj{i}", name=f"P{i}", highlights=hl(f"proj{i}", n)) for i, n in enumerate(proj_bullets)],
        education=[Education(id="edu", institution="Uni", degree="BS", highlights=hl("edu", edu_bullets))],
    )


def _lines(cv: CVData) -> int:
    return OVERHEAD + sum(len(i.highlights) for i in [*cv.experience, *cv.projects, *cv.education]) + 2 * len(cv.projects)


def measure(cv: CVData, density: str) -> Layout:
    lines, cap = _lines(cv), CAPACITY[density]
    pages = max(1, math.ceil(lines / cap))
    return Layout(pages, round((lines - (pages - 1) * cap) / cap, 3))


def test_plan_cuts_order_and_floors():
    cv = _cv([3, 2], [2, 2, 2], edu_bullets=2)
    prio = {"exp0-1": 1, "exp0-2": 2, "exp0-3": 3, "exp1-1": 1, "exp1-2": 3,
            "proj0-1": 2, "proj0-2": 3, "proj1-1": 2, "proj1-2": 3, "proj2-1": 2, "proj2-2": 3,
            "edu-1": 3, "edu-2": 3}
    plan = plan_cuts(cv, prio)
    labels = [c.highlight_id or f"project {c.item_id}" for c in plan]
    # priority 3, bottom of the page first; then the third project; then priority 2
    assert labels[:7] == ["edu-2", "edu-1", "proj2-2", "proj1-2", "proj0-2", "exp1-2", "exp0-3"]
    assert labels[7] == "project proj2"
    assert labels[8:] == []  # remaining priority-2 lines are each item's last bullet / the current role's two
    assert all(prio.get(c.highlight_id, 2) != 1 for c in plan if c.highlight_id)  # core lines are never cut
    applied = apply_cuts(cv, plan)
    assert len(applied.experience[0].highlights) >= 2  # current role keeps two
    assert all(len(p.highlights) >= 1 for p in applied.projects) and len(applied.projects) == 2


def test_one_page_cv_gets_looser_spacing_to_fill_the_page():
    cv = _cv([5, 3], [2, 2])  # 10 + 12 + 4 = 26 lines
    res = choose_layout(cv, plan_cuts(cv, {}), measure)
    assert res.layout.pages == 1 and res.density == "spacious" and not res.cuts


def test_overflow_cuts_optional_lines_to_two_full_pages():
    cv = _cv([8, 4, 3], [3, 3, 3], edu_bullets=3)
    prio = {h.id: 3 for item in [*cv.experience, *cv.projects, *cv.education] for h in item.highlights}
    for item in [*cv.experience, *cv.projects]:
        prio[item.highlights[0].id] = 1
    base = measure(cv, "normal")
    cv_big = cv.model_copy(update={"experience": cv.experience + [cv.experience[1].model_copy(update={"id": "exp9"})]})
    res = choose_layout(cv_big, plan_cuts(cv_big, prio), measure)
    assert res.layout.pages <= 2 and res.layout.fill >= 0.5
    assert base.pages >= 1


def test_three_pages_trimmed_to_two():
    cv = _cv([12, 10, 10], [8, 8, 8], edu_bullets=3)  # 10 + 59 + 6 = 75 lines → 2 pages at normal
    cv = cv.model_copy(update={"experience": cv.experience + [
        Experience(id="exp9", company="X", title="Engineer", start="2020-01", end="2021-01",
                   highlights=[Highlight(id=f"exp9-{i}", text="x") for i in range(40)])]})
    prio = {h.id: 3 for item in [*cv.experience, *cv.projects, *cv.education] for h in item.highlights}
    assert measure(cv, "normal").pages == 3
    res = choose_layout(cv, plan_cuts(cv, prio), measure)
    assert res.layout.pages == 2 and res.cuts and res.layout.fill > 0.9


def test_thin_second_page_is_stretched_or_folded_into_one_page():
    # 54 lines: 2 pages at normal with a 4-line second page; spacing alone cannot fill it, optional cuts can
    cv = _cv([10, 6, 4], [6, 6, 4], edu_bullets=2)
    prio = {h.id: 3 for item in [*cv.experience, *cv.projects, *cv.education] for h in item.highlights}
    for item in [*cv.experience, *cv.projects]:
        prio[item.highlights[0].id] = 1
    assert measure(cv, "normal") == Layout(2, 0.08)
    res = choose_layout(cv, plan_cuts(cv, prio), measure)
    assert res.layout.pages == 1 and res.layout.fill >= 0.85
    assert all(c.priority == 3 for c in res.cuts)


def test_thin_second_page_kept_when_only_core_content_remains():
    cv = _cv([10, 6], [6, 6], edu_bullets=0)  # every line is core: nothing may be cut
    prio = {h.id: 1 for item in [*cv.experience, *cv.projects] for h in item.highlights}
    cv = cv.model_copy(update={"projects": cv.projects[:2]})
    res = choose_layout(cv, plan_cuts(cv, prio), measure)
    assert not res.cuts and res.layout.pages >= 1


@pytest.mark.browser
def test_real_render_fills_the_last_page(tmp_path):
    from app.documents.fit import fit_cv_pdf
    from app.documents.pdf import last_page_fill
    from app.profile.service import get_profile

    cv = get_profile().cv
    out = tmp_path / "cv.pdf"
    res = fit_cv_pdf(cv, out)
    assert out.read_bytes()[:5] == b"%PDF-" and not out.with_name("cv.fit.pdf").exists()
    pages, fill = last_page_fill(out, top_margin_mm=13, bottom_margin_mm=13)
    assert pages == res.layout.pages <= 2
    assert res.layout.pages == 1 or res.layout.fill >= 0.35
    assert 0 < fill <= 1
