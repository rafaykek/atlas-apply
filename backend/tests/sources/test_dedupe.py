"""Cross-source dedupe: normalisation, fingerprints, URL canonicalisation, fuzzy titles, canonical choice."""

from __future__ import annotations

from sqlalchemy import select

from app.core.settings_store import SearchPrefs
from app.intel.dedupe import (
    canonical_url,
    duplicate_cluster_ids,
    find_duplicate,
    fingerprint,
    location_key,
    normalize_company,
    normalize_title,
    titles_match,
)
from app.models import Application, Company, Job, JobStage, Task
from app.sources.base import RawJob
from app.sources.ingest import Ingestor


def test_normalize_company_and_title():
    assert normalize_company("Hugging Face, Inc.") == "hugging face"
    assert normalize_company("Personio SE & Co. KG") == "personio"
    assert normalize_company("deepset GmbH") == normalize_company("Deepset") == "deepset"
    assert normalize_company("Mollie B.V.") == "mollie" and normalize_company("Acme Pvt. Ltd.") == "acme"
    assert normalize_title("Senior Software Engineer (m/w/d) - Remote, EU") == "senior software engineer"
    assert normalize_title("Sr. ML Engineer | London") == "senior machine learning engineer"
    assert normalize_title("Backend Engineer (REQ-12345)") == "backend engineer"
    assert normalize_title("Full-Stack Developer [Remote]") == "fullstack developer"
    assert normalize_title("Software Engineer (Backend)") == "software engineer backend"


def test_fingerprint_location_key():
    assert location_key("Remote - Worldwide") == "remote"
    assert location_key("Berlin, Germany") == "de" and location_key("San Francisco, CA") == "us"
    assert location_key("Berlin (Hybrid)") == "de"
    a = fingerprint("Acme GmbH", "Senior AI Engineer (f/m/d)", "de")
    assert a == fingerprint("ACME", "Sr. AI Engineer - Berlin", "de") != fingerprint("Acme", "Senior AI Engineer", "gb")


def test_titles_match_guards():
    assert titles_match("Senior Backend Engineer, Payments", "Senior Backend Engineer - Payments (Remote)")
    assert not titles_match("Software Engineer", "Senior Software Engineer")  # different level
    assert not titles_match("Software Engineer, Backend", "Software Engineer, Frontend")
    assert not titles_match("AI Engineer", "AI Engineer II")


def test_canonical_url():
    assert canonical_url("https://jobs.lever.co/acme/0b6c3e2a-1111-2222-3333-444455556666/apply?lever-source=x") == \
        canonical_url("https://jobs.lever.co/acme/0b6c3e2a-1111-2222-3333-444455556666")
    assert canonical_url("https://www.acme.com/jobs/42/?utm_source=hn") == canonical_url("https://acme.com/jobs/42")


def _raw(source: str, sid: str, title: str, company: str = "Acme AI", **kw) -> RawJob:
    return RawJob(source=source, source_job_id=sid, company_name=company, title=title,
                  description_text="Build LLM agents in Python.", **kw)


def _ingest(source, raws, **kw):
    return Ingestor(source=source, search=SearchPrefs(), store_irrelevant=source == "greenhouse", **kw).run(raws)


def test_cross_source_duplicate_prefers_ats_and_queues_once(db):
    company = Company(name="Acme AI", normalized_name="acme ai", ats_type="greenhouse", ats_slug="acme")
    db.add(company)
    db.commit()
    # aggregator copy arrives first
    s1 = _ingest("remoteok", [_raw("remoteok", "111", "Senior AI Engineer", location_raw="Remote",
                                   apply_url="https://remoteok.com/l/111", remote=True)])
    assert s1.new_relevant == 1 and len(s1.queued_job_ids) == 1
    agg = db.scalar(select(Job).where(Job.source == "remoteok"))
    # the same role on the company's ATS board (title has a location suffix)
    s2 = _ingest("greenhouse", [_raw("greenhouse", "acme:9", "Senior AI Engineer - Remote", location_raw="Remote",
                                     apply_url="https://boards.greenhouse.io/acme/jobs/9")], company_id=company.id)
    db.expire_all()
    ats = db.scalar(select(Job).where(Job.source == "greenhouse"))
    agg = db.get(Job, agg.id)
    assert ats.stage == JobStage.DISCOVERED.value and ats.duplicate_of_id is None
    assert agg.stage == JobStage.DUPLICATE.value and agg.duplicate_of_id == ats.id
    assert ats.also_seen_on[0]["source"] == "remoteok"
    assert s2.queued_job_ids == [ats.id]
    # a third listing (HN) of the same role links to the ATS posting -> duplicate, nothing queued
    s3 = _ingest("hackernews", [_raw("hackernews", "555", "Senior AI Engineer", company="Acme AI (YC W24)",
                                     apply_url="https://boards.greenhouse.io/acme/jobs/9?gh_src=hn")])
    assert s3.duplicates == 1 and s3.queued_job_ids == []
    db.expire_all()
    assert {e["source"] for e in db.get(Job, ats.id).also_seen_on} == {"remoteok", "hackernews"}
    assert duplicate_cluster_ids(db, agg.id) == {ats.id, agg.id, db.scalar(select(Job.id).where(Job.source == "hackernews"))}
    qualify = db.scalars(select(Task).where(Task.kind == "qualify.job")).all()
    assert {t.entity_id for t in qualify} == {agg.id, ats.id}  # the aggregator copy was queued before the ATS one


def test_application_pins_canonical(db):
    company = Company(name="Globex", normalized_name="globex")
    db.add(company)
    db.commit()
    _ingest("himalayas", [_raw("himalayas", "g1", "Backend Engineer", company="Globex", location_raw="Worldwide",
                               remote=True)])
    first = db.scalar(select(Job).where(Job.source == "himalayas"))
    db.add(Application(job_id=first.id, company_id=company.id))
    db.commit()
    _ingest("greenhouse", [_raw("greenhouse", "globex:1", "Backend Engineer", company="Globex",
                                location_raw="Remote")], company_id=company.id)
    db.expire_all()
    ats = db.scalar(select(Job).where(Job.source == "greenhouse"))
    assert ats.stage == JobStage.DUPLICATE.value and ats.duplicate_of_id == first.id  # never two applications


def test_fuzzy_requires_compatible_location(db):
    company = Company(name="Initech", normalized_name="initech")
    db.add(company)
    db.commit()
    _ingest("arbeitnow", [_raw("arbeitnow", "a1", "Python Developer", company="Initech", location_raw="Berlin")])
    raw = _raw("weworkremotely", "w1", "Python Developer", company="Initech", location_raw="London, UK")
    assert find_duplicate(db, raw) is None
    raw_remote = _raw("weworkremotely", "w2", "Python Developer (Remote)", company="Initech", remote=True)
    assert find_duplicate(db, raw_remote) is not None


def test_direct_posting_replaces_listing_url_on_a_pinned_canonical(db):
    from app.intel.dedupe import mark_duplicate
    from app.models import Application, Job, Task

    listing = Job(source="arbeitnow", source_job_id="a:1", title="AI Engineer", company_name="Acme", fingerprint="x1",
                  apply_url="https://www.arbeitnow.com/jobs/companies/acme/ai-engineer-1", is_active=True)
    direct = Job(source="ashby", source_job_id="acme:1", title="AI Engineer", company_name="Acme", fingerprint="x1",
                 apply_url="https://jobs.ashbyhq.com/acme/1/application", is_active=True)
    db.add_all([listing, direct])
    db.flush()
    db.add(Application(job_id=listing.id, status="needs_review", method="manual", apply_url=listing.apply_url))
    db.flush()
    db.refresh(listing)
    mark_duplicate(db, listing, direct)
    db.flush()
    app = listing.application
    assert listing.apply_url == direct.apply_url and listing.raw["listing_apply_url"].startswith("https://www.arbeitnow")
    assert app.apply_url == direct.apply_url and app.method == "ashby"
    assert db.query(Task).filter(Task.kind == "application.prepare", Task.entity_id == listing.id).count() == 1


def test_registry_spelling_is_used_for_a_case_only_difference(db):
    db.add(Company(name="Anthropic", normalized_name="anthropic", ats_type="greenhouse", ats_slug="anthropic"))
    db.commit()
    _ingest("arbeitnow", [_raw("arbeitnow", "an-1", "Applied AI Engineer", company="anthropic",
                               location_raw="Munich", apply_url="https://www.arbeitnow.com/jobs/x")])
    job = db.scalar(select(Job).where(Job.source == "arbeitnow"))
    assert job.company_name == "Anthropic" and job.company_id is not None
