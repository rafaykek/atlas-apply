"""End-to-end smoke test against a *running* Atlas Apply (API + worker).

Drives the real HTTP API the dashboard uses: login → system health → run real discovery sources →
wait for the pipeline (qualify → match) → prepare one application → check the Approval Center.
It never approves anything, so nothing can be submitted or sent.

    .venv/bin/python scripts/e2e_smoke.py --base http://127.0.0.1:8000 --email you@example.com --password ...
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

import httpx

OK = "\033[32m✓\033[0m"
BAD = "\033[31m✗\033[0m"
failures: list[str] = []


def check(cond: bool, label: str, detail: Any = "") -> bool:
    print(f"  {OK if cond else BAD} {label}" + (f" — {detail}" if detail not in ("", None) else ""))
    if not cond:
        failures.append(label)
    return cond


def wait_for(fn, timeout: float, every: float = 3.0, label: str = ""):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    print(f"  … timed out waiting for {label}")
    return last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--setup-token", default=None)
    ap.add_argument("--sources", default="remotive,arbeitnow,himalayas", help="comma-separated source names to run")
    ap.add_argument("--timeout", type=float, default=600)
    args = ap.parse_args()

    c = httpx.Client(base_url=args.base, headers={"X-Atlas-CSRF": "1"}, timeout=60)

    print("1. API + auth")
    check(c.get("/api/health").json().get("status") == "ok", "health")
    st = c.get("/api/auth/setup-status").json()
    if st["needs_setup"]:
        r = c.post("/api/auth/setup", json={"email": args.email, "password": args.password, "name": "Owner",
                                            "setup_token": args.setup_token})
        check(r.status_code == 200, "created owner account", r.text[:200] if r.status_code != 200 else "")
    else:
        r = c.post("/api/auth/login", json={"email": args.email, "password": args.password})
        check(r.status_code == 200, "logged in", r.text[:200] if r.status_code != 200 else "")
    if failures:
        return 1

    print("2. System")
    sysst = c.get("/api/system/status").json()
    check(sysst["worker"]["alive"], "worker alive", sysst["worker"].get("worker_id"))
    check(not sysst.get("module_errors"), "all modules loaded", sysst.get("module_errors"))
    print(f"     database={sysst['database']} llm_configured={sysst['llm_configured']} "
          f"dry_run={sysst['submission_dry_run']} queue={sysst['queue']}")
    for path in ("/api/overview", "/api/approvals", "/api/agents", "/api/schedules", "/api/settings",
                 "/api/integrations", "/api/sources", "/api/costs", "/api/profile", "/api/documents",
                 "/api/applications/board", "/api/contacts", "/api/companies", "/api/notifications"):
        r = c.get(path)
        check(r.status_code == 200, f"GET {path}", r.text[:160] if r.status_code != 200 else "")

    print("3. Discovery (real public sources)")
    sources = {s["name"]: s for s in c.get("/api/sources").json()}
    print(f"     {len(sources)} sources registered: {', '.join(sorted(sources))}")
    task_ids = []
    for name in [s.strip() for s in args.sources.split(",") if s.strip()]:
        if name not in sources:
            check(False, f"source {name} registered")
            continue
        r = c.post(f"/api/sources/{name}/run")
        if check(r.status_code == 200, f"run {name}", r.text[:160] if r.status_code != 200 else ""):
            task_ids.append(r.json()["task_id"])

    def tasks_done():
        items = c.get("/api/tasks", params={"kind": "discovery.source", "page_size": 200}).json()["items"]
        by_id = {t["id"]: t for t in items}
        states = [by_id.get(t, {}).get("status") for t in task_ids]
        return states if all(s in ("succeeded", "dead", "cancelled") for s in states) else None

    states = wait_for(tasks_done, args.timeout, label="discovery tasks")
    check(bool(states) and all(s == "succeeded" for s in states), "discovery tasks succeeded", states)
    total = c.get("/api/jobs", params={"active_only": "true", "include_filtered": "true", "page_size": 1}).json()["total"]
    check(total > 0, "jobs discovered", total)

    print("4. Pipeline (qualification → matching)")

    def scored():
        r = c.get("/api/jobs", params={"sort": "priority", "order": "desc", "page_size": 20}).json()
        items = [j for j in r["items"] if j.get("priority_score") is not None]
        return items or None

    top = wait_for(scored, args.timeout, label="scored jobs") or []
    check(bool(top), "jobs qualified and scored", len(top))
    facets = c.get("/api/jobs/facets").json()
    print(f"     categories: {facets.get('categories')}")
    print(f"     stages:     {facets.get('stages')}")
    for j in top[:8]:
        print(f"     {j['priority_score']:>5.1f} {j['category']:<22} {j['company_name'][:22]:<22} {j['title'][:50]}")
    if top:
        detail = c.get(f"/api/jobs/{top[0]['id']}").json()
        check(bool(detail.get("match_explanation")), "top job has a match explanation",
              (detail.get("match_explanation") or {}).get("summary", "")[:120])

    print("5. Application preparation (no approval, nothing is submitted)")
    candidate = next((j for j in top if not j.get("application_id")), None)
    if candidate:
        r = c.post(f"/api/jobs/{candidate['id']}/prepare-application")
        check(r.status_code == 200, f"prepare application for job {candidate['id']}", r.text[:160])

        def prepared():
            apps = c.get("/api/applications", params={"page_size": 50}).json()["items"]
            a = next((x for x in apps if x["job_id"] == candidate["id"]), None)
            return a if a and a["status"] not in ("drafting",) else None

        app = wait_for(prepared, args.timeout, label="application preparation")
        if check(bool(app), "application prepared", app and app["status"]):
            d = c.get(f"/api/applications/{app['id']}").json()
            check(d.get("cv_document") is not None, "tailored CV attached",
                  (d.get("cv_document") or {}).get("title"))
            print(f"     status={d['status']} unresolved={d['unresolved_count']} questions={len(d['questions'])} "
                  f"qa={d.get('qa_status')}")
    appr = c.get("/api/approvals").json()
    print(f"     Approval Center counts: {appr['counts']}")
    check(appr["counts"]["human_requests"] >= 1, "profile confirmations are waiting for the user")

    print()
    if failures:
        print(f"{BAD} {len(failures)} check(s) failed: {failures}")
        return 1
    print(f"{OK} end-to-end smoke passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
