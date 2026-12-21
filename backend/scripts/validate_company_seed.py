"""Validate (and optionally discover) ATS boards for the curated company registry.

    cd backend && .venv/bin/python scripts/validate_company_seed.py                 # re-validate the seed in place
    .venv/bin/python scripts/validate_company_seed.py --input candidates.json --discover --rejected out.json

For every entry the board endpoint is probed through the connector (all HTTP via app.core.http); an entry is
kept only if the board exists, parses, and belongs to the company (board employer name, or descriptions that
mention the company / its domain). With ``--discover``, entries without a working ``ats_type``/``ats_slug``
are looked up via the company's careers page and likely slugs (``app.intel.ats_detect.probe_ats_details``).
Kept entries get ``validated_at`` and ``jobs_at_validation``; the seed file is rewritten sorted by name.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.intel.ats_detect import (  # noqa: E402
    detect_from_website,
    name_matches,
    probe_ats_details,
    verify_board_identity,
)
from app.sources.base import SourceError  # noqa: E402
from app.sources.registry import SEED_PATH, get_connector  # noqa: E402
from app.sources.text import domain_of  # noqa: E402

FIELDS = ("name", "website", "careers_url", "ats_type", "ats_slug", "ats_config", "tags", "hq_country", "notes")


def _verify(meta: Any, ats: str, slug: str, config: dict[str, Any], name: str, website: str | None) -> tuple[bool, str]:
    """Board exists, lists at least one job, and belongs to this company (not a namesake or a parent)."""
    if not meta.exists:
        return False, "board does not exist"
    if meta.job_count <= 0:
        return False, "board lists no jobs (cannot verify, may be retired)"
    if ats == "workday":
        tenant = str((meta.config or config).get("tenant") or slug)
        stem = (domain_of(website) or "").split(".")[0] if website else ""
        if name_matches(name, tenant) or (stem and stem == tenant.lower()):
            return True, f"workday tenant '{tenant}' with {meta.job_count} jobs"
        return False, f"workday tenant '{tenant}' is not {name} (parent company?)"
    ok, why = verify_board_identity(meta, name, website)
    if not ok and website and meta.name is None:
        # Boards that report no employer name (Ashby, Lever): the company's own site linking to it is proof.
        try:
            linked = detect_from_website(website)
        except Exception:  # noqa: BLE001 - best effort
            linked = None
        if linked is not None and (linked.ats_type, linked.slug.lower()) == (ats, slug.lower()):
            return True, f"{website} links to this board"
    return ok, why


def validate_entry(entry: dict[str, Any], discover: bool) -> tuple[dict[str, Any] | None, str]:
    name, website = entry["name"], entry.get("website")
    ats, slug, config = entry.get("ats_type"), entry.get("ats_slug"), dict(entry.get("ats_config") or {})
    reasons: list[str] = []
    if ats and slug:
        try:
            meta = get_connector(ats).board_meta(slug, config)
            ok, why = _verify(meta, ats, slug, config, name, website)
            if ok:
                return _kept(entry, ats, slug, meta.config or config, meta.job_count, why), why
            reasons.append(f"{ats}/{slug}: {why}")
        except (SourceError, KeyError, NotImplementedError) as exc:
            reasons.append(f"{ats}/{slug}: {exc}")
    if discover:
        try:
            match = probe_ats_details(name, website, use_cache=False)
        except Exception as exc:  # noqa: BLE001
            match = None
            reasons.append(f"discovery failed: {exc}")
        if match is not None and (match.ats_type, match.slug) != (ats, slug):
            meta = get_connector(match.ats_type).board_meta(match.slug, match.config)
            ok, why = _verify(meta, match.ats_type, match.slug, match.config, name, website)
            if ok:
                why = f"discovered {match.ats_type}/{match.slug}; {why}"
                return _kept(entry, match.ats_type, match.slug, meta.config or match.config, meta.job_count, why), why
            reasons.append(f"discovered {match.ats_type}/{match.slug} rejected: {why}")
        else:
            reasons.append("no verifiable board found")
    return None, "; ".join(reasons) or "no ATS configured"


def _kept(entry: dict[str, Any], ats: str, slug: str, config: dict[str, Any], jobs: int, why: str) -> dict[str, Any]:
    out = {k: entry[k] for k in FIELDS if entry.get(k) not in (None, "", [], {})}
    out.update(ats_type=ats, ats_slug=slug, validated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
               jobs_at_validation=jobs, validation_evidence=why)
    if config:
        out["ats_config"] = {k: v for k, v in config.items() if k not in ("company_name",)}
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=SEED_PATH)
    parser.add_argument("--output", type=Path, default=SEED_PATH)
    parser.add_argument("--discover", action="store_true", help="look up boards for entries that fail/lack one")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--rejected", type=Path, help="write rejected entries + reasons here")
    args = parser.parse_args()

    data = json.loads(args.input.read_text(encoding="utf-8"))
    entries = data["companies"] if isinstance(data, dict) else data
    seen: set[str] = set()
    unique = []
    for e in entries:
        key = e["name"].strip().lower()
        if key not in seen:
            seen.add(key)
            unique.append(e)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda e: validate_entry(e, args.discover), unique))
    kept, rejected, boards = [], [], set()
    for entry, (result, why) in zip(unique, results, strict=True):
        if result is None:
            rejected.append({"name": entry["name"], "website": entry.get("website"), "reason": why})
            print(f"  DROP {entry['name']}: {why}")
            continue
        board = (result["ats_type"], result["ats_slug"].lower())
        if board in boards:
            rejected.append({"name": entry["name"], "reason": f"duplicate board {board}"})
            continue
        boards.add(board)
        kept.append(result)
        print(f"  KEEP {result['name']}: {result['ats_type']}/{result['ats_slug']} ({result['jobs_at_validation']} jobs;"
              f" {why})")
    kept.sort(key=lambda e: e["name"].lower())
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "description": "Curated companies tracked by Atlas Apply. Every board was probed and verified by "
                       "backend/scripts/validate_company_seed.py; only validated entries are kept.",
        "companies": kept,
    }
    args.output.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.rejected:
        args.rejected.write_text(json.dumps(rejected, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nkept {len(kept)} / {len(unique)}")
    print("by ATS:", dict(Counter(e["ats_type"] for e in kept).most_common()))
    print("by country:", dict(Counter(e.get("hq_country") or "?" for e in kept).most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
