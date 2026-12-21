"""Exceptions that control task lifecycle in the worker."""

from __future__ import annotations

from datetime import datetime


class TaskError(Exception):
    """Base class. Unknown exceptions are treated as retryable."""


class PermanentError(TaskError):
    """Do not retry (bad input, missing configuration, policy violation)."""


class RetryableError(TaskError):
    """Retry with exponential backoff."""


class DeferTask(TaskError):
    """Re-queue for later WITHOUT consuming an attempt (budget exhausted, rate limited, quiet hours)."""

    def __init__(self, run_at: datetime, reason: str):
        super().__init__(reason)
        self.run_at = run_at
        self.reason = reason


class TaskCancelled(TaskError):
    pass
