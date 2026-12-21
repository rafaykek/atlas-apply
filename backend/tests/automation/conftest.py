"""Fixtures for browser automation tests: the local mock ATS, an isolated browser profile and helpers that
create approved applications with a real CV PDF on disk."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.mock_ats.server import MockATS


@pytest.fixture(scope="session")
def mock_ats_server() -> Iterator[MockATS]:
    server = MockATS().start()
    yield server
    server.stop()


@pytest.fixture
def ats(mock_ats_server: MockATS) -> MockATS:
    mock_ats_server.reset()
    return mock_ats_server


@pytest.fixture(autouse=True)
def _browser_env(_isolated_db: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch the user's real browser profile; always headless in tests."""
    monkeypatch.setenv("BROWSER_PROFILE_DIR", str(tmp_path / "browser-profile"))
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("ATLAS_NO_DISPLAY", "1")  # no visible windows: hand-offs use the live view only
    monkeypatch.setenv("ALLOW_PRIVATE_NETWORK", "true")  # the mock ATS runs on 127.0.0.1
    from app.config import reset_settings_cache

    reset_settings_cache()


@pytest.fixture
def live_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow the final click (against the LOCAL mock ATS only)."""
    monkeypatch.setenv("SUBMISSION_DRY_RUN", "false")
    import app.automation.submit as submit_mod

    monkeypatch.setattr(submit_mod, "HUMAN_WAIT_S", 4.0)  # hand-offs nobody answers expire quickly
    from app.config import reset_settings_cache

    reset_settings_cache()


CV_NAME = "Zainab_Hashmi_CV_Acme.pdf"
COVER_NAME = "Zainab_Hashmi_Cover_Letter_Acme.pdf"


def _write_pdf(path: Path) -> None:
    from app.config import get_settings

    path.parent.mkdir(parents=True, exist_ok=True)
    src = Path(get_settings().data_dir) / "candidate" / "master_cv_v1.pdf"
    if src.exists():
        shutil.copy(src, path)
    else:  # minimal valid PDF
        path.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")


def make_application(
    db: Any,
    *,
    url: str,
    method: str,
    questions: list[dict[str, Any]],
    status: str = "approved",
    with_cv: bool = True,
    with_cover_letter: bool = False,
    company: str = "Acme",
    hq_country: str = "DE",
) -> int:
    from app.config import get_settings
    from app.models import Application, Company, Document, Job

    comp = Company(name=company, normalized_name=company.lower(), hq_country=hq_country)
    db.add(comp)
    db.flush()
    job = Job(company_id=comp.id, company_name=company, source="greenhouse", source_job_id=f"job-{url}",
              title="AI Engineer", apply_url=url, is_active=True,
              last_verified_at=datetime.now(UTC))  # fresh: submission skips its live re-check
    db.add(job)
    db.flush()
    app = Application(job_id=job.id, company_id=comp.id, status=status, method=method, apply_url=url,
                      questions=questions)
    db.add(app)
    db.flush()
    data_dir = Path(get_settings().data_dir)
    if with_cv:
        rel = f"documents/{app.id}/{CV_NAME}"
        _write_pdf(data_dir / rel)
        cv = Document(kind="tailored_cv", title="CV", application_id=app.id, job_id=job.id, files={"pdf": rel})
        db.add(cv)
        db.flush()
        app.cv_document_id = cv.id
    if with_cover_letter:
        rel = f"documents/{app.id}/{COVER_NAME}"
        _write_pdf(data_dir / rel)
        cl = Document(kind="cover_letter", title="Cover letter", application_id=app.id, job_id=job.id,
                      files={"pdf": rel}, text="Dear Acme team, ...")
        db.add(cl)
        db.flush()
        app.cover_letter_document_id = cl.id
    db.commit()
    return app.id


def answers_for(schema: Any, by_key: dict[str, Any], by_label: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Turn an extracted FormSchema into PreparedAnswers the way the preparation agent would."""
    from app.automation.schema import PreparedAnswer

    by_label = by_label or {}
    out = []
    for f in schema.fields:
        answer = None
        for fragment, value in by_label.items():
            if fragment.lower() in f.label.lower():
                answer = value
                break
        if answer is None and f.standard_key in by_key:
            answer = by_key[f.standard_key]
        source = "profile" if answer is not None else None
        if f.type == "file":
            source = "document"
        out.append(PreparedAnswer(**f.model_dump(), answer=answer, answer_source=source).model_dump(mode="json"))
    return out


PROFILE_ANSWERS = {
    "first_name": "Zainab",
    "last_name": "Hashmi",
    "full_name": "Zainab Hashmi",
    "email": "zainab@example.com",
    "phone": "+92 300 1234567",
    "country": "Pakistan",
    "linkedin": "https://www.linkedin.com/in/zainab-hashmi",
    "github": "https://github.com/zh-example",
    "website": "https://zainabhashmi.example",
    "current_company": "Tidewater Logistics",
    "work_authorization": "No",
    "requires_sponsorship": "Yes",
    "willing_to_relocate": "Yes",
    "gender": "Decline to self-identify",
    "privacy_consent": "Yes",
    "location": "Karachi, Pakistan",
    "how_did_you_hear": "Company website",
    "start_date": "2027-02-01",
    "years_experience": "7+",
}
