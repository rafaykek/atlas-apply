"""Building blocks for REST response models (the contract is ``docs/API.md``).

Most entity fields map 1:1 to ORM columns; JSON columns written by agents are parsed *leniently*
(unknown keys dropped, malformed list items skipped, numbers coerced to strings) so one odd row can
never turn a list endpoint into a 500. Structures whose members are optional in the contract
(``key?: T``) derive from :class:`Sparse` and omit unset members from the JSON.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError, model_serializer


class APIModel(BaseModel):
    """Response model whose members are always present (``T | null`` members serialise as null)."""

    model_config = ConfigDict(from_attributes=True, coerce_numbers_to_str=True)


class Sparse(BaseModel):
    """Structure with optional (``key?``) members: ``None`` members are omitted from the JSON."""

    model_config = ConfigDict(from_attributes=True, coerce_numbers_to_str=True)
    keep_none: ClassVar[frozenset[str]] = frozenset()

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: Callable[[Any], Any]) -> Any:
        data = handler(self)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None or k in self.keep_none}
        return data


# --- lenient coercion -------------------------------------------------------------------------------


def coerce[M: BaseModel](model: type[M], value: Any) -> M | None:
    """Validate ``value`` into ``model``; drop offending top-level keys instead of failing."""
    if isinstance(value, model):
        return value
    if not isinstance(value, dict):
        return None
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        bad = {err["loc"][0] for err in exc.errors() if err.get("loc")}
        try:
            return model.model_validate({k: v for k, v in value.items() if k not in bad})
        except ValidationError:
            return None


def scalar_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return None


def str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str | int | float):
        value = [value]
    if not isinstance(value, list | tuple | set):
        return []
    return [s for item in value if (s := scalar_str(item))]


def int_list(value: Any) -> list[int]:
    out: list[int] = []
    for item in value if isinstance(value, list | tuple | set) else []:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def _dict_or_empty(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list_or_empty(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def lenient_items[M: BaseModel](model: type[M], *, from_str: str | None = None) -> BeforeValidator:
    """List validator that keeps the items that validate (strings become ``{from_str: s}``)."""

    def _validate(value: Any) -> list[M] | None:
        if value is None:
            return None
        out: list[M] = []
        for item in value if isinstance(value, list | tuple) else []:
            if from_str and isinstance(item, str):
                item = {from_str: item}
            parsed = coerce(model, item)
            if parsed is not None:
                out.append(parsed)
        return out

    return BeforeValidator(_validate)


def lenient_model[M: BaseModel](model: type[M]) -> BeforeValidator:
    """Nested-object validator: whatever is stored, the field validates (unparseable → empty model)."""

    def _validate(value: Any) -> M:
        return coerce(model, value) or model()

    return BeforeValidator(_validate)


StrList = Annotated[list[str], BeforeValidator(str_list)]
OptStrList = Annotated[list[str] | None, BeforeValidator(lambda v: None if v is None else str_list(v))]
IntList = Annotated[list[int], BeforeValidator(int_list)]
JsonDict = Annotated[dict[str, Any], BeforeValidator(_dict_or_empty)]
JsonList = Annotated[list[Any], BeforeValidator(_list_or_empty)]


# --- shared shapes ---------------------------------------------------------------------------------------


class Paged[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class TaskRef(Sparse):
    """The task a request queued. Where the endpoint knows more (work the user asked for), also its status, when it
    will run, and why it waits when it does (``waiting_reason``: budget used up, plan usage limit, Claude busy…)."""

    task_id: int
    status: str | None = None
    run_at: datetime | None = None
    waiting_reason: str | None = None


class Ok(BaseModel):
    ok: bool = True


class Evidence(Sparse):
    quote: str = ""
    source: str = ""
    url: str | None = None


EvidenceList = Annotated[list[Evidence], lenient_items(Evidence, from_str="quote")]

_SEVERITY = {
    "error": "error", "critical": "error", "high": "error", "blocker": "error", "fail": "error", "failed": "error",
    "warning": "warning", "warn": "warning", "medium": "warning",
    "info": "info", "low": "info", "note": "info", "suggestion": "info",
}


def _severity(value: Any) -> str:
    return _SEVERITY.get(str(value or "").strip().lower(), "warning")


class QAIssue(Sparse):
    severity: Annotated[Literal["error", "warning", "info"], BeforeValidator(_severity)] = "warning"
    message: str = ""
    location: str | None = None


class QAReport(Sparse):
    status: str | None = None
    issues: Annotated[list[QAIssue] | None, lenient_items(QAIssue, from_str="message")] = None
    checked_at: str | None = None


class ReadinessItem(Sparse):
    key: str = ""
    label: str = ""
    ok: bool = False
    detail: str | None = None


class Readiness(Sparse):
    items: Annotated[list[ReadinessItem] | None, lenient_items(ReadinessItem, from_str="label")] = None
    ready: bool | None = None


def _readiness(value: Any) -> Readiness:
    """Accepts the contract shape or a flat ``{"cv": true, "cover_letter": false}`` checklist."""
    if isinstance(value, Readiness):
        return value
    if not isinstance(value, dict):
        return Readiness()
    if "items" in value or "ready" in value:
        return coerce(Readiness, value) or Readiness()
    items = [ReadinessItem(key=k, label=humanize(k), ok=v) for k, v in value.items() if isinstance(v, bool)]
    return Readiness(items=items, ready=all(i.ok for i in items)) if items else Readiness()


LenientQAReport = Annotated[QAReport, lenient_model(QAReport)]
LenientReadiness = Annotated[Readiness, BeforeValidator(_readiness)]


# --- helpers -------------------------------------------------------------------------------------------------

_LABELS = {
    "cv": "CV",
    "needs_review": "Needs review",
    "needs_human": "Needs you",
    "follow_up_due": "Follow-up due",
    "do_not_contact": "Do not contact",
    "high_priority": "High priority",
    "filtered_out": "Filtered out",
}


def humanize(value: str) -> str:
    if value in _LABELS:
        return _LABELS[value]
    text = value.replace("_", " ").strip().replace("follow up", "follow-up")
    return text[:1].upper() + text[1:]


def split_csv(value: str | None) -> list[str]:
    """Comma-separated multi-value query parameter → list (blank entries dropped)."""
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def like_pattern(q: str) -> str:
    escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
