"""Per-execution context handed to task handlers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.activity import emit
from app.db import session_scope
from app.orchestrator import queue
from app.orchestrator.errors import TaskCancelled

if TYPE_CHECKING:
    from app.llm.client import LLM


@dataclass
class TaskContext:
    task_id: int
    kind: str
    agent: str
    payload: dict[str, Any]
    attempt: int
    worker_id: str
    progress: dict[str, Any] = field(default_factory=dict)
    cost_usd: float = 0.0
    _llm: LLM | None = None

    # -- persistence --------------------------------------------------------------
    @contextmanager
    def session(self) -> Iterator[Session]:
        with session_scope() as s:
            yield s

    def checkpoint(self, **state: Any) -> None:
        """Persist resumable progress; a retried attempt receives it in ``ctx.progress``."""
        self.progress = {**self.progress, **state}
        queue.save_progress(self.task_id, self.progress)

    def check_cancelled(self) -> None:
        if queue.is_cancel_requested(self.task_id):
            raise TaskCancelled("cancelled by user")

    # -- observability ----------------------------------------------------------------
    def log(
        self,
        message: str,
        level: str = "info",
        *,
        entity_type: str | None = None,
        entity_id: int | None = None,
        **data: Any,
    ) -> None:
        emit(
            self.agent,
            message,
            level=level,
            task_id=self.task_id,
            entity_type=entity_type,
            entity_id=entity_id,
            data=data or None,
        )

    # -- composition ----------------------------------------------------------------------
    def enqueue(self, kind: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> int:
        return queue.enqueue(kind, payload, **kwargs)

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            from app.llm.client import LLM

            self._llm = LLM(agent=self.agent, task_id=self.task_id, on_cost=self._add_cost)
        return self._llm

    def _add_cost(self, usd: float) -> None:
        self.cost_usd += usd
