"""Thread-safe shared state for recording, pause, guide-only mode, visual activity, and guidance queues."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ._state_payloads import (
    cancelled_blocker_payload,
    ended_blocker_payload,
    evaluate_guidance_wait_step,
    format_guidance_result,
    guide_only_blocker_payload,
    interrupted_recording_blocker_payload,
    paused_blocker_payload,
    pending_guidance_blocker_payload,
    recording_in_progress_blocker_payload,
    wait_cancelled_payload,
    wait_completed_payload,
    wait_ended_payload,
    wait_guidance_payload,
    wait_paused_payload,
    wait_recording_in_progress_payload,
)
from .guidance_queue import GuidanceClip, GuidanceQueue
from .task_list import (
    SubtaskItem,
    TaskItem,
    all_tasks_finished,
    has_unfinished_tasks,
    normalize_task_items,
)
from .tts_history import MAX_TTS_HISTORY, TtsHistoryEntry

__all__ = [
    "GuidanceClip",
    "SessionState",
    "SubtaskItem",
    "TaskItem",
    "TtsHistoryEntry",
    "utc_now_iso",
]


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class SessionState:
    """Coordinates recording state, F10 pause, guide-only mode, live activity, and MCP guards."""

    def __init__(
        self,
        max_recent: int = 20,
        max_tts_history: int = MAX_TTS_HISTORY,
        overlay_exclude_capture: bool = False,
    ) -> None:
        self._cond = threading.Condition()
        self.paused: bool = False
        self.guide_only: bool = False
        self.cancelled_by_user: bool = False
        self.ended_by_user: bool = False
        self.recording_mode: Literal["audio", "video"] | None = None
        self.encoding_in_progress: bool = False
        self.text_input_open: bool = False
        self.last_error: str | None = None
        self._recording_started_at: float = 0.0
        self._text_input_started_at: float = 0.0
        self._recording_audio_level: float = 0.0
        self._recording_audio_peak: float = 0.0
        self._recording_had_signal: bool = False
        self._clips = GuidanceQueue(max_recent=max_recent)
        self._working_depth: int = 0
        self._working_until: float = 0.0
        self._working_detail: str = ""
        self._task_label: str = ""
        self._tasks: tuple[TaskItem, ...] = ()
        self._subtitle_text: str = ""
        self._subtitle_token: int = 0
        self._subtitle_speaking: bool = False
        self._subtitle_expires_at: float = 0.0
        self.tts_muted: bool = False
        self.tts_history_visible: bool = False
        self.overlay_exclude_capture: bool = bool(overlay_exclude_capture)
        self._tts_history_seq: int = 0
        self._tts_history: deque[TtsHistoryEntry] = deque(
            maxlen=max(1, int(max_tts_history))
        )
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

    def _clear_subtitle_locked(self) -> bool:
        had = bool(self._subtitle_text)
        self._subtitle_text = ""
        self._subtitle_speaking = False
        self._subtitle_expires_at = 0.0
        return had

    def _snapshot_listeners_locked(self) -> list[Callable[[], None]]:
        return list(self._listeners)

    def _notify_listeners(self, callbacks: list[Callable[[], None]]) -> None:
        for cb in callbacks:
            with suppress(Exception):
                cb()

    def _is_guidance_input_active_locked(self) -> bool:
        return (
            self.recording_mode is not None
            or self.encoding_in_progress
            or self.text_input_open
        )

    def _active_input_mode_locked(self) -> str | None:
        if self.recording_mode is not None:
            return self.recording_mode
        if self.text_input_open:
            return "text"
        return None

    def _active_input_elapsed_locked(self) -> float | None:
        if self.recording_mode is not None and self._recording_started_at > 0.0:
            return max(0.0, time.monotonic() - self._recording_started_at)
        if self.text_input_open and self._text_input_started_at > 0.0:
            return max(0.0, time.monotonic() - self._text_input_started_at)
        return None

    def _wait_recording_idle_locked(self, timeout_sec: float = 60.0) -> None:
        deadline = time.monotonic() + max(0.1, timeout_sec)
        while self._is_guidance_input_active_locked():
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
            self.text_input_open = False
            self._text_input_started_at = 0.0
            self._reset_recording_metrics_locked()
            self._reset_working_locked()
            self._clear_subtitle_locked()
            self.tts_history_visible = False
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
            self.text_input_open = False
            self._text_input_started_at = 0.0
            self._reset_recording_metrics_locked()
            self._reset_working_locked()
            self._clear_subtitle_locked()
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
            or self.text_input_open
        )

    def touch_activity(self) -> None:
        with self._cond:
            self.last_activity_at = time.monotonic()

    def is_idle_expired(
        self,
        idle_timeout_sec: float,
        working_idle_timeout_sec: float | None = None,
    ) -> bool:
        with self._cond:
            if not self.session_active:
                return False
            if (
                self._listening
                or self.recording_mode is not None
                or self.encoding_in_progress
                or self.text_input_open
                or self._working_depth > 0
                or self.paused
                or self._clips.has_pending
                or has_unfinished_tasks(self._tasks)
            ):
                return False
            is_idle_state = (
                self.cancelled_by_user
                or self._explicit_ready
                or all_tasks_finished(self._tasks)
            )
            eff_timeout = (
                idle_timeout_sec
                if is_idle_state or working_idle_timeout_sec is None
                else working_idle_timeout_sec
            )
            if eff_timeout <= 0:
                return False
            return (time.monotonic() - self.last_activity_at) >= eff_timeout

    def add_listener(self, callback: Callable[[], None]) -> None:
        with self._cond:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[], None]) -> None:
        with self._cond, suppress(ValueError):
            self._listeners.remove(callback)

    def can_record_guidance(self) -> bool:
        """Return True when F8/F9 recording hotkeys should be intercepted."""
        with self._cond:
            if not self.session_active or self.text_input_open:
                return False
            if self.recording_mode is not None:
                return True
            return not self.encoding_in_progress

    def can_open_text_input(self) -> bool:
        """Return True when the F7 text steering hotkey should be intercepted."""
        with self._cond:
            return (
                self.session_active
                and self.recording_mode is None
                and not self.encoding_in_progress
            )

    def begin_text_input(self) -> bool:
        """Mark the floating text steering popup as open (holds agent actions)."""
        with self._cond:
            if (
                not self.session_active
                or self.text_input_open
                or self.recording_mode is not None
                or self.encoding_in_progress
            ):
                return False
            now = time.monotonic()
            self.text_input_open = True
            self._text_input_started_at = now
            self._clear_subtitle_locked()
            self.last_activity_at = now
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return True

    def finish_text_input(self, text: str | None = None) -> GuidanceClip | None:
        """Close the text steering popup and optionally enqueue an inline text guidance entry."""
        cleaned = (text or "").strip()
        clip: GuidanceClip | None = None
        with self._cond:
            was_open = self.text_input_open
            self.text_input_open = False
            self._text_input_started_at = 0.0
            self.last_activity_at = time.monotonic()
            if cleaned:
                clip = GuidanceClip(
                    id=f"text_{uuid4().hex[:8]}",
                    kind="text",
                    text=cleaned,
                    created_at=utc_now_iso(),
                )
                self.cancelled_by_user = False
                self._task_label = ""
                if all_tasks_finished(self._tasks):
                    self._tasks = ()
                self._clips.add(clip)
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked() if (was_open or clip is not None) else []
        if listeners:
            self._notify_listeners(listeners)
        return clip

    def submit_text_guidance(self, text: str) -> GuidanceClip | None:
        """Enqueue an inline text guidance entry and clear text-input-open state."""
        return self.finish_text_input(text)

    def begin_recording(self, mode: Literal["audio", "video"]) -> bool:
        with self._cond:
            if self.recording_mode is not None:
                return False
            now = time.monotonic()
            self.recording_mode = mode
            self._reset_recording_metrics_locked()
            self._clear_subtitle_locked()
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
    ) -> list[dict[str, Any]]:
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

    def tasks(self) -> list[dict[str, Any]]:
        """Return the current task checklist as a list of serializable dicts."""
        with self._cond:
            return [t.to_dict() for t in self._tasks]

    def set_subtitle(
        self,
        text: str,
        *,
        token: int = 0,
        speaking: bool = True,
        max_sec: float = 45.0,
    ) -> None:
        """Display or update the bottom-center TTS subtitle overlay."""
        cleaned = " ".join((text or "").split())
        if not cleaned:
            self.clear_subtitle(token=None)
            return
        now = time.monotonic()
        with self._cond:
            self._subtitle_text = cleaned
            self._subtitle_token = int(token)
            self._subtitle_speaking = bool(speaking)
            self._subtitle_expires_at = now + max(1.0, float(max_sec))
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

    def finish_subtitle(self, *, token: int, linger_sec: float = 2.0) -> None:
        """Mark the active subtitle as finished speaking and start its linger timer."""
        with self._cond:
            if int(token) != self._subtitle_token or not self._subtitle_text:
                return
            self._subtitle_speaking = False
            if linger_sec <= 0.0:
                self._clear_subtitle_locked()
            else:
                self._subtitle_expires_at = time.monotonic() + float(linger_sec)
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

    def clear_subtitle(self, *, token: int | None = None) -> bool:
        """Clear the subtitle immediately (if token matches, or unconditionally when None)."""
        with self._cond:
            if token is not None and int(token) != self._subtitle_token:
                return False
            changed = self._clear_subtitle_locked()
            listeners = self._snapshot_listeners_locked() if changed else []
        if changed:
            self._notify_listeners(listeners)
        return changed

    def toggle_tts_muted(self) -> bool:
        """Toggle TTS audio mute state and notify overlay listeners."""
        with self._cond:
            self.tts_muted = not self.tts_muted
            muted = self.tts_muted
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return muted

    def set_tts_muted(self, muted: bool) -> bool:
        """Explicitly set TTS audio mute state and notify overlay listeners if changed."""
        new_val = bool(muted)
        with self._cond:
            changed = self.tts_muted != new_val
            self.tts_muted = new_val
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked() if changed else []
        if changed:
            self._notify_listeners(listeners)
        return new_val

    def toggle_tts_history(self) -> bool:
        """Toggle visibility of the on-screen TTS speech history card."""
        with self._cond:
            self.tts_history_visible = not self.tts_history_visible
            visible = self.tts_history_visible
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return visible

    def set_tts_history_visible(self, visible: bool) -> bool:
        """Explicitly show or hide the on-screen TTS speech history card."""
        new_val = bool(visible)
        with self._cond:
            changed = self.tts_history_visible != new_val
            self.tts_history_visible = new_val
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked() if changed else []
        if changed:
            self._notify_listeners(listeners)
        return new_val

    def toggle_overlay_exclude_capture(self) -> bool:
        """Toggle overlays between shareable (False) and local-only capture-excluded (True)."""
        with self._cond:
            self.overlay_exclude_capture = not self.overlay_exclude_capture
            exclude = self.overlay_exclude_capture
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return exclude

    def set_overlay_exclude_capture(self, exclude: bool) -> bool:
        """Explicitly set overlay capture exclusion state and notify listeners if changed."""
        new_val = bool(exclude)
        with self._cond:
            changed = self.overlay_exclude_capture != new_val
            self.overlay_exclude_capture = new_val
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked() if changed else []
        if changed:
            self._notify_listeners(listeners)
        return new_val

    def record_tts_history(
        self,
        text: str,
        *,
        muted: bool = False,
    ) -> TtsHistoryEntry | None:
        """Append a timestamped TTS utterance to the in-memory speech history ring buffer."""
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return None
        ts = datetime.now().strftime("%H:%M:%S")
        created_at = utc_now_iso()
        with self._cond:
            self._tts_history_seq += 1
            entry = TtsHistoryEntry(
                seq=self._tts_history_seq,
                text=cleaned,
                timestamp=ts,
                created_at=created_at,
                muted=bool(muted),
            )
            self._tts_history.append(entry)
            listeners = (
                self._snapshot_listeners_locked()
                if self.tts_history_visible
                else []
            )
        if listeners:
            self._notify_listeners(listeners)
        return entry

    def tts_history(self) -> list[dict[str, Any]]:
        """Return recorded TTS speech history entries as serializable dicts."""
        with self._cond:
            return [entry.to_dict() for entry in self._tts_history]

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
                "subtitle": "",
                "subtitle_speaking": False,
                "tts_muted": self.tts_muted,
                "overlay_exclude_capture": self.overlay_exclude_capture,
                "tts_history_visible": False,
                "tts_history": [],
            }
        now = time.monotonic()
        if (
            self._subtitle_text
            and self._subtitle_expires_at > 0.0
            and now >= self._subtitle_expires_at
        ):
            self._clear_subtitle_locked()
        rem = max(0.0, self._working_until - now)
        pending_count = self._clips.pending_count
        if self.recording_mode == "audio":
            mode = "recording_audio"
        elif self.recording_mode == "video":
            mode = "recording_video"
        elif self.encoding_in_progress:
            mode = "encoding"
        elif self.text_input_open:
            mode = "typing_text"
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
            "subtitle": self._subtitle_text,
            "subtitle_speaking": bool(self._subtitle_text and self._subtitle_speaking),
            "tts_muted": self.tts_muted,
            "overlay_exclude_capture": self.overlay_exclude_capture,
            "tts_history_visible": self.tts_history_visible,
            "tts_history": (
                [entry.to_dict() for entry in self._tts_history]
                if self.tts_history_visible
                else []
            ),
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
        scale_by_duration: bool = False,
    ) -> list[GuidanceClip]:
        """Remove delivered clips eligible for deletion (by target id/path or grace age)."""
        with self._cond:
            return self._clips.pop_delivered_for_cleanup(
                targets=targets,
                min_age_sec=min_age_sec,
                scale_by_duration=scale_by_duration,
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
                "text_input_open": self.text_input_open,
                "pending_count": self._clips.pending_count,
                "delivered_count": self._clips.delivered_count,
                "session_active": self.session_active,
                "visual_mode": self._visual_status_locked()["mode"],
                "tts_muted": self.tts_muted,
                "overlay_exclude_capture": self.overlay_exclude_capture,
                "tts_history_visible": self.tts_history_visible,
                "tts_history_count": len(self._tts_history),
                "last_error": self.last_error,
            }

    def ended_blocker(self) -> dict[str, Any] | None:
        """Return a blocker payload when the user ended the session completely."""
        with self._cond:
            return ended_blocker_payload() if self.ended_by_user else None

    def cancel_blocker(self) -> dict[str, Any] | None:
        """Return a blocker payload when the user ended the session or cancelled the current task."""
        with self._cond:
            if self.ended_by_user:
                return ended_blocker_payload()
            return cancelled_blocker_payload() if self.cancelled_by_user else None

    def _drain_pending_with_listeners_locked(
        self,
    ) -> tuple[list[dict[str, Any]], list[Callable[[], None]]]:
        pending = self._drain_and_mark_delivered_locked()
        listeners = self._mark_guidance_picked_up_locked() if pending else []
        return pending, listeners

    def _recording_elapsed_locked(self) -> float | None:
        if self.recording_mode is not None and self._recording_started_at > 0.0:
            return max(0.0, time.monotonic() - self._recording_started_at)
        return None

    def _run_guard(
        self,
        *,
        check_pause: bool,
        allow_when_pending: bool,
        check_guide_only: bool,
        wait_recording_timeout: float,
    ) -> dict[str, Any] | None:
        listeners: list[Callable[[], None]] = []
        result: dict[str, Any] | None = None
        with self._cond:
            if self.ended_by_user:
                result = ended_blocker_payload()
            elif self.cancelled_by_user:
                result = cancelled_blocker_payload()
            elif check_pause and self.paused:
                pending, listeners = self._drain_pending_with_listeners_locked()
                result = paused_blocker_payload(pending)
            elif self._is_guidance_input_active_locked():
                was_text_only = (
                    self.text_input_open
                    and self.recording_mode is None
                    and not self.encoding_in_progress
                )
                self._wait_recording_idle_locked(wait_recording_timeout)
                if self.ended_by_user:
                    result = ended_blocker_payload()
                elif self.cancelled_by_user:
                    result = cancelled_blocker_payload()
                elif self._is_guidance_input_active_locked():
                    result = recording_in_progress_blocker_payload(
                        mode=self._active_input_mode_locked(),
                        elapsed_sec=self._active_input_elapsed_locked(),
                    )
                else:
                    pending, listeners = self._drain_pending_with_listeners_locked()
                    if pending or not was_text_only:
                        result = interrupted_recording_blocker_payload(pending)
                    elif check_pause and self.paused:
                        result = paused_blocker_payload(pending)
                    elif check_guide_only and self.guide_only:
                        result = guide_only_blocker_payload(pending)
                    else:
                        result = None
            elif not allow_when_pending and self._clips.has_pending:
                pending, listeners = self._drain_pending_with_listeners_locked()
                result = pending_guidance_blocker_payload(pending)
            elif check_guide_only and self.guide_only:
                pending, listeners = self._drain_pending_with_listeners_locked()
                result = guide_only_blocker_payload(pending)
        if listeners:
            self._notify_listeners(listeners)
        return result

    def guard_action(
        self,
        allow_when_pending: bool = False,
        wait_recording_timeout: float = 60.0,
        mutating: bool = True,
    ) -> dict[str, Any] | None:
        """Return None if safe to proceed, else a blocker payload explaining why."""
        return self._run_guard(
            check_pause=True,
            allow_when_pending=allow_when_pending,
            check_guide_only=mutating,
            wait_recording_timeout=wait_recording_timeout,
        )

    def guard_guidance_only(
        self,
        wait_recording_timeout: float = 60.0,
    ) -> dict[str, Any] | None:
        """Wait if mid-recording and yield on unread guidance, without blocking on pause/guide-only."""
        return self._run_guard(
            check_pause=False,
            allow_when_pending=False,
            check_guide_only=False,
            wait_recording_timeout=wait_recording_timeout,
        )

    def wait_for_guidance(
        self,
        timeout_sec: float = 120.0,
        *,
        recording_grace_sec: float = 60.0,
    ) -> dict[str, Any]:
        """Block until a guidance clip arrives or timeout expires (never cuts off mid-sentence)."""
        with self._cond:
            my_epoch, listeners = self._enter_listening_locked()
        self._notify_listeners(listeners)

        received = False
        superseded = False
        ended = False
        paused = False
        recording_in_progress = False
        rec_mode: str | None = None
        rec_elapsed: float | None = None
        clips: list[dict[str, Any]] = []
        try:
            with self._cond:
                deadline = time.monotonic() + max(0.0, timeout_sec)
                ext_deadline: float | None = None
                while True:
                    outcome, remaining, ext_deadline = evaluate_guidance_wait_step(
                        ended_by_user=self.ended_by_user,
                        has_pending=self._clips.has_pending,
                        epoch_matches=(self._listen_epoch == my_epoch),
                        recording_or_encoding=self._is_guidance_input_active_locked(),
                        now=time.monotonic(),
                        deadline=deadline,
                        ext_deadline=ext_deadline,
                        grace_sec=recording_grace_sec,
                    )
                    if outcome == "ended":
                        ended = True
                        break
                    if outcome == "superseded":
                        superseded = True
                        break
                    if outcome == "recording_in_progress":
                        recording_in_progress = True
                        rec_mode = self._active_input_mode_locked()
                        rec_elapsed = self._active_input_elapsed_locked()
                        break
                    if outcome in ("received", "timeout"):
                        break
                    self._cond.wait(timeout=remaining)
                ended = ended or self.ended_by_user
                if not superseded and not ended and not recording_in_progress:
                    clips = self._drain_and_mark_delivered_locked()
                    received = bool(clips)
                paused = self.paused
        finally:
            with self._cond:
                listeners = self._exit_listening_locked(my_epoch, received)
            if listeners:
                self._notify_listeners(listeners)

        return format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
            ended_by_user=ended,
            recording_in_progress=recording_in_progress,
            recording_mode=rec_mode,
            recording_elapsed_sec=rec_elapsed,
        )

    async def wait_for_guidance_async(
        self,
        timeout_sec: float = 120.0,
        *,
        recording_grace_sec: float = 60.0,
    ) -> dict[str, Any]:
        """Async, cancellable wait for a guidance clip; clears listening state immediately on cancel."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def _on_change() -> None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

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
        recording_in_progress = False
        rec_mode: str | None = None
        rec_elapsed: float | None = None
        clips: list[dict[str, Any]] = []
        try:
            deadline = time.monotonic() + max(0.0, timeout_sec)
            ext_deadline: float | None = None
            while True:
                with self._cond:
                    outcome, remaining, ext_deadline = evaluate_guidance_wait_step(
                        ended_by_user=self.ended_by_user,
                        has_pending=self._clips.has_pending,
                        epoch_matches=(self._listen_epoch == my_epoch),
                        recording_or_encoding=self._is_guidance_input_active_locked(),
                        now=time.monotonic(),
                        deadline=deadline,
                        ext_deadline=ext_deadline,
                        grace_sec=recording_grace_sec,
                    )
                    if outcome == "ended":
                        ended = True
                        paused = self.paused
                        break
                    if outcome == "received":
                        clips = self._drain_and_mark_delivered_locked()
                        received = bool(clips)
                        paused = self.paused
                        break
                    if outcome == "superseded":
                        superseded = True
                        paused = self.paused
                        break
                    if outcome == "recording_in_progress":
                        recording_in_progress = True
                        rec_mode = self._active_input_mode_locked()
                        rec_elapsed = self._active_input_elapsed_locked()
                        paused = self.paused
                        break
                    if outcome == "timeout":
                        paused = self.paused
                        break
                    wake.clear()
                with suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=min(remaining, 0.25))
        finally:
            self.remove_listener(_on_change)
            with self._cond:
                ended = ended or self.ended_by_user
                listeners = self._exit_listening_locked(my_epoch, received)
            if listeners:
                self._notify_listeners(listeners)

        return format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
            ended_by_user=ended,
            recording_in_progress=recording_in_progress,
            recording_mode=rec_mode,
            recording_elapsed_sec=rec_elapsed,
        )

    def _wait_guidance_payload_locked(
        self, start: float
    ) -> tuple[dict[str, Any], list[Callable[[], None]]]:
        pending, listeners = self._drain_pending_with_listeners_locked()
        return wait_guidance_payload(start, self.paused, pending), listeners

    def interruptible_wait(
        self,
        seconds: float = 1.5,
        *,
        wait_recording_timeout: float = 60.0,
    ) -> dict[str, Any]:
        """Sleep up to `seconds`, waking immediately on pause, cancel, exit, or F8/F9 guidance."""
        target_sec = max(0.05, min(30.0, float(seconds)))
        start = time.monotonic()
        deadline = start + target_sec
        listeners: list[Callable[[], None]] = []
        result: dict[str, Any]
        with self._cond:
            while True:
                if self.ended_by_user:
                    result = wait_ended_payload(start)
                    break
                if self.cancelled_by_user:
                    result = wait_cancelled_payload(start)
                    break
                if self._is_guidance_input_active_locked():
                    was_text_only = (
                        self.text_input_open
                        and self.recording_mode is None
                        and not self.encoding_in_progress
                    )
                    self._wait_recording_idle_locked(wait_recording_timeout)
                    if self.ended_by_user:
                        result = wait_ended_payload(start)
                        break
                    if self.cancelled_by_user:
                        result = wait_cancelled_payload(start)
                        break
                    if self._is_guidance_input_active_locked():
                        result = wait_recording_in_progress_payload(
                            start,
                            self.paused,
                            mode=self._active_input_mode_locked(),
                            elapsed_sec=self._active_input_elapsed_locked(),
                        )
                        break
                    if was_text_only and not self._clips.has_pending:
                        continue
                    result, listeners = self._wait_guidance_payload_locked(start)
                    break
                if self._clips.has_pending:
                    result, listeners = self._wait_guidance_payload_locked(start)
                    break
                if self.paused:
                    result = wait_paused_payload(start)
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result = wait_completed_payload(start, self.paused)
                    break
                self._cond.wait(timeout=remaining)
        if listeners:
            self._notify_listeners(listeners)
        return result
