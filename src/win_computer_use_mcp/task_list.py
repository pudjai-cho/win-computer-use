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
MAX_SUBTASK_STEPS = 10


def _normalize_status(raw_status: Any) -> TaskStatus:
    status_str = str(raw_status or "pending").strip().lower()
    return status_str if status_str in VALID_TASK_STATUSES else "pending"  # type: ignore[return-value]


@dataclass(frozen=True)
class SubtaskItem:
    """Immutable nested subtask item for the overlay task card."""

    title: str
    status: TaskStatus = "pending"

    def to_dict(self) -> dict[str, str]:
        return {"title": self.title, "status": self.status}


@dataclass(frozen=True)
class TaskItem:
    """Immutable single checklist item for the overlay task card."""

    title: str
    status: TaskStatus = "pending"
    subtasks: tuple[SubtaskItem, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": self.title, "status": self.status}
        if self.subtasks:
            payload["subtasks"] = [sub.to_dict() for sub in self.subtasks]
        return payload


def normalize_subtask_items(
    subtasks: Sequence[SubtaskItem | dict[str, Any] | Any] | None,
    max_items: int = MAX_SUBTASK_STEPS,
) -> tuple[SubtaskItem, ...]:
    """Normalize subtask steps into a bounded tuple of immutable SubtaskItem objects."""
    if not subtasks or max_items <= 0:
        return ()
    out: list[SubtaskItem] = []
    for raw in subtasks:
        if len(out) >= max_items:
            break
        if isinstance(raw, SubtaskItem):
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
        out.append(SubtaskItem(title=title, status=_normalize_status(raw_status)))
    return tuple(out)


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
            raw_subtasks: Any = raw.subtasks
        elif isinstance(raw, dict):
            raw_title = raw.get("title", "")
            raw_status = raw.get("status", "pending")
            raw_subtasks = raw.get("subtasks")
        else:
            raw_title = getattr(raw, "title", "")
            raw_status = getattr(raw, "status", "pending")
            raw_subtasks = getattr(raw, "subtasks", None)
        title = " ".join(str(raw_title or "").split())
        if not title:
            continue
        out.append(
            TaskItem(
                title=title,
                status=_normalize_status(raw_status),
                subtasks=normalize_subtask_items(raw_subtasks),
            )
        )
    return tuple(out)


def active_task_summary(tasks: Sequence[TaskItem]) -> str:
    """Return a concise 'i/n Title' (or 'i/n Title › Subtask') for the first in-progress task."""
    total = len(tasks)
    for idx, item in enumerate(tasks):
        if item.status == "in_progress":
            for sub in item.subtasks:
                if sub.status == "in_progress":
                    return f"{idx + 1}/{total} {item.title} › {sub.title}"
            return f"{idx + 1}/{total} {item.title}"
    return ""


def all_tasks_finished(tasks: Sequence[TaskItem]) -> bool:
    """Return True when tasks is non-empty and every item is done or skipped."""
    return bool(tasks) and all(item.status in ("done", "skipped") for item in tasks)


def has_unfinished_tasks(tasks: Sequence[TaskItem]) -> bool:
    """Return True when any task or subtask is still pending or in progress."""
    for item in tasks:
        if item.status in ("pending", "in_progress"):
            return True
        if any(sub.status in ("pending", "in_progress") for sub in item.subtasks):
            return True
    return False


def count_finished_tasks(tasks: Sequence[TaskItem]) -> int:
    """Count tasks marked done or skipped."""
    return sum(1 for item in tasks if item.status in ("done", "skipped"))


def count_finished_subtasks(subtasks: Sequence[SubtaskItem]) -> int:
    """Count subtasks marked done or skipped."""
    return sum(1 for item in subtasks if item.status in ("done", "skipped"))
