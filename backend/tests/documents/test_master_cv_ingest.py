"""profile.ingest_master_cv with and without Claude (FakeLLM only)."""

from __future__ import annotations

from sqlalchemy import select

from app.agents.profile import diff_cv, ingest_master_cv, stabilise_ids
from app.db import session_scope
from app.models import MasterCVVersion, Notification
from app.profile.service import current_master_cv, get_profile
from tests.conftest import FakeLLM, make_ctx


def _version_id() -> int:
    with session_scope() as s:
        v = current_master_cv(s)
        if v is None:
            v = MasterCVVersion(version_no=1, raw_text="", structured={}, is_current=True)
            s.add(v)
            s.flush()
        return v.id


def test_without_claude_keeps_previous_structured_cv():
    vid = _version_id()
    before = get_profile().cv.model_dump()
    res = ingest_master_cv(make_ctx("profile.ingest_master_cv", "profile", {"master_cv_version_id": vid}),
                           {"master_cv_version_id": vid})
    assert res["status"] == "stored_only"
    assert get_profile().cv.model_dump() == before
    with session_scope() as s:
        n = s.scalars(select(Notification).where(Notification.title.like("New master CV stored%"))).all()
        assert len(n) == 1 and n[0].severity == "important"


def test_with_claude_updates_cv_keeps_ids_facts_and_reports_diff():
    vid = _version_id()
    profile = get_profile()
    new = profile.cv.model_copy(deep=True)
    # extraction returns fresh ids; one bullet edited, one role title changed
    for e in new.experience:
        e.id = "x-" + e.id
        for i, h in enumerate(e.highlights):
            h.id = f"tmp-{i}"
    new.experience[0].title = "Senior Product Engineer, AI"
    extracted = new.model_dump()
    llm = FakeLLM({"profile.extract_cv": extracted})
    res = ingest_master_cv(make_ctx("profile.ingest_master_cv", "profile", {"master_cv_version_id": vid}, llm=llm),
                           {"master_cv_version_id": vid})
    assert res["status"] == "updated"
    after = get_profile()
    assert [e.id for e in after.cv.experience] == [e.id for e in profile.cv.experience]
    assert [h.id for h in after.cv.experience[0].highlights] == [h.id for h in profile.cv.experience[0].highlights]
    assert after.cv.experience[0].title == "Senior Product Engineer, AI"
    assert after.facts == profile.facts and after.answer_bank == profile.answer_bank
    assert any("Senior Product Engineer" in c for c in res["changes"])
    assert not res["dangling_fact_links"]
    call = llm.calls[0]
    assert call["include_profile"] is False
    with session_scope() as s:
        assert s.get(MasterCVVersion, vid).structured["experience"][0]["title"] == "Senior Product Engineer, AI"


def test_stabilise_and_diff_new_role():
    cv = get_profile().cv
    new = cv.model_copy(deep=True)
    new.experience.insert(0, new.experience[0].model_copy(update={"id": "e1", "company": "NewCo", "start": "2026-12",
                                                                   "highlights": []}))
    stable = stabilise_ids(new, cv, 2)
    assert stable.experience[0].id == "exp-newco"
    assert any(line.startswith("New role:") for line in diff_cv(cv, stable))
