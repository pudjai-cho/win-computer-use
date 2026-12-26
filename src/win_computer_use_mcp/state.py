"""Thread-safe shared state for recording, pause, guide-only mode, visual activity, and guidance queues."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
import threading
import time
from typing import Any, Literal

from .guidance_queue import GuidanceClip, GuidanceQueue
from .task_list import TaskItem, all_tasks_finished, normalize_task_items

__all__ = ["GuidanceClip", "SessionState", "TaskItem", "utc_now_iso"]

_CANCELLED_TASK_MSG = (
    "User pressed the Stop hotkey (Shift+F10) to cancel all current tasks. "
    "Abandon the previous task immediately and call wait_for_guidance() to "
    "wait for a new F8/F9 recording (or start_session() only if the user "
    "gives a new task in chat)."
)
_CANCELLED_WAIT_MSG = (
    "User pressed the Stop hotkey to cancel all current tasks. "
    "Abandon the current task immediately and call "
    "wait_for_guidance() to wait for a new F8/F9 recording."
)
_ENDED_SESSION_MSG = (
    "User pressed the Exit hotkey (Ctrl+Shift+F10) to end the session completely "
    "(border hidden and hotkeys released). Stop completely and do NOT call "
    "wait_for_guidance() or any desktop tool again until the user asks to start "
    "a new session in chat."
)
_ENDED_WAIT_MSG = (
    "User pressed the Exit hotkey (Ctrl+Shift+F10) to end the session completely. "
    "Stop completely and do NOT call wait_for_guidance() or any desktop tool again "
    "until the user asks to start a new session in chat."
)
_READ_GUIDANCE_MSG = "Call read_file on each path in pending_guidance before acting."


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionState:
    """Coordinates recording state, F10 pause, guide-only mode, live activity, and MCP guards."""

    def __init__(self, max_recent: int = 20) -> None:
        self._cond = threading.Condition()
        self.paused: bool = False
        self.guide_only: bool = False
        self.cancelled_by_user: bool = False
        self.ended_by_user: bool = False
        self.recording_mode: Literal["audio", "video"] | None = None
        self.encoding_in_progress: bool = False
        self.last_error: str | None = None
        self._recording_started_at: float = 0.0
        self._recording_audio_level: float = 0.0
        self._recording_audio_peak: float = 0.0
        self._recording_had_signal: bool = False
        self._clips = GuidanceQueue(max_recent=max_recent)
        self._working_depth: int = 0
        self._working_until: float = 0.0
        self._working_detail: str = ""
        self._task_label: str = ""
        self._tasks: tuple[TaskItem, ...] = ()
        self._listening: bool = False
        self._explicit_ready: bool = False
        self._listen_epoch: int = 0
        self.session_active: bool = False
        self.last_activity_at: float = 0.0
        self._listeners: list[Callable[[], None]] = []

    def _reset_recording_metrics_locked(self) -> None:
        self._recording_started_at = 0.0
        self._recording_audio_level = 0.0
        self._recording_audio_peak = 0.0
        self._recording_had_signal = False

    def _reset_working_locked(self) -> None:
        self._working_depth = 0
        self._working_until = 0.0
        self._working_detail = ""
        self._task_label = ""
        self._tasks = ()

    def _snapshot_listeners_locked(self) -> list[Callable[[], None]]:
        return list(self._listeners)

    def _notify_listeners(self, callbacks: list[Callable[[], None]]) -> None:
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def _wait_recording_idle_locked(self, timeout_sec: float = 60.0) -> None:
        deadline = time.monotonic() + max(0.1, timeout_sec)
        while self.recording_mode is not None or self.encoding_in_progress:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._cond.wait(timeout=remaining)

    def _enter_listening_locked(self) -> tuple[int, list[Callable[[], None]]]:
        self._listen_epoch += 1
        self._listening = True
        self._explicit_ready = False
        self._working_until = 0.0
        self._working_detail = ""
        self._task_label = ""
        self.last_activity_at = time.monotonic()
        self._cond.notify_all()
        return self._listen_epoch, self._snapshot_listeners_locked()

    def _exit_listening_locked(
        self, my_epoch: int, received: bool
    ) -> list[Callable[[], None]]:
        updated = False
        if self._listen_epoch == my_epoch:
            self._listening = False
            updated = True
        now = time.monotonic()
        self.last_activity_at = now
        if received:
            self._explicit_ready = False
            self._working_until = now + 4.0
            self._working_detail = "Reading guidance"
            updated = True
        return self._snapshot_listeners_locked() if updated else []

    def activate_session(
        self,
        guide_only: bool | None = None,
        task: str | None = None,
    ) -> bool:
        """Mark session active (border visible + hotkeys active)."""
        with self._cond:
            changed = not self.session_active
            was_cancelled = self.cancelled_by_user
            was_ended = self.ended_by_user
            was_ready = self._explicit_ready
            guide_changed = guide_only is not None and self.guide_only != bool(guide_only)
            task_changed = False
            self.session_active = True
            self.cancelled_by_user = False
            self.ended_by_user = False
            self._explicit_ready = False
            if guide_only is not None:
                self.guide_only = bool(guide_only)
            if task is not None:
                cleaned_task = task.strip()
                if cleaned_task and cleaned_task != self._task_label:
                    self._task_label = cleaned_task
                    task_changed = True
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        if changed or was_cancelled or was_ended or guide_changed or was_ready or task_changed:
            self._notify_listeners(listeners)
        return changed

    def set_guide_only(self, enabled: bool) -> bool:
        """Enable or disable guide-only mode (blocks mutating mouse/keyboard/clipboard/launch)."""
        with self._cond:
            new_val = bool(enabled)
            changed = self.guide_only != new_val
            self.guide_only = new_val
            self.last_activity_at = time.monotonic()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        if changed:
            self._notify_listeners(listeners)
        return new_val

    def clear_cancel(self) -> bool:
        """Clear the user-cancelled latch without stopping or restarting the session."""
        with self._cond:
            changed = self.cancelled_by_user
            self.cancelled_by_user = False
            if changed:
                self.last_activity_at = time.monotonic()
                self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        if changed:
            self._notify_listeners(listeners)
        return changed

    def deactivate_session(self, *, ended_by_user: bool = False) -> bool:
        """Mark session inactive (dormant: border hidden + hotkeys released)."""
        with self._cond:
            changed = self.session_active
            was_listening = self._listening
            self.session_active = False
            self.paused = False
            self.guide_only = False
            self.cancelled_by_user = False
            self.ended_by_user = bool(ended_by_user)
            self._listening = False
            self._explicit_ready = False
            self._listen_epoch += 1
            self._reset_recording_metrics_locked()
            self._reset_working_locked()
            if ended_by_user:
                self._clips.drop_pending()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        if changed or was_listening or ended_by_user:
            self._notify_listeners(listeners)
        return changed

    def cancel_current_task(self) -> list[GuidanceClip]:
        """Cancel all active work, clear pause/pending clips, and stay ready for a new recording."""
        with self._cond:
            self.cancelled_by_user = True
            self.paused = False
            self._explicit_ready = False
            self._reset_recording_metrics_locked()
            self._reset_working_locked()
            self.last_activity_at = time.monotonic()
            dropped = self._clips.drop_pending()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return dropped

    def should_stop_input(self) -> bool:
        """Return True when ongoing multi-step input (e.g. key repeat) must halt immediately."""
        return (
            self.paused
            or self.cancelled_by_user
            or self.ended_by_user
            or self.recording_mode is not None
            or self.encoding_in_progress
        )

    def touch_activity(self) -> None:
        with self._cond:
            self.last_activity_at = time.monotonic()

    def is_idle_expired(self, idle_timeout_sec: float) -> bool:
        if idle_timeout_sec <= 0:
            return False
        with self._cond:
            if not self.session_active:
                return False
            if (
                self._listening
                or self.recording_mode is not None
                or self.encoding_in_progress
                or self._working_depth > 0
            ):
                return False
            return (time.monotonic() - self.last_activity_at) >= idle_timeout_sec

    def add_listener(self, callback: Callable[[], None]) -> None:
        with self._cond:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[], None]) -> None:
        with self._cond:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

    def can_record_guidance(self) -> bool:
        """Return True when F8/F9 recording hotkeys should be intercepted."""
        with self._cond:
            if not self.session_active:
                return False
            if self.recording_mode is not None:
                return True
            return not self.encoding_in_progress

    def begin_recording(self, mode: Literal["audio", "video"]) -> bool:
        with self._cond:
            if self.recording_mode is not None:
                return False
            now = time.monotonic()
            self.recording_mode = mode
            self._reset_recording_metrics_locked()
            self._recording_started_at = now
            self.last_activity_at = now
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return True

    def update_recording_metrics(
        self,
        level: float,
        had_signal: bool,
        peak: float | None = None,
    ) -> None:
        """Update live recording mic level/peak (0..1) and signal flag without firing listeners."""
        with self._cond:
            if self.recording_mode is None:
                return
            clamped_level = max(0.0, min(1.0, float(level)))
            clamped_peak = (
                clamped_level
                if peak is None
                else max(clamped_level, min(1.0, float(peak)))
            )
            self._recording_audio_level = clamped_level
            self._recording_audio_peak = clamped_peak
            if had_signal:
                self._recording_had_signal = True

    def begin_encoding(self) -> None:
        with self._cond:
            self.recording_mode = None
            self.encoding_in_progress = True
            self._recording_started_at = 0.0
            self._recording_audio_level = 0.0
            self._recording_audio_peak = 0.0
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

    def finish_recording(
        self,
        clip: GuidanceClip | None,
        error: str | None = None,
    ) -> None:
        with self._cond:
            self.recording_mode = None
            self.encoding_in_progress = False
            self._reset_recording_metrics_locked()
            self.last_error = error
            self.last_activity_at = time.monotonic()
            if clip is not None:
                self.cancelled_by_user = False
                self._task_label = ""
                if all_tasks_finished(self._tasks):
                    self._tasks = ()
                self._clips.add(clip)
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

    def toggle_pause(self) -> bool:
        with self._cond:
            self.paused = not self.paused
            paused = self.paused
            self.last_activity_at = time.monotonic()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return paused

    def set_paused(self, paused: bool) -> bool:
        with self._cond:
            self.paused = bool(paused)
            res = self.paused
            self.last_activity_at = time.monotonic()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return res

    @contextmanager
    def track_working(self, detail: str = "", hold_sec: float = 8.0) -> Iterator[None]:
        """Mark the agent as actively working (Orange border) during a tool call and briefly after."""
        with self._cond:
            self._working_depth += 1
            self._listening = False
            self._explicit_ready = False
            self._listen_epoch += 1
            self.last_activity_at = time.monotonic()
            if detail:
                self._working_detail = detail
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        try:
            yield
        finally:
            with self._cond:
                self._working_depth = max(0, self._working_depth - 1)
                now = time.monotonic()
                self.last_activity_at = now
                self._working_until = now + max(0.0, float(hold_sec))
                if detail:
                    self._working_detail = detail
                listeners = self._snapshot_listeners_locked()
            self._notify_listeners(listeners)

    def set_task_label(self, task: str) -> str:
        """Set or clear the persistent high-level task label displayed while working."""
        cleaned = (task or "").strip()
        with self._cond:
            changed = self._task_label != cleaned
            self._task_label = cleaned
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        if changed:
            self._notify_listeners(listeners)
        return cleaned

    def set_tasks(
        self,
        steps: Sequence[TaskItem | dict[str, Any]] | None,
    ) -> list[dict[str, str]]:
        """Replace or clear the structured task checklist displayed on the top-right card."""
        new_tasks = normalize_task_items(steps)
        with self._cond:
            changed = self._tasks != new_tasks
            self._tasks = new_tasks
            if new_tasks and self._task_label:
                self._task_label = ""
                changed = True
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
            out = [t.to_dict() for t in self._tasks]
        if changed:
            self._notify_listeners(listeners)
        return out

    def tasks(self) -> list[dict[str, str]]:
        """Return the current task checklist as a list of serializable dicts."""
        with self._cond:
            return [t.to_dict() for t in self._tasks]

    def set_visual_activity(
        self,
        status: Literal["ready", "working"],
        detail: str = "",
        hold_sec: float = 1.5,
    ) -> dict[str, Any]:
        """Explicitly set border visual activity back to ready or pin a working task label."""
        del hold_sec
        cleaned = (detail or "").strip()
        with self._cond:
            self.last_activity_at = time.monotonic()
            if status == "ready":
                self._explicit_ready = True
                self._task_label = ""
                self._working_until = 0.0
                self._working_detail = ""
            else:
                self._listening = False
                self._explicit_ready = False
                self._listen_epoch += 1
                self._task_label = cleaned
                self._working_until = 0.0
                self._working_detail = ""
                self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
            vs = self._visual_status_locked()
        self._notify_listeners(listeners)
        return vs

    def _visual_status_locked(self) -> dict[str, Any]:
        if not self.session_active:
            return {
                "mode": "inactive",
                "detail": "",
                "task": "",
                "tasks": [],
                "thinking": False,
                "working_expires_in_sec": None,
                "guide_only": False,
                "pending_count": 0,
                "paused": False,
            }
        now = time.monotonic()
        rem = max(0.0, self._working_until - now)
        pending_count = self._clips.pending_count
        if self.recording_mode == "audio":
            mode = "recording_audio"
        elif self.recording_mode == "video":
            mode = "recording_video"
        elif self.encoding_in_progress:
            mode = "encoding"
        elif self.paused:
            mode = "paused"
        elif pending_count > 0:
            mode = "steering_queued"
        elif self._working_depth > 0:
            mode = "working"
        elif self._listening:
            mode = "listening"
        elif self.cancelled_by_user:
            mode = "stopped"
        elif self._explicit_ready:
            mode = "ready"
        else:
            mode = "working"
        action_active = self._working_depth > 0 or rem > 0.0
        has_detail = mode == "working" and action_active
        info: dict[str, Any] = {
            "mode": mode,
            "detail": self._working_detail if has_detail else "",
            "task": self._task_label,
            "tasks": [t.to_dict() for t in self._tasks],
            "thinking": bool(mode == "working" and not action_active),
            "working_expires_in_sec": (
                round(rem, 2)
                if (mode == "working" and self._working_depth == 0 and rem > 0.0)
                else None
            ),
            "guide_only": self.guide_only,
            "pending_count": pending_count,
            "paused": self.paused,
        }
        if mode in ("recording_audio", "recording_video"):
            info["recording_elapsed_sec"] = round(max(0.0, now - self._recording_started_at), 1)
            info["recording_audio_level"] = round(self._recording_audio_level, 3)
            info["recording_audio_peak"] = round(self._recording_audio_peak, 3)
            info["recording_had_signal"] = self._recording_had_signal
        return info

    def visual_status(self) -> dict[str, Any]:
        with self._cond:
            return self._visual_status_locked()

    def _mark_guidance_picked_up_locked(self) -> list[Callable[[], None]]:
        now = time.monotonic()
        self.last_activity_at = now
        if (
            self.session_active
            and not self.paused
            and not self.cancelled_by_user
            and not self.ended_by_user
        ):
            self._explicit_ready = False
            self._working_until = now + 4.0
            self._working_detail = "Reading guidance"
        return self._snapshot_listeners_locked()

    def _drain_and_mark_delivered_locked(self) -> list[dict[str, Any]]:
        return self._clips.drain_to_delivered(time.monotonic())

    def drain_pending(self) -> list[dict[str, Any]]:
        listeners: list[Callable[[], None]] = []
        with self._cond:
            clips = self._drain_and_mark_delivered_locked()
            if clips:
                listeners = self._mark_guidance_picked_up_locked()
        if listeners:
            self._notify_listeners(listeners)
        return clips

    def peek_pending(self) -> list[dict[str, Any]]:
        """Non-destructive snapshot of pending clips (for strictly read-only status calls)."""
        with self._cond:
            return self._clips.peek_pending()

    def pop_delivered_for_cleanup(
        self,
        targets: Sequence[str] | None = None,
        min_age_sec: float = 0.0,
    ) -> list[GuidanceClip]:
        """Remove delivered clips eligible for deletion (by target id/path or grace age)."""
        with self._cond:
            return self._clips.pop_delivered_for_cleanup(
                targets=targets,
                min_age_sec=min_age_sec,
                now=time.monotonic(),
            )

    def pending_count(self) -> int:
        with self._cond:
            return self._clips.pending_count

    def tracked_clip_paths(self) -> list[str]:
        with self._cond:
            return self._clips.tracked_paths()

    def recent_clips(self) -> list[dict[str, Any]]:
        with self._cond:
            return self._clips.recent_dicts()

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "paused": self.paused,
                "guide_only": self.guide_only,
                "cancelled_by_user": self.cancelled_by_user,
                "ended_by_user": self.ended_by_user,
                "recording_mode": self.recording_mode,
                "encoding_in_progress": self.encoding_in_progress,
                "pending_count": self._clips.pending_count,
                "delivered_count": self._clips.delivered_count,
                "session_active": self.session_active,
                "visual_mode": self._visual_status_locked()["mode"],
                "last_error": self.last_error,
            }

    def _cancelled_blocker_locked(self) -> dict[str, Any]:
        return {
            "blocked": True,
            "cancelled": True,
            "reason": "cancelled_by_user",
            "message": _CANCELLED_TASK_MSG,
            "pending_guidance": [],
        }

    def _ended_blocker_locked(self) -> dict[str, Any]:
        return {
            "blocked": True,
            "cancelled": True,
            "ended_by_user": True,
            "session_active": False,
            "reason": "session_ended_by_user",
            "message": _ENDED_SESSION_MSG,
            "pending_guidance": [],
        }

    def ended_blocker(self) -> dict[str, Any] | None:
        """Return a blocker payload when the user ended the session completely."""
        with self._cond:
            return self._ended_blocker_locked() if self.ended_by_user else None

    def cancel_blocker(self) -> dict[str, Any] | None:
        """Return a blocker payload when the user ended the session or cancelled the current task."""
        with self._cond:
            if self.ended_by_user:
                return self._ended_blocker_locked()
            return self._cancelled_blocker_locked() if self.cancelled_by_user else None

    def guard_action(
        self,
        allow_when_pending: bool = False,
        wait_recording_timeout: float = 60.0,
        mutating: bool = True,
    ) -> dict[str, Any] | None:
        """Return None if safe to proceed, else a blocker payload explaining why."""
        listeners: list[Callable[[], None]] = []
        result: dict[str, Any] | None = None
        with self._cond:
            if self.ended_by_user:
                result = self._ended_blocker_locked()
            elif self.cancelled_by_user:
                result = self._cancelled_blocker_locked()
            elif self.paused:
                pending = self._drain_and_mark_delivered_locked()
                if pending:
                    listeners = self._mark_guidance_picked_up_locked()
                result = {
                    "blocked": True,
                    "reason": "paused_by_user_f10",
                    "message": "Agent input is paused. Do not retry until resumed.",
                    "pending_guidance": pending,
                }
            elif self.recording_mode is not None or self.encoding_in_progress:
                self._wait_recording_idle_locked(wait_recording_timeout)
                if self.ended_by_user:
                    result = self._ended_blocker_locked()
                elif self.cancelled_by_user:
                    result = self._cancelled_blocker_locked()
                else:
                    pending = self._drain_and_mark_delivered_locked()
                    if pending:
                        listeners = self._mark_guidance_picked_up_locked()
                    result = {
                        "blocked": True,
                        "reason": "user_interrupted_with_guidance",
                        "message": (
                            "User spoke/recorded during action. Action was skipped; "
                            "immediately call read_file on each pending_guidance path."
                        ),
                        "pending_guidance": pending,
                    }
            elif not allow_when_pending and self._clips.has_pending:
                pending = self._drain_and_mark_delivered_locked()
                if pending:
                    listeners = self._mark_guidance_picked_up_locked()
                result = {
                    "blocked": True,
                    "reason": "pending_guidance_must_be_read_first",
                    "message": (
                        "Unread user guidance is queued. Action was skipped; "
                        "immediately call read_file on each pending_guidance path first."
                    ),
                    "pending_guidance": pending,
                }
            elif mutating and self.guide_only:
                pending = self._drain_and_mark_delivered_locked()
                if pending:
                    listeners = self._mark_guidance_picked_up_locked()
                result = {
                    "blocked": True,
                    "reason": "guide_only_mode",
                    "message": (
                        "Session is in guide-only mode (mutating mouse/keyboard/clipboard/launch "
                        "actions are blocked). Use observation/pointing tools (screenshot, ocr_screen, "
                        "inspect_ui, highlight, speak, window_action focus) or call "
                        "set_guide_only(false) if the user asks."
                    ),
                    "pending_guidance": pending,
                }
        if listeners:
            self._notify_listeners(listeners)
        return result

    def guard_guidance_only(
        self,
        wait_recording_timeout: float = 60.0,
    ) -> dict[str, Any] | None:
        """Wait if mid-recording and yield on unread guidance, without blocking on pause/guide-only."""
        listeners: list[Callable[[], None]] = []
        result: dict[str, Any] | None = None
        with self._cond:
            if self.ended_by_user:
                result = self._ended_blocker_locked()
            elif self.cancelled_by_user:
                result = self._cancelled_blocker_locked()
            elif self.recording_mode is not None or self.encoding_in_progress:
                self._wait_recording_idle_locked(wait_recording_timeout)
                if self.ended_by_user:
                    result = self._ended_blocker_locked()
                elif self.cancelled_by_user:
                    result = self._cancelled_blocker_locked()
                else:
                    pending = self._drain_and_mark_delivered_locked()
                    if pending:
                        listeners = self._mark_guidance_picked_up_locked()
                    result = {
                        "blocked": True,
                        "reason": "user_interrupted_with_guidance",
                        "message": (
                            "User spoke/recorded during action. Action was skipped; "
                            "immediately call read_file on each pending_guidance path."
                        ),
                        "pending_guidance": pending,
                    }
            elif self._clips.has_pending:
                pending = self._drain_and_mark_delivered_locked()
                if pending:
                    listeners = self._mark_guidance_picked_up_locked()
                result = {
                    "blocked": True,
                    "reason": "pending_guidance_must_be_read_first",
                    "message": (
                        "Unread user guidance is queued. Action was skipped; "
                        "immediately call read_file on each pending_guidance path first."
                    ),
                    "pending_guidance": pending,
                }
        if listeners:
            self._notify_listeners(listeners)
        return result

    @staticmethod
    def _format_guidance_result(
        *,
        received: bool,
        superseded: bool,
        paused: bool,
        clips: list[dict[str, Any]],
        ended_by_user: bool = False,
    ) -> dict[str, Any]:
        if ended_by_user:
            return {
                "status": "session_ended_by_user",
                "ended_by_user": True,
                "session_active": False,
                "paused": False,
                "pending_guidance": [],
                "instruction": _ENDED_SESSION_MSG,
            }
        if received:
            return {
                "status": "guidance_received",
                "paused": paused,
                "pending_guidance": clips,
                "instruction": (
                    "Call read_file on each path in pending_guidance to hear/watch "
                    "the user's guidance, then call ack_guidance()."
                ),
            }
        if superseded:
            return {
                "status": "interrupted",
                "paused": paused,
                "pending_guidance": [],
                "instruction": (
                    "Listening was interrupted because the session became active or stopped."
                ),
            }
        return {
            "status": "timeout",
            "paused": paused,
            "pending_guidance": [],
            "instruction": (
                "No guidance clip received before timeout. Check in with the user "
                "or call wait_for_guidance again if staying in live mode."
            ),
        }

    def wait_for_guidance(self, timeout_sec: float = 120.0) -> dict[str, Any]:
        """Block until a guidance clip arrives or timeout expires (never cuts off mid-sentence)."""
        with self._cond:
            my_epoch, listeners = self._enter_listening_locked()
        self._notify_listeners(listeners)

        received = False
        superseded = False
        ended = False
        paused = False
        clips: list[dict[str, Any]] = []
        try:
            with self._cond:
                deadline = time.monotonic() + max(0.0, timeout_sec)
                while True:
                    if self.ended_by_user:
                        ended = True
                        break
                    if self._clips.has_pending:
                        break
                    if self._listen_epoch != my_epoch:
                        superseded = True
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if self.recording_mode is not None or self.encoding_in_progress:
                            ext_deadline = time.monotonic() + 60.0
                            while (
                                (self.recording_mode is not None or self.encoding_in_progress)
                                and not self._clips.has_pending
                                and not self.ended_by_user
                                and self._listen_epoch == my_epoch
                            ):
                                ext_rem = ext_deadline - time.monotonic()
                                if ext_rem <= 0:
                                    break
                                self._cond.wait(timeout=ext_rem)
                            if self.ended_by_user:
                                ended = True
                            elif not self._clips.has_pending and self._listen_epoch != my_epoch:
                                superseded = True
                        break
                    self._cond.wait(timeout=remaining)
                ended = ended or self.ended_by_user
                if not superseded and not ended:
                    clips = self._drain_and_mark_delivered_locked()
                    received = bool(clips)
                paused = self.paused
        finally:
            with self._cond:
                listeners = self._exit_listening_locked(my_epoch, received)
            if listeners:
                self._notify_listeners(listeners)

        return self._format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
            ended_by_user=ended,
        )

    async def wait_for_guidance_async(self, timeout_sec: float = 120.0) -> dict[str, Any]:
        """Async, cancellable wait for a guidance clip; clears listening state immediately on cancel."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def _on_change() -> None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

        with self._cond:
            my_epoch, listeners = self._enter_listening_locked()
            if _on_change not in self._listeners:
                self._listeners.append(_on_change)
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

        received = False
        superseded = False
        ended = False
        paused = False
        clips: list[dict[str, Any]] = []
        try:
            deadline = time.monotonic() + max(0.0, timeout_sec)
            ext_deadline: float | None = None
            while True:
                with self._cond:
                    if self.ended_by_user:
                        ended = True
                        paused = self.paused
                        break
                    if self._clips.has_pending:
                        clips = self._drain_and_mark_delivered_locked()
                        received = bool(clips)
                        paused = self.paused
                        break
                    if self._listen_epoch != my_epoch:
                        superseded = True
                        paused = self.paused
                        break
                    now = time.monotonic()
                    remaining = deadline - now
                    if remaining <= 0:
                        if self.recording_mode is not None or self.encoding_in_progress:
                            if ext_deadline is None:
                                ext_deadline = now + 60.0
                            remaining = ext_deadline - now
                            if remaining <= 0:
                                paused = self.paused
                                break
                        else:
                            paused = self.paused
                            break
                    wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=min(remaining, 0.25))
                except asyncio.TimeoutError:
                    pass
        finally:
            self.remove_listener(_on_change)
            with self._cond:
                ended = ended or self.ended_by_user
                listeners = self._exit_listening_locked(my_epoch, received)
            if listeners:
                self._notify_listeners(listeners)

        return self._format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
            ended_by_user=ended,
        )

    @staticmethod
    def _wait_cancelled_payload(start: float) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "cancelled_by_user",
            "cancelled": True,
            "elapsed_sec": round(time.monotonic() - start, 3),
            "paused": False,
            "pending_guidance": [],
            "instruction": _CANCELLED_WAIT_MSG,
        }

    @staticmethod
    def _wait_ended_payload(start: float) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "session_ended_by_user",
            "cancelled": True,
            "ended_by_user": True,
            "session_active": False,
            "elapsed_sec": round(time.monotonic() - start, 3),
            "paused": False,
            "pending_guidance": [],
            "instruction": _ENDED_WAIT_MSG,
        }

    def _wait_guidance_payload_locked(
        self, start: float
    ) -> tuple[dict[str, Any], list[Callable[[], None]]]:
        pending = self._drain_and_mark_delivered_locked()
        listeners = self._mark_guidance_picked_up_locked() if pending else []
        payload = {
            "ok": True,
            "status": "interrupted_by_guidance",
            "elapsed_sec": round(time.monotonic() - start, 3),
            "paused": self.paused,
            "pending_guidance": pending,
            "instruction": _READ_GUIDANCE_MSG,
        }
        return payload, listeners

    def interruptible_wait(self, seconds: float = 1.5) -> dict[str, Any]:
        """Sleep up to `seconds`, waking immediately on pause, cancel, exit, or F8/F9 guidance."""
        target_sec = max(0.05, min(30.0, float(seconds)))
        start = time.monotonic()
        deadline = start + target_sec
        listeners: list[Callable[[], None]] = []
        result: dict[str, Any]
        with self._cond:
            while True:
                if self.ended_by_user:
                    result = self._wait_ended_payload(start)
                    break
                if self.cancelled_by_user:
                    result = self._wait_cancelled_payload(start)
                    break
                if self.recording_mode is not None or self.encoding_in_progress:
                    self._wait_recording_idle_locked(60.0)
                    if self.ended_by_user:
                        result = self._wait_ended_payload(start)
                        break
                    if self.cancelled_by_user:
                        result = self._wait_cancelled_payload(start)
                        break
                    result, listeners = self._wait_guidance_payload_locked(start)
                    break
                if self._clips.has_pending:
                    result, listeners = self._wait_guidance_payload_locked(start)
                    break
                if self.paused:
                    result = {
                        "ok": True,
                        "status": "interrupted_by_pause",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": True,
                        "pending_guidance": [],
                    }
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result = {
                        "ok": True,
                        "status": "completed",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": self.paused,
                        "pending_guidance": [],
                    }
                    break
                self._cond.wait(timeout=remaining)
        if listeners:
            self._notify_listeners(listeners)
        return result
