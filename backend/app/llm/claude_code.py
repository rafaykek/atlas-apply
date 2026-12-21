"""Claude through the Claude Code CLI (``claude -p``), using the sign-in Claude Code already has on this machine.

Atlas Apply's only way to reach Claude (see ``PAID_API_ALLOWED`` in ``app.llm.client``). Before calls, Atlas Apply checks
``claude auth status`` and refuses to run unless Claude Code is signed in with a Claude subscription
(``authMethod: claude.ai``), so a Console or API-key sign-in can never bill real money. Each call runs ``claude``
in print mode, isolated from your own Claude Code setup and from this machine:

* ``--tools ""``: structured calls get no tools at all. Research gets only WebSearch and WebFetch, and
  WebFetch is denied for sites whose terms forbid automated access (``domain:x`` and ``domain:*.x``; a bare
  ``domain:x`` rule does not cover subdomains). Nothing can run commands, read or write files, or reach MCP
  servers (``--strict-mcp-config`` without a config).
* ``--restricted --safe-mode``: your settings, hooks, plugins, skills, CLAUDE.md files and memory are not
  loaded. ``--permission-prompts none`` denies anything that would need a prompt.
* ``--system-prompt-file`` replaces Claude Code's default system prompt with Atlas Apply's (security policy,
  candidate profile, agent instructions). The file is mode 600 and deleted after the call. The prompt goes in
  on stdin, so neither shows up in the process list.
* ``--no-session-persistence``: calls don't appear in your session history.
* Runs in an empty working directory under ``data/``, at most ``CLAUDE_CODE_CONCURRENCY`` at a time.

Usage counts against the Claude plan Claude Code is signed in with. The cost Claude Code reports for each call
(``total_cost_usd``, an API-price equivalent, not a charge) is recorded, so Atlas Apply's daily, monthly and
per-agent budgets limit how much of the plan Atlas Apply uses.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings

log = logging.getLogger("atlas.llm.claude_code")

# Where the native installer, Homebrew and npm put the CLI. launchd services get a minimal PATH, so look here too.
_CANDIDATES = ("~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude")

_AUTH_RE = re.compile(r"not logged in|please run /login|/login|invalid api key|authentication[_ ]error|"
                      r"oauth token (?:has )?(?:expired|revoked)|unauthori[sz]ed|credit balance", re.I)
_LIMIT_RE = re.compile(r"usage limit|limit reached|hit your (?:usage )?limit|out of (?:extra )?usage|"
                       r"(?:5|five)-hour limit|weekly limit|resets? (?:at )?\d", re.I)
_OVERLOAD_RE = re.compile(r"overloaded|rate[_ ]limit|529|503|temporarily unavailable", re.I)
_SOURCES_RE = re.compile(r"\n\s*SOURCES:\s*\n(?P<body>.*)\Z", re.S | re.I)
_URL_RE = re.compile(r"https?://[^\s)\]>\"'`]+")

SOURCES_INSTRUCTION = ("End your answer with a line containing only 'SOURCES:' followed by the URLs you actually "
                       "used, one per line.")

_semaphore: threading.BoundedSemaphore | None = None
_semaphore_lock = threading.Lock()

# Environment variables that would make Claude Code bill an API key or a cloud account instead of the
# subscription it is signed in with. Never passed to it.
PAID_BILLING_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
SUBSCRIPTION_AUTH = "claude.ai"
_SIGNIN_TTL = timedelta(minutes=10)
_signin_cache: dict[str, datetime] = {}  # CLI path -> when a subscription sign-in was last confirmed
_signin_lock = threading.Lock()


class ClaudeCodeError(Exception):
    """kind: "auth" | "paid" | "usage_limit" | "overloaded" | "timeout" | "refusal" | "budget" | "error".

    "paid": Claude Code is signed in some way that bills real money (Console account, API key, cloud
    provider), so Atlas Apply will not use it.
    """

    def __init__(self, kind: str, message: str, *, retry_at: datetime | None = None,
                 result: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_at = retry_at
        self.result = result or {}


@dataclass
class ClaudeCodeResult:
    text: str
    structured: Any
    model: str
    cost_usd: float
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0
    stop_reason: str | None = None
    session_id: str | None = None
    denied: list[str] = field(default_factory=list)


def find_cli() -> str | None:
    configured = get_settings().claude_code_path
    if configured:
        path = Path(configured).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    for candidate in _CANDIDATES:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def enabled() -> bool:
    """Claude Code may be used: the CLI exists (it is Atlas Apply's only backend; LLM_BACKEND doesn't change that)."""
    return find_cli() is not None


def version() -> str | None:
    cli = find_cli()
    if not cli:
        return None
    try:
        out = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=20, env=_env())
        return out.stdout.strip().split(" ")[0] or None
    except (OSError, subprocess.SubprocessError):
        return None


def _workdir() -> Path:
    path = get_settings().data_dir / "claude-code"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("HOME", str(Path.home()))
    # Nothing in Atlas Apply's environment may switch Claude Code from its subscription sign-in to paid billing.
    for name in PAID_BILLING_ENV:
        env.pop(name, None)
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), str(Path("~/.local/bin").expanduser()), "/opt/homebrew/bin",
                                   "/usr/local/bin", "/usr/bin", "/bin"])
    return env


def _slots() -> threading.BoundedSemaphore:
    global _semaphore
    with _semaphore_lock:
        if _semaphore is None:
            _semaphore = threading.BoundedSemaphore(max(1, get_settings().claude_code_concurrency))
        return _semaphore


def blocked_fetch_rules(domains: list[str] | None) -> list[str]:
    rules: list[str] = []
    for d in domains or []:
        d = d.strip().lower().lstrip(".").rstrip(".")
        if d:
            rules += [f"WebFetch(domain:{d})", f"WebFetch(domain:*.{d})"]
    return rules


def build_command(cli: str, *, system_file: str, model: str, effort: str, schema: dict[str, Any] | None,
                  web: bool, allow_search: bool, fetch_blocked_domains: list[str] | None,
                  max_budget_usd: float | None) -> list[str]:
    cmd = [cli, "-p", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
           "--disable-slash-commands", "--restricted", "--safe-mode", "--permission-prompts", "none",
           "--model", model, "--effort", effort, "--system-prompt-file", system_file]
    if web:
        tools = "WebSearch,WebFetch" if allow_search else "WebFetch"
        cmd += ["--tools", tools, "--allowedTools", tools]
        rules = blocked_fetch_rules(fetch_blocked_domains)
        if rules:
            cmd += ["--disallowedTools", ",".join(rules)]
    else:
        cmd += ["--tools", ""]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
    if max_budget_usd:
        cmd += ["--max-budget-usd", f"{max_budget_usd:.2f}"]
    return cmd


def _reset_time(message: str) -> datetime:
    """When a plan limit lifts, from Claude Code's message. Falls back to one hour from now."""
    now = datetime.now(UTC)
    epoch = re.search(r"\|(\d{10})\b", message)
    if epoch:
        return datetime.fromtimestamp(int(epoch.group(1)), UTC) + timedelta(minutes=1)
    m = re.search(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)", message, re.I)
    if m:
        hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        local_now = datetime.now().astimezone()
        target = local_now.replace(hour=hour, minute=int(m.group(2) or 0), second=0, microsecond=0)
        if target <= local_now:
            target += timedelta(days=1)
        return target.astimezone(UTC) + timedelta(minutes=1)
    return now + timedelta(hours=1)


def classify_failure(message: str, api_status: Any = None) -> tuple[str, datetime | None]:
    if _LIMIT_RE.search(message):
        return "usage_limit", _reset_time(message)
    if _AUTH_RE.search(message) or api_status in (401, 403):
        return "auth", None
    if _OVERLOAD_RE.search(message) or api_status in (429, 500, 502, 503, 529):
        return "overloaded", datetime.now(UTC) + timedelta(minutes=3)
    return "error", None


def split_sources(text: str) -> tuple[str, list[dict[str, str]]]:
    """Strip the trailing SOURCES block and collect every URL mentioned (sources first)."""
    sources: dict[str, dict[str, str]] = {}
    body = text
    m = _SOURCES_RE.search(text)
    if m:
        body = text[: m.start()].rstrip()
        for url in _URL_RE.findall(m.group("body")):
            sources.setdefault(url.rstrip(".,;"), {"url": url.rstrip(".,;"), "title": ""})
    for url in _URL_RE.findall(body):
        sources.setdefault(url.rstrip(".,;"), {"url": url.rstrip(".,;"), "title": ""})
    return body, list(sources.values())


def require_subscription(cli: str) -> None:
    """Raise unless Claude Code is signed in with a Claude subscription (never an API key or Console account).

    Checked with ``claude auth status``; a confirmed sign-in is trusted for ``_SIGNIN_TTL``. Fails closed: if the
    status can't be read, no call is made.
    """
    with _signin_lock:
        confirmed = _signin_cache.get(cli)
        if confirmed and datetime.now(UTC) - confirmed < _SIGNIN_TTL:
            return
    try:
        proc = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=30, env=_env())
        status = json.loads(proc.stdout or "{}")
    except subprocess.TimeoutExpired as exc:
        raise ClaudeCodeError("error", "could not check Claude Code's sign-in (timed out)") from exc
    except (OSError, ValueError) as exc:
        raise ClaudeCodeError("error", f"could not check Claude Code's sign-in: {exc}") from exc
    if not isinstance(status, dict) or not status.get("loggedIn"):
        raise ClaudeCodeError("auth", "Claude Code is not logged in")
    method, provider = status.get("authMethod"), status.get("apiProvider", "firstParty")
    if method != SUBSCRIPTION_AUTH or provider != "firstParty":
        raise ClaudeCodeError("paid", (
            f"Claude Code is signed in with {method or 'an unknown method'}"
            f"{'' if provider == 'firstParty' else f' via {provider}'}, which bills real money. Atlas Apply only uses "
            "a Claude subscription: run `claude auth login` and sign in with your Claude.ai account"))
    with _signin_lock:
        _signin_cache[cli] = datetime.now(UTC)


def run(*, system: str, prompt: str, model: str, effort: str, schema: dict[str, Any] | None = None,
        web: bool = False, allow_search: bool = True, fetch_blocked_domains: list[str] | None = None,
        max_budget_usd: float | None = None, timeout_s: int | None = None,
        before_start: Callable[[], None] | None = None) -> ClaudeCodeResult:
    """One ``claude -p`` call. ``before_start`` runs once a slot is free, right before Claude Code starts: a call
    can wait minutes for a slot, so a budget check made before queueing for it is out of date by then."""
    cli = find_cli()
    if cli is None:
        raise ClaudeCodeError("auth", "Claude Code (the `claude` command) was not found on this machine")
    require_subscription(cli)
    settings = get_settings()
    timeout = timeout_s or settings.claude_code_timeout_s
    workdir = _workdir()
    fd, system_file = tempfile.mkstemp(prefix="system-", suffix=".txt", dir=workdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(system)
        os.chmod(system_file, 0o600)
        cmd = build_command(cli, system_file=system_file, model=model, effort=effort, schema=schema, web=web,
                            allow_search=allow_search, fetch_blocked_domains=fetch_blocked_domains,
                            max_budget_usd=max_budget_usd)
        with _slots():
            if before_start is not None:
                before_start()
            try:
                proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                                      cwd=workdir, env=_env())
            except subprocess.TimeoutExpired as exc:
                raise ClaudeCodeError("timeout", f"Claude Code did not answer within {timeout}s") from exc
            except OSError as exc:
                raise ClaudeCodeError("error", f"could not start Claude Code: {exc}") from exc
    finally:
        try:
            os.unlink(system_file)
        except OSError:
            pass
    return parse_output(proc.stdout, proc.stderr, proc.returncode, model)


def parse_output(stdout: str, stderr: str, returncode: int, model: str) -> ClaudeCodeResult:
    data: dict[str, Any] | None = None
    raw = (stdout or "").strip()
    if raw:
        try:
            data = json.loads(raw.splitlines()[-1] if not raw.startswith("{") else raw)
        except json.JSONDecodeError:
            data = None
    if not isinstance(data, dict):
        message = (stderr or stdout or f"exit code {returncode}").strip()[:600]
        kind, retry_at = classify_failure(message)
        raise ClaudeCodeError(kind, f"Claude Code failed: {message}", retry_at=retry_at)

    result_text = str(data.get("result") or "")
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        subtype = str(data.get("subtype") or "")
        message = result_text or "; ".join(str(e) for e in data.get("errors") or []) or subtype or "unknown error"
        if subtype == "error_max_budget_usd":
            raise ClaudeCodeError("budget", "the call reached its spending limit", result=data)
        kind, retry_at = classify_failure(message, data.get("api_error_status"))
        raise ClaudeCodeError(kind, f"Claude Code: {message[:600]}", retry_at=retry_at, result=data)
    if data.get("stop_reason") == "refusal":
        raise ClaudeCodeError("refusal", "Claude declined the request", result=data)

    usage = data.get("usage") or {}
    model_usage = data.get("modelUsage") or {}
    searches = sum(int(v.get("webSearchRequests") or 0) for v in model_usage.values() if isinstance(v, dict))
    main_model = model if model in model_usage else next(iter(model_usage), model)
    return ClaudeCodeResult(
        text=result_text,
        structured=data.get("structured_output"),
        model=main_model,
        cost_usd=float(data.get("total_cost_usd") or 0.0),
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
        cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
        web_searches=searches,
        stop_reason=data.get("stop_reason"),
        session_id=data.get("session_id"),
        denied=[str((d.get("tool_input") or {}).get("url") or d.get("tool_name"))
                for d in data.get("permission_denials") or [] if isinstance(d, dict)],
    )
