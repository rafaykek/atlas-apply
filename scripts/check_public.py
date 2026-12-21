#!/usr/bin/env python3
"""Pre-push privacy guard: fail if anything git would publish contains private data.

    make check-public            # or: backend/.venv/bin/python scripts/check_public.py

Checks exactly what git would publish (tracked files + untracked files that are not ignored):

  1. forbidden paths   .env, anything under data/, CVs/documents, key material, databases, dumps
  2. secret patterns   API keys, tokens, private keys, credentials in URLs
  3. your identifiers  name, email, phone, profile links; read from data/candidate/profile.json, the PDF
                       metadata of your CV in data/candidate/, and an optional gitignored `.privacy-terms`
                       file (one term per line) for anything else (home address, employer you want hidden…)
  4. verbatim CV text  any run of 8 consecutive words copied from your master CV into a publishable file
  5. git identity      warns if commits would carry a personal email

Findings print as `path:line  rule`; matched values are never printed. Exit status 1 if anything is found.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_DOCS = {"backend/tests/fixtures/example_cv.pdf", ".env.example"}  # fictional example CV; env template (no values)
SHINGLE = 8  # words in a row copied from your CV that count as a leak
SHINGLE_MAX = 2  # shared runs tolerated per file (common phrases like "bachelor of science in artificial")

FORBIDDEN_PATH = re.compile(
    r"(^|/)(\.env(\..+)?|id_rsa.*|id_ed25519.*|.*\.(pem|key|p12|pfx|sqlite3?|db|dump|log|docx?|odt|rtf|pdf))$"
    r"|^data/(?!\.gitkeep$)|^private/|(^|/)(storage_state|cookies)[^/]*\.json$",
    re.I,
)
SECRETS = {
    "anthropic key": r"sk-ant-[A-Za-z0-9_-]{10,}",
    "api key (sk-)": r"\bsk-[A-Za-z0-9]{32,}",
    "github token": r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}",
    "aws access key": r"\bAKIA[0-9A-Z]{16}\b",
    "google api key": r"\bAIza[0-9A-Za-z_-]{30,}",
    "slack token/webhook": r"\bxox[baprs]-[A-Za-z0-9-]{10,}|hooks\.slack\.com/services/\w+",
    "private key block": r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY",
    "jwt": r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}",
    "telegram bot token": r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}",
    "credentials in url": r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:(?!\$\{|\{|<|%|x{3,}|\*)[^\s@'\"/]{6,}@(?!example\.)",
    "discord webhook": r"discord(?:app)?\.com/api/webhooks/\d+",
}
PLACEHOLDER_URL_PASSWORDS = {"atlas-local-only"}  # documented local-only default in docker-compose.yml


def git_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode()
    return [f for f in out.split("\0") if f and (ROOT / f).is_file()]


def pdf_text_and_meta(path: Path) -> tuple[str, str]:
    try:
        import pypdf
    except ImportError:
        return "", ""
    try:
        r = pypdf.PdfReader(str(path))
        meta = " ".join(str(v) for v in (r.metadata or {}).values())
        return "\n".join(p.extract_text() or "" for p in r.pages), meta
    except Exception:
        return "", ""


def read_text(rel: str) -> str:
    p = ROOT / rel
    if p.suffix.lower() == ".pdf":
        text, meta = pdf_text_and_meta(p)
        return text + "\n" + meta
    if p.stat().st_size > 3_000_000:
        return ""
    return p.read_bytes().decode("utf-8", "ignore")


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9%+.#/'’-]*", text.lower())


def private_terms() -> tuple[list[re.Pattern], list[str]]:
    """Regexes for the owner's identifiers, plus notes about which sources were available."""
    raw: list[str] = []
    notes: list[str] = []
    profile = ROOT / "data/candidate/profile.json"
    if profile.is_file():
        try:
            basics = json.loads(profile.read_text())["cv"]["basics"]
            raw += [basics.get("name", ""), basics.get("email", ""), basics.get("phone", "")]
            raw += [p for p in re.split(r"\s+", basics.get("name", "")) if len(p) >= 4]
            raw += [basics.get("email", "").split("@")[0]]
            for link in basics.get("links", []):
                url = re.sub(r"^https?://(www\.)?", "", link.get("url", "")).rstrip("/")
                raw += [url, url.rsplit("/", 1)[-1]]
            notes.append("data/candidate/profile.json")
        except (OSError, ValueError, KeyError, AttributeError):
            notes.append("data/candidate/profile.json (unreadable, skipped)")
    for pdf in sorted((ROOT / "data/candidate").glob("*.pdf")):
        _, meta = pdf_text_and_meta(pdf)
        raw += [m for m in re.findall(r"[A-Za-z][A-Za-z .'-]{4,}", meta) if " " in m.strip()]
    terms_file = ROOT / ".privacy-terms"
    if terms_file.is_file():
        raw += [ln.strip() for ln in terms_file.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
        notes.append(".privacy-terms")
    pats: list[re.Pattern] = []
    for t in dict.fromkeys(x.strip() for x in raw if x and len(x.strip()) >= 4):
        digits = re.sub(r"\D", "", t)
        if re.fullmatch(r"\+?[\d\s().-]{8,}", t) and len(digits) >= 8:  # phone: tolerate any separators
            pats.append(re.compile(r"\+?" + r"[\s().-]*".join(digits)))
        else:
            pats.append(re.compile(re.escape(t), re.I))
    return pats, notes


def _strings(o: object):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)


def cv_shingles() -> tuple[set[str], list[str]]:
    """Runs of SHINGLE words from your own material: CV PDFs, plus the parts of profile.json that are about you
    (CV data, facts, saved answers, defaults, positioning). Confirmation questions are Atlas Apply's own templates and
    are left out, so the shipped example profile doesn't match them."""
    texts: list[str] = []
    srcs: list[str] = []
    for pdf in sorted((ROOT / "data/candidate").glob("*.pdf")):
        text, _ = pdf_text_and_meta(pdf)
        texts.append(text)
        srcs.append(pdf.name)
    profile = ROOT / "data/candidate/profile.json"
    if profile.is_file():
        try:
            data = json.loads(profile.read_text())
            mine = {k: data.get(k) for k in ("cv", "facts", "application_defaults", "positioning")}
            mine["answers"] = [a.get("answer") for a in data.get("answer_bank", []) if isinstance(a, dict)]
            mine["confirmed"] = [c.get("answer") for c in data.get("confirmations", []) if isinstance(c, dict)]
            texts.append("\n".join(_strings(mine)))
            srcs.append("profile.json")
        except (OSError, ValueError, AttributeError):
            pass
    sh: set[str] = set()
    for text in texts:
        w = words(text)
        for i in range(len(w) - SHINGLE + 1):
            run = w[i : i + SHINGLE]
            if sum(len(x) >= 4 for x in run) >= 3:  # skip runs of codes like "de nl gb ca us se dk fi"
                sh.add(" ".join(run))
    return sh, srcs


def main() -> int:
    files = git_files()
    findings: list[str] = []
    print(f"checking {len(files)} files that git would publish")

    for f in files:
        if f in ALLOWED_DOCS:
            continue
        if FORBIDDEN_PATH.search(f) and f not in ("data/.gitkeep",):
            findings.append(f"{f}  forbidden path (belongs in data/ or .gitignore, never in the repo)")

    term_pats, term_sources = private_terms()
    shingles, cv_sources = cv_shingles()
    secret_res = {k: re.compile(v) for k, v in SECRETS.items()}
    for f in files:
        if f == "scripts/check_public.py":
            continue
        text = read_text(f)
        if not text:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for name, rx in secret_res.items():
                m = rx.search(line)
                if m and not any(p in line for p in PLACEHOLDER_URL_PASSWORDS):
                    findings.append(f"{f}:{n}  secret pattern: {name}")
            # The copyright holder's name in LICENSE is deliberate authorship, not leaked data.
            if f == "LICENSE" and line.startswith("Copyright (c)"):
                continue
            for pat in term_pats:
                if pat.search(line):
                    findings.append(f"{f}:{n}  your identifier (name/email/phone/handle) appears")
                    break
        if shingles:
            w = words(text)
            hits = {" ".join(w[i : i + SHINGLE]) for i in range(len(w) - SHINGLE + 1)} & shingles
            if len(hits) > SHINGLE_MAX:
                findings.append(f"{f}  {len(hits)} runs of {SHINGLE}+ words copied verbatim from your master CV")

    ident = subprocess.run(["git", "config", "user.email"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    warnings = []
    if not ident:
        warnings.append("git user.email is not set; set a GitHub noreply address before committing "
                        "(github.com/settings/emails) so your real email isn't in the history")
    elif not ident.endswith("@users.noreply.github.com"):
        warnings.append("git user.email is not a GitHub noreply address; commits will publish it")

    print("identifier sources: " + (", ".join(term_sources) or "none found (add a .privacy-terms file)"))
    print("master CV compared: " + (", ".join(cv_sources) or "none (data/candidate/*.pdf missing or pypdf not installed)"))
    for w in warnings:
        print(f"warning: {w}")
    if findings:
        print(f"\nNOT SAFE TO PUSH: {len(findings)} finding(s)")
        for item in dict.fromkeys(findings):
            print("  " + item)
        return 1
    print("\nOK: nothing private found in the publishable set")
    return 0


if __name__ == "__main__":
    sys.exit(main())
