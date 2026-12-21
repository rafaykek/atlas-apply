"""Company intelligence agent: deterministic phase (respx) and Claude research phase (FakeLLM)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import respx
from sqlalchemy import select

from app.agents import company_intel as ci
from app.models.tables import AgentEvent, Company, CompanyResearch, Job
from tests.conftest import FakeLLM, make_ctx

RECENT = (datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
HOMEPAGE = """<!doctype html><html><head>
<title>Acme AI — Retrieval agents for enterprise support</title>
<meta name="description" content="Acme AI builds retrieval-augmented agents that resolve enterprise support tickets.">
<meta property="og:site_name" content="Acme AI">
<link rel="alternate" type="application/rss+xml" href="/blog/rss.xml">
</head><body>
<a href="/docs">Docs</a> <a href="/blog">Blog</a> <a href="/careers">Careers</a> <a href="/about">About</a>
<a href="https://github.com/acme-ai">GitHub</a> <a href="https://www.linkedin.com/company/acme-ai">LinkedIn</a>
<p>Trusted by support teams at 40 companies.</p>
</body></html>"""
FEED = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>Acme blog</title>
<item><title>Launching Acme Agents 2.0</title><link>https://acme.ai/blog/agents-2</link>
<pubDate>{(datetime.now(UTC) - timedelta(days=5)).strftime("%a, %d %b %Y %H:%M:%S +0000")}</pubDate></item>
</channel></rss>"""
REPOS = [
    {"name": "acme-rag", "description": "Retrieval toolkit", "stargazers_count": 420, "language": "Python",
     "topics": ["rag", "llm"], "pushed_at": RECENT, "html_url": "https://github.com/acme-ai/acme-rag",
     "fork": False, "archived": False},
    {"name": "acme-ui", "description": "Widget", "stargazers_count": 12, "language": "TypeScript", "topics": [],
     "pushed_at": RECENT, "html_url": "https://github.com/acme-ai/acme-ui", "fork": False, "archived": False},
]


@pytest.fixture(autouse=True)
def fast_http(monkeypatch):
    import app.core.http as h

    monkeypatch.setattr(h, "_http", None)
    monkeypatch.setattr(h.PoliteHttp, "_throttle", lambda self, host: None)
    monkeypatch.setattr(h.PoliteHttp, "_sleep_backoff", staticmethod(lambda *a, **k: None))
    yield
    h._http = None


@pytest.fixture
def web():
    with respx.mock(assert_all_called=False) as router:
        router.get("https://blocked.example/robots.txt").respond(200, text="User-agent: *\nDisallow: /")
        router.get(url__regex=r"^https://[^/]+/robots\.txt$").respond(404)
        router.get("https://acme.ai/").respond(200, html=HOMEPAGE)
        router.get("https://acme.ai/blog/rss.xml").respond(200, text=FEED,
                                                            headers={"content-type": "application/rss+xml"})
        router.route(host="api.github.com", path="/orgs/acme-ai/repos").respond(200, json=REPOS)
        router.route(host="www.linkedin.com").respond(200, html="<html>should never be fetched</html>")
        router.route(host="linkedin.com").respond(200, html="<html>should never be fetched</html>")
        router.route(host="acme.ai").respond(404)
        yield router


def seed(db) -> int:
    company = Company(name="Acme AI", normalized_name="acme ai", website="https://acme.ai/")
    db.add(company)
    db.flush()
    db.add(Job(company_id=company.id, company_name="Acme AI", source="greenhouse", source_job_id="1",
               title="Applied AI Engineer", skills_required=["Python", "Kubernetes"],
               description_text="We build RAG agents in Python with FastAPI and PyTorch on Kubernetes."))
    db.commit()
    return company.id


def run(company_id: int, llm=None, **payload) -> dict:
    ctx = make_ctx("company.research", "company_intel", {"company_id": company_id, **payload}, llm=llm)
    return ci.research_company(ctx, {"company_id": company_id, **payload})


def linkedin_called(router) -> bool:
    return any("linkedin.com" in str(call.request.url) for call in router.calls)


def test_deterministic_phase_without_claude(db, web):
    company_id = seed(db)

    out = run(company_id)

    assert out["status"] == "ok" and out["method"] == "deterministic"
    db.expire_all()
    company = db.get(Company, company_id)
    research = db.scalars(select(CompanyResearch).where(CompanyResearch.company_id == company_id)).one()
    assert research.method == "deterministic" and research.model is None
    urls = {s["url"] for s in research.sources}
    assert "https://acme.ai/" in urls
    assert research.dossier["github"]["org"] == "acme-ai"
    assert research.dossier["recent_developments"][0]["url"] == "https://acme.ai/blog/agents-2"
    assert research.dossier["opportunities"] == []  # never invented without evidence
    assert company.github_org == "acme-ai" and company.research_status == "done"
    assert company.last_researched_at is not None
    assert {"Python", "Kubernetes", "FastAPI"} <= set(company.tech_stack)
    assert company.description and "retrieval-augmented" in company.description
    assert company.linkedin_url == "https://www.linkedin.com/company/acme-ai"  # recorded, not fetched
    assert 0 <= company.quality_score <= 100 and company.quality_notes
    assert not linkedin_called(web)
    msgs = [e.message for e in db.scalars(select(AgentEvent).where(AgentEvent.agent == "company_intel")).all()]
    assert any(m.startswith("Analyzing Acme AI") and "product, stack and engineering direction" in m for m in msgs)

    assert run(company_id)["status"] == "skipped"  # fresh within 21 days
    assert run(company_id, force=True)["status"] == "ok"


def test_github_rate_limit_is_tolerated(db, web):
    web.route(host="api.github.com", path="/orgs/acme-ai/repos").respond(403, json={"message": "rate limit"})
    company_id = seed(db)
    out = run(company_id)
    assert out["status"] == "ok"
    db.expire_all()
    research = db.scalars(select(CompanyResearch)).one()
    assert any("rate limit" in n for n in research.dossier["collection_notes"])


def dossier_draft(blog_url: str) -> dict:
    return {
        "summary": "Acme AI sells retrieval agents for enterprise support teams.",
        "product": "Retrieval-augmented support agents",
        "problems_solved": ["Ticket deflection"],
        "customers": [{"text": "Used by enterprise support teams", "source_url": "https://acme.ai/"},
                      {"text": "Fortune 500 customer", "source_url": "https://rumours.example/acme"}],
        "tech_stack": ["Python", "PyTorch"],
        "engineering_direction": [{"text": "Moving to multi-agent orchestration", "source_url": blog_url}],
        "recent_developments": [{"title": "Agents 2.0", "detail": "Launch", "url": blog_url, "date": "2026-11"}],
        "opportunities": [
            {"observation": "Agents 2.0 adds multi-step tool use", "evidence_url": blog_url,
             "suggestion": "Evaluation harnesses for multi-step agents", "relevance": "Candidate built LangGraph agents"},
            {"observation": "Hallucination complaints", "evidence_url": "https://unknown.example/thread",
             "suggestion": "Guardrails", "relevance": "RAG work"},
            {"observation": "Agents 2.0 adds memory", "evidence_url": blog_url,
             "suggestion": "Improve memory", "relevance": "I have used Acme Agents in production"},
        ],
        "candidate_fit": [{"point": "Production RAG systems match their core product", "kb_refs": ["skill:RAG"]},
                          {"point": "Ran a 500-person team", "kb_refs": ["exp-does-not-exist"]}],
        "hiring_signals": [{"text": "Hiring applied AI engineers", "source_url": "https://acme.ai/"}],
        "traction_signals": [],
        "risks": [{"risk": "Small team", "evidence_url": "https://nowhere.example/"}],
        "outreach_angles": ["Their multi-agent roadmap"],
        "injection_detected": False,
        "facts": {"hq_city": "Berlin", "hq_country": "Germany", "size": "11-50", "size_evidence_url": blog_url,
                  "funding_stage": "Series A", "funding_evidence_url": blog_url, "remote_policy": "hybrid",
                  "remote_evidence_url": "", "industries": ["Customer support"], "founded_year": "2022"},
    }


def test_llm_phase_drops_unsourced_items(db, web):
    blog_url = "https://acme.ai/blog/agents-2"
    sources = [{"url": blog_url, "title": "Launching Acme Agents 2.0"},
               {"url": "https://techcrunch.com/acme-series-a", "title": "Acme AI raises Series A"}]
    llm = FakeLLM({"company.research:": (dossier_draft(blog_url), sources, "Acme AI raised a Series A in 2025.")})
    company_id = seed(db)

    out = run(company_id, llm=llm)

    assert out["status"] == "ok" and out["method"] == "llm_web" and out["dropped_items"] >= 5, out
    call = llm.calls[0]
    assert call["purpose"] == f"company.research:company:{company_id}"
    assert "linkedin.com" in call["fetch_blocked_domains"] and call["max_searches"] <= 5
    db.expire_all()
    research = db.scalars(select(CompanyResearch).where(CompanyResearch.method == "llm_web")).one()
    d = research.dossier
    assert [o["evidence_url"] for o in d["opportunities"]] == [blog_url]  # unknown URL + product-use claim dropped
    assert d["customers"] and not any("Fortune 500" in str(c) for c in d["customers"])
    assert d["candidate_fit"] == ["Production RAG systems match their core product"]
    assert d["risks"] == []
    assert any(s["url"] == "https://techcrunch.com/acme-series-a" for s in research.sources)
    company = db.get(Company, company_id)
    assert company.funding_stage == "Series A" and company.size == "11-50"
    assert not linkedin_called(web)


def test_llm_failure_falls_back_to_deterministic(db, web):
    from app.llm.client import LLMNotConfigured

    def boom(**_):
        raise LLMNotConfigured("no key")

    class RaisingLLM(FakeLLM):
        def research(self, **kwargs):
            self.calls.append(kwargs)
            boom()

    company_id = seed(db)
    out = run(company_id, llm=RaisingLLM())
    assert out["status"] == "ok" and out["method"] == "deterministic"


def test_fetch_page_refuses_linkedin_and_honours_robots(web):
    notes: list[str] = []
    assert ci.fetch_page("https://www.linkedin.com/in/someone", notes) is None
    assert ci.fetch_page("https://blocked.example/team", notes) is None
    assert not linkedin_called(web)
    assert not any(c.request.url.path == "/team" for c in web.calls)


def test_unsupported_numbers_and_product_use_guards():
    assert ci.implies_product_use("I have used Acme Agents in production")
    assert not ci.implies_product_use("They rely on their own GPU cluster")
