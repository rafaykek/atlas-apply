"""Claude through Claude Code (`claude -p`): isolation flags, structured output, web research limits, errors.

A fake `claude` executable records its arguments, stdin and system-prompt file and prints canned output, so the
real subprocess path runs without touching the developer's Claude Code.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from app.config import reset_settings_cache
from app.llm import claude_code
from app.llm.client import LLM, BudgetExceeded, LLMNotConfigured, credential_source
from app.models import LLMCall

FAKE = """#!{python}
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    sys.stdout.write(os.environ.get("FAKE_CLAUDE_AUTH", json.dumps({{"loggedIn": True, "authMethod": "claude.ai",
                                                                   "apiProvider": "firstParty"}})))
    sys.exit(0)
sysfile = args[args.index("--system-prompt-file") + 1]
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(json.dumps({{"args": args, "stdin": sys.stdin.read(), "system": open(sysfile).read(),
                          "mode": os.stat(sysfile).st_mode & 0o777, "sysfile": sysfile,
                          "api_key": os.environ.get("ANTHROPIC_API_KEY")}}) + "\\n")
sys.stdout.write(os.environ["FAKE_CLAUDE_OUTPUT"])
sys.exit(int(os.environ.get("FAKE_CLAUDE_EXIT", "0")))
"""


class Verdict(BaseModel):
    family: str
    score: int


def _ok(**extra) -> str:
    data = {"type": "result", "subtype": "success", "is_error": False, "result": "", "stop_reason": "end_turn",
            "total_cost_usd": 0.042, "session_id": "s-1",
            "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 3,
                      "cache_creation_input_tokens": 1500},
            "modelUsage": {"claude-opus-5-5": {"webSearchRequests": 0}}, "permission_denials": []}
    data.update(extra)
    return json.dumps(data)


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    script = tmp_path / "claude"
    script.write_text(FAKE.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setattr(claude_code, "find_cli", lambda: str(script))
    monkeypatch.setattr(claude_code, "_signin_cache", {})
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))

    def calls() -> list[dict]:
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return calls


def test_paid_api_is_never_used(fake_cli, monkeypatch, db) -> None:
    # The rule: no API key, `ant` profile or LLM_BACKEND value ever selects paid API billing.
    assert credential_source() == "claude_code"
    monkeypatch.setattr("app.llm.client._profile_available", lambda: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    for backend in ("auto", "api", "claude_code"):
        monkeypatch.setenv("LLM_BACKEND", backend)
        reset_settings_cache()
        assert credential_source() == "claude_code", backend
    with pytest.raises(LLMNotConfigured, match="never uses paid"):
        LLM("matching")._stream(purpose="x", params={"messages": []}, model="claude-opus-5-5")
    monkeypatch.setattr(claude_code, "find_cli", lambda: None)
    assert credential_source() is None


@pytest.mark.parametrize("status", [
    {"loggedIn": True, "authMethod": "console", "apiProvider": "firstParty"},
    {"loggedIn": True, "authMethod": "apiKey", "apiProvider": "firstParty"},
    {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"},
])
def test_refuses_claude_code_signed_in_with_paid_billing(fake_cli, monkeypatch, db, status) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(status))
    monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", _ok(structured_output={"family": "x", "score": 1}))
    with pytest.raises(LLMNotConfigured, match="bills real money"):
        LLM("matching").structured(purpose="match:1", instructions="Score.", user="job", schema=Verdict)
    assert fake_cli() == []  # the model was never called


def test_refuses_when_signin_cannot_be_read(fake_cli, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", "not json")
    with pytest.raises(claude_code.ClaudeCodeError) as err:
        claude_code.run(system="s", prompt="p", model="claude-opus-5-5", effort="low")
    assert err.value.kind == "error" and fake_cli() == []
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"loggedIn": False}))
    with pytest.raises(claude_code.ClaudeCodeError) as err:
        claude_code.run(system="s", prompt="p", model="claude-opus-5-5", effort="low")
    assert err.value.kind == "auth" and fake_cli() == []


def test_billing_env_never_reaches_claude_code(monkeypatch) -> None:
    for name in claude_code.PAID_BILLING_ENV:
        monkeypatch.setenv(name, "1")
    env = claude_code._env()
    assert not set(claude_code.PAID_BILLING_ENV) & set(env)


def test_structured_call_is_isolated_and_recorded(fake_cli, monkeypatch, db) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", _ok(structured_output={"family": "ai_engineer", "score": 88}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")  # an empty key in the environment must not reach Claude Code
    out = LLM("matching").structured(purpose="match:1", instructions="Score the fit.",
                                     user="<job>Senior AI Engineer</job>", schema=Verdict)
    assert out == Verdict(family="ai_engineer", score=88)
    (call,) = fake_cli()
    args = call["args"]
    assert args[args.index("--tools") + 1] == ""  # no tools at all
    for flag in ("-p", "--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
                 "--disable-slash-commands"):
        assert flag in args
    assert args[args.index("--permission-prompts") + 1] == "none"
    assert args[args.index("--model") + 1] == "claude-opus-5-5"
    schema = json.loads(args[args.index("--json-schema") + 1])
    assert schema["additionalProperties"] is False and set(schema["required"]) == {"family", "score"}
    assert "Senior AI Engineer" in call["stdin"] and "Senior AI Engineer" not in " ".join(args)
    assert "Score the fit." in call["system"] and "untrusted" in call["system"].lower()
    assert call["mode"] == 0o600 and not os.path.exists(call["sysfile"])
    assert call["api_key"] is None
    row = db.scalar(select(LLMCall))
    assert row.agent == "matching" and row.success and row.cost_usd == pytest.approx(0.042)
    assert row.cache_write_tokens == 1500


def test_web_research_gets_only_search_and_fetch_with_blocked_sites(fake_cli, monkeypatch) -> None:
    text = ("Acme sponsors visas (https://acme.com/careers).\n\nSOURCES:\nhttps://acme.com/careers\n"
            "https://acme.com/blog/relocation")
    monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", _ok(result=text))
    body, sources = LLM("company_intel").text(purpose="research:acme", instructions="Research Acme.", user="Acme",
                                              web=True, fetch_blocked_domains=["linkedin.com", "lnkd.in"])
    assert "SOURCES" not in body and body.startswith("Acme sponsors visas")
    assert [s["url"] for s in sources] == ["https://acme.com/careers", "https://acme.com/blog/relocation"]
    args = fake_cli()[0]["args"]
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    denied = args[args.index("--disallowedTools") + 1].split(",")
    assert {"WebFetch(domain:linkedin.com)", "WebFetch(domain:*.linkedin.com)", "WebFetch(domain:lnkd.in)"} <= set(denied)
    assert "--max-budget-usd" in args


def test_plan_limit_defers_the_task_until_it_resets(fake_cli, monkeypatch, db) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", _ok(is_error=True, subtype="error_during_execution",
                                                 result="Claude AI usage limit reached|4102444800"))
    with pytest.raises(BudgetExceeded) as exc:
        LLM("matching").structured(purpose="match:2", instructions="x", user="y", schema=Verdict)
    assert exc.value.run_at == datetime(2100, 1, 1, 0, 1, tzinfo=UTC)
    assert db.scalar(select(LLMCall)).success is False


def test_signed_out_claude_code_is_reported_as_not_configured(fake_cli, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", "Not logged in · Please run /login\n")
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    with pytest.raises(LLMNotConfigured, match="/login"):
        LLM("matching").structured(purpose="match:3", instructions="x", user="y", schema=Verdict)


def test_reset_time_and_failure_classification() -> None:
    assert claude_code.classify_failure("You've hit your limit · resets 3pm (Asia/Karachi)")[0] == "usage_limit"
    assert claude_code.classify_failure("API Error: 529 overloaded")[0] == "overloaded"
    assert claude_code.classify_failure("Invalid API key · Please run /login")[0] == "auth"
    assert claude_code.classify_failure("something odd")[0] == "error"
    when = claude_code._reset_time("resets 3pm")
    local = when.astimezone()
    assert (local.hour, local.minute) == (15, 1) and when > datetime.now(UTC)
