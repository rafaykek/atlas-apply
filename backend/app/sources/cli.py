"""Discovery CLI for integration testing against the configured database.

    python -m app.sources.cli list
    python -m app.sources.cli run <source> [--limit N] [--option key=value ...] [--dry-run]
    python -m app.sources.cli board <ats_type> <slug> [--name "Company"] [--host H --site S] [--limit N] [--dry-run]
    python -m app.sources.cli detect <url-or-company-name> [--website URL]
    python -m app.sources.cli verify <job_id>

Runs synchronously (no worker needed); qualification tasks are queued for the worker as usual.
``--dry-run`` only fetches and prints parsed postings.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any


def _print(message: str, level: str = "info", **_: Any) -> None:
    print(f"[{level}] {message}")


def _parse_options(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        key, _, value = pair.partition("=")
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out


def _summary(result: dict[str, Any]) -> None:
    keys = ("fetched", "new", "updated", "relevant", "new_relevant", "duplicates", "skipped_irrelevant",
            "skipped_old", "expired", "hydrated", "new_companies", "companies_added", "probed")
    print("summary: " + ", ".join(f"{k}={result[k]}" for k in keys if k in result))
    if result.get("skipped"):
        print(f"skipped: {result['skipped']}")
    for title in result.get("new_relevant_titles") or []:
        print(f"  + {title}")
    for err in result.get("errors") or []:
        print(f"  ! {err}")


def _dry(raws: list[Any], limit: int | None) -> None:
    from app.core.settings_store import SearchPrefs
    from app.sources.ingest import check_relevance

    search = SearchPrefs()
    relevant = 0
    for raw in raws[: limit or None]:
        ok, family, _ = check_relevance(raw.title, search)
        relevant += int(ok)
        flag = "+" if ok else " "
        print(f" {flag} [{raw.source}:{raw.native_id}] {raw.title} — {raw.company_name} | {raw.location_raw or '-'}"
              f" | {raw.posted_at.date() if raw.posted_at else '-'} | {family or ''}")
    print(f"dry-run: fetched={len(raws)} relevant={relevant}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.sources.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_run = sub.add_parser("run")
    p_run.add_argument("source")
    p_run.add_argument("--limit", type=int)
    p_run.add_argument("--option", action="append", default=[])
    p_run.add_argument("--dry-run", action="store_true")
    p_board = sub.add_parser("board")
    p_board.add_argument("ats_type")
    p_board.add_argument("slug")
    p_board.add_argument("--name")
    p_board.add_argument("--host")
    p_board.add_argument("--site")
    p_board.add_argument("--limit", type=int)
    p_board.add_argument("--dry-run", action="store_true")
    p_detect = sub.add_parser("detect")
    p_detect.add_argument("target")
    p_detect.add_argument("--website")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("job_id", type=int)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.cmd == "detect":
        from app.intel.ats_detect import detect_ats_details, probe_ats_details

        if args.target.startswith("http"):
            print(detect_ats_details(args.target))
        else:
            print(probe_ats_details(args.target, args.website, use_cache=False))
        return 0

    from app.bootstrap import bootstrap
    from app.db import init_db, session_scope

    init_db()
    bootstrap()

    if args.cmd == "list":
        from app.sources.registry import list_sources

        for info in list_sources():
            state = "on " if info.enabled else "off"
            print(f"{state} {info.name:16} {info.kind:10} {info.label}" + (f"  ({info.status})" if info.status else ""))
        return 0

    from app.agents.discovery import run_company_board, run_source, verify_job

    if args.cmd == "verify":
        print(verify_job(args.job_id))
        return 0

    if args.cmd == "run":
        options = _parse_options(args.option)
        if args.dry_run:
            from app.core.settings_store import SearchPrefs
            from app.sources.registry import get_connector

            search = SearchPrefs()
            raws = []
            for raw in get_connector(args.source).fetch({"keywords": search.search_keywords,
                                                         "max_age_days": search.max_job_age_days, **options}):
                raws.append(raw)
                if args.limit and len(raws) >= args.limit:
                    break
            _dry(raws, args.limit)
            return 0
        result = run_source(args.source, options, logger=_print, force=True, limit=args.limit)
        _summary(result)
        return 0

    # board
    from app.sources.ingest import upsert_company
    from app.sources.registry import get_connector

    config: dict[str, Any] = {}
    if args.host:
        config = {"host": args.host, "site": args.site, "tenant": args.host.split(".")[0]}
    connector = get_connector(args.ats_type)
    if args.dry_run:
        _dry(connector.fetch_board(args.slug, config), args.limit)
        return 0
    with session_scope() as s:
        company, _ = upsert_company(s, args.name or args.slug, ats_type=args.ats_type, ats_slug=args.slug,
                                    ats_config=config, track_jobs=True)
        if not company.ats_type:
            company.ats_type, company.ats_slug = args.ats_type, args.slug
        company_id = company.id
    result = run_company_board(company_id, logger=_print, force=True, limit=args.limit)
    _summary(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
