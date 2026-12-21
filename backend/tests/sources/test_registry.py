"""Source registry metadata and company seed idempotency."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from app.core.settings_store import update_section
from app.models import Company
from app.sources.registry import SOURCES, get_connector, list_sources, load_seed, seed_companies


def test_sources_metadata_and_connectors():
    for name, spec in SOURCES.items():
        assert spec.kind in ("ats", "aggregator", "feed", "email", "directory")
        if spec.connector:
            conn = get_connector(name)
            assert conn.name == name and conn.kind == spec.kind
    for name in ("linkedin", "indeed", "wellfound", "otta", "glassdoor"):
        assert SOURCES[name].connector is None and "terms" in SOURCES[name].compliance_note
        with pytest.raises(KeyError):
            get_connector(name)


def test_list_sources_enabled_override(db):
    update_section(db, "sources", {"enabled": {"remoteok": False}})
    db.commit()
    infos = {i.name: i for i in list_sources(db)}
    assert infos["remoteok"].enabled is False and infos["himalayas"].enabled is True
    assert infos["email_alerts"].requires == "imap"
    assert infos["linkedin"].via == "email_alerts"


def test_shipped_seed_is_validated():
    entries = load_seed()
    assert len(entries) >= 150
    for e in entries:
        assert e["ats_type"] and e["ats_slug"] and e["validated_at"] and e["name"]
        if e["ats_type"] == "workday":
            assert {"host", "site"} <= set(e["ats_config"])


def test_seed_companies_idempotent(db, tmp_path):
    assert seed_companies(db) == 0  # the shipped registry is not loaded implicitly into test databases
    assert seed_companies(db, force=True) >= 150
    db.commit()
    total = db.scalar(select(func.count(Company.id)))
    assert total >= 150
    assert seed_companies(db, force=True) == 0  # unchanged file -> no-op
    seed = tmp_path / "seed.json"
    first = load_seed()[0]
    company = db.scalar(select(Company).where(Company.ats_slug == first["ats_slug"]))
    company.track_jobs = False  # the user stopped tracking it
    db.commit()
    seed.write_text(json.dumps({"companies": [first, {"name": "Brand New Co", "website": "https://brandnew.example",
                                                     "ats_type": "lever", "ats_slug": "brandnew", "tags": ["eu"]}]}))
    assert seed_companies(db, seed) == 1
    assert seed_companies(db, seed) == 0
    db.commit()
    assert db.scalar(select(func.count(Company.id))) == total + 1
    db.refresh(company)
    assert company.track_jobs is False  # user choice survives re-seeding
    new = db.scalar(select(Company).where(Company.ats_slug == "brandnew"))
    assert new.track_jobs and new.normalized_name == "brand new co" and new.domain == "brandnew.example"
