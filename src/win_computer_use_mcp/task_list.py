"""Pure task checklist data model and normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

TaskStatus = Literal["pending", "in_progress", "done", "skipped", "failed"]

VALID_TASK_STATUSES: frozenset[str] = frozenset(
    {"pending", "in_progress", "done", "skipped", "failed"}
)
MAX_TASK_STEPS = 12


@dataclass(frozen=True)
class TaskItem:
    """Immutable single checklist item for the overlay task card."""

    title: str
    status: TaskStatus = "pending"

    def to_dict(self) -> dict[str, str]:
        return {"title": self.title, "status": self.status}


def normalize_task_items(
    steps: Sequence[TaskItem | dict[str, Any] | Any] | None,
    max_items: int = MAX_TASK_STEPS,
) -> tuple[TaskItem, ...]:
    """Normalize checklist steps into a bounded tuple of immutable TaskItem objects."""
    if not steps or max_items <= 0:
        return ()
    out: list[TaskItem] = []
    for raw in steps:
        if len(out) >= max_items:
            break
        if isinstance(raw, TaskItem):
            raw_title = raw.title
            raw_status = raw.status
        elif isinstance(raw, dict):
            raw_title = raw.get("title", "")
            raw_status = raw.get("status", "pending")
        else:
            raw_title = getattr(raw, "title", "")
            raw_status = getattr(raw, "status", "pending")
        title = " ".join(str(raw_title or "").split())
        if not title:
            continue
        status_str = str(raw_status or "pending").strip().lower()
        status: TaskStatus = (
            status_str if status_str in VALID_TASK_STATUSES else "pending"  # type: ignore[assignment]
        )
        out.append(TaskItem(title=title, status=status))
    return tuple(out)


def active_task_summary(tasks: Sequence[TaskItem]) -> str:
    """Return a concise 'i/n Title' string for the first in-progress task, or ''."""
    total = len(tasks)
    for idx, item in enumerate(tasks):
        if item.status == "in_progress":
            return f"{idx + 1}/{total} {item.title}"
    return ""


def all_tasks_finished(tasks: Sequence[TaskItem]) -> bool:
    """Return True when tasks is non-empty and every item is done or skipped."""
    return bool(tasks) and all(item.status in ("done", "skipped") for item in tasks)


def count_finished_tasks(tasks: Sequence[TaskItem]) -> int:
    """Count tasks marked done or skipped."""
    return sum(1 for item in tasks if item.status in ("done", "skipped"))
