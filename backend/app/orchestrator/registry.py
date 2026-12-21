"""Task handler registry.

Agents register handlers with the ``@task`` decorator::

    from app.orchestrator.registry import task
    from app.orchestrator.context import TaskContext

    @task("company.research", agent="company_intel", concurrency=2, timeout_s=900)
    def research_company(ctx: TaskContext, payload: dict) -> dict:
        ...
        return {"research_id": 12}

Handler contract
* Must be idempotent: a task can run more than once (at-least-once delivery).
* Raise ``PermanentError`` for non-retryable failures, ``DeferTask`` to postpone without consuming an
  attempt (budgets / rate limits). Any other exception is retried with backoff.
* Long loops should call ``ctx.check_cancelled()`` and may ``ctx.checkpoint(...)`` resumable state.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("atlas.registry")

Handler = Callable[..., dict[str, Any] | None]


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    agent: str
    handler: Handler
    concurrency: int
    timeout_s: int
    max_attempts: int
    priority: int
    description: str


TASKS: dict[str, TaskSpec] = {}


def task(
    kind: str,
    *,
    agent: str,
    concurrency: int = 2,
    timeout_s: int = 600,
    max_attempts: int = 3,
    priority: int = 0,
    description: str = "",
) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        if kind in TASKS and TASKS[kind].handler is not fn:
            log.warning("task kind %s re-registered by %s", kind, fn.__module__)
        TASKS[kind] = TaskSpec(
            kind=kind,
            agent=agent,
            handler=fn,
            concurrency=concurrency,
            timeout_s=timeout_s,
            max_attempts=max_attempts,
            priority=priority,
            description=description or (fn.__doc__ or "").strip().split("\n")[0],
        )
        return fn

    return decorator


# Modules that register task handlers. Missing/broken modules are logged, not fatal, so one
# faulty agent can't take the whole worker down.
HANDLER_MODULES = [
    "app.orchestrator.pipeline",
    "app.agents.discovery",
    "app.agents.qualification",
    "app.agents.matching",
    "app.agents.company_intel",
    "app.agents.recruiter_discovery",
    "app.agents.cv_optimizer",
    "app.agents.outreach",
    "app.agents.application",
    "app.agents.submission",
    "app.agents.outreach_send",
    "app.agents.followup",
    "app.agents.qa",
    "app.agents.strategy",
    "app.agents.profile",
    "app.notifications.delivery",
]

IMPORT_ERRORS: dict[str, str] = {}


def load_handlers() -> dict[str, TaskSpec]:
    for mod in HANDLER_MODULES:
        try:
            importlib.import_module(mod)
            IMPORT_ERRORS.pop(mod, None)
        except ModuleNotFoundError as exc:
            if exc.name == mod:
                IMPORT_ERRORS[mod] = "not implemented"
            else:
                IMPORT_ERRORS[mod] = repr(exc)
                log.exception("failed to import handler module %s", mod)
        except Exception as exc:  # pragma: no cover - surfaced in /api/system/status
            IMPORT_ERRORS[mod] = repr(exc)
            log.exception("failed to import handler module %s", mod)
    return TASKS
