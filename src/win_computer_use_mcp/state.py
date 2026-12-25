"""Thread-safe shared state for recording, pause, guide-only mode, visual activity, and guidance queues."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any, Literal


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class GuidanceClip:
    id: str
    kind: Literal["audio", "video"]
    path: str
    duration_sec: float
    created_at: str
    monitor: dict[str, Any] | None = None
    note: str = ""
    audio_peak_db: float | None = None
    audio_rms_db: float | None = None
    audio_silent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SessionState:
    """Coordinates recording state, F10 pause, guide-only mode, live activity, and MCP guards."""

    def __init__(self, max_recent: int = 20) -> None:
        self._cond = threading.Condition()
        self._max_recent = max_recent
        self.paused: bool = False
        self.guide_only: bool = False
        self.cancelled_by_user: bool = False
        self.recording_mode: Literal["audio", "video"] | None = None
        self.encoding_in_progress: bool = False
        self.last_error: str | None = None
        self._recording_started_at: float = 0.0
        self._recording_audio_level: float = 0.0
        self._recording_audio_peak: float = 0.0
        self._recording_had_signal: bool = False
        self._pending: list[GuidanceClip] = []
        self._delivered: dict[str, tuple[GuidanceClip, float]] = {}
        self._recent: list[GuidanceClip] = []
        self._working_depth: int = 0
        self._working_until: float = 0.0
        self._working_detail: str = ""
        self._listening: bool = False
        self._explicit_ready: bool = False
        self._listen_epoch: int = 0
        self.session_active: bool = False
        self.last_activity_at: float = 0.0
        self._listeners: list[Callable[[], None]] = []

    def activate_session(self, guide_only: bool | None = None) -> bool:
        """Mark session active (border visible + hotkeys active)."""
        with self._cond:
            changed = not self.session_active
            was_cancelled = self.cancelled_by_user
            was_ready = self._explicit_ready
            guide_changed = guide_only is not None and self.guide_only != bool(guide_only)
            self.session_active = True
            self.cancelled_by_user = False
            self._explicit_ready = False
            if guide_only is not None:
                self.guide_only = bool(guide_only)
            self.last_activity_at = time.monotonic()
            listeners = self._snapshot_listeners_locked()
        if changed or was_cancelled or guide_changed or was_ready:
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

    def deactivate_session(self) -> bool:
        """Mark session inactive (dormant: border hidden + hotkeys released)."""
        with self._cond:
            changed = self.session_active
            was_listening = self._listening
            self.session_active = False
            self.paused = False
            self.guide_only = False
            self.cancelled_by_user = False
            self._listening = False
            self._explicit_ready = False
            self._listen_epoch += 1
            self._recording_started_at = 0.0
            self._recording_audio_level = 0.0
            self._recording_audio_peak = 0.0
            self._recording_had_signal = False
            self._working_depth = 0
            self._working_until = 0.0
            self._working_detail = ""
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        if changed or was_listening:
            self._notify_listeners(listeners)
        return changed

    def cancel_current_task(self) -> list[GuidanceClip]:
        """Cancel all active work, clear pause/pending clips, and stay ready for a new recording."""
        with self._cond:
            self.cancelled_by_user = True
            self.paused = False
            self._explicit_ready = False
            self._recording_started_at = 0.0
            self._recording_audio_level = 0.0
            self._recording_audio_peak = 0.0
            self._recording_had_signal = False
            self._working_depth = 0
            self._working_until = 0.0
            self._working_detail = ""
            self.last_activity_at = time.monotonic()
            dropped = list(self._pending)
            self._pending.clear()
            if dropped:
                dropped_ids = {c.id for c in dropped}
                self._recent = [c for c in self._recent if c.id not in dropped_ids]
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return dropped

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
            if self.encoding_in_progress or self.paused or self._working_depth > 0:
                return False
            return self._listening or self.cancelled_by_user or self._explicit_ready

    def _notify_listeners(self, callbacks: list[Callable[[], None]]) -> None:
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def _snapshot_listeners_locked(self) -> list[Callable[[], None]]:
        return list(self._listeners)

    def begin_recording(self, mode: Literal["audio", "video"]) -> bool:
        with self._cond:
            if self.recording_mode is not None:
                return False
            now = time.monotonic()
            self.recording_mode = mode
            self._recording_started_at = now
            self._recording_audio_level = 0.0
            self._recording_audio_peak = 0.0
            self._recording_had_signal = False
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
            self._recording_started_at = 0.0
            self._recording_audio_level = 0.0
            self._recording_audio_peak = 0.0
            self._recording_had_signal = False
            self.last_error = error
            self.last_activity_at = time.monotonic()
            if clip is not None:
                self.cancelled_by_user = False
                self._pending.append(clip)
                self._recent.append(clip)
                if len(self._recent) > self._max_recent:
                    self._recent = self._recent[-self._max_recent :]
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

    def toggle_pause(self) -> bool:
        with self._cond:
            self.paused = not self.paused
            paused = self.paused
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)
        return paused

    def set_paused(self, paused: bool) -> bool:
        with self._cond:
            self.paused = bool(paused)
            res = self.paused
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

    def set_visual_activity(
        self,
        status: Literal["ready", "working"],
        detail: str = "",
        hold_sec: float = 8.0,
    ) -> dict[str, Any]:
        """Explicitly set border visual activity back to ready or keep working."""
        with self._cond:
            self.last_activity_at = time.monotonic()
            if status == "ready":
                self._explicit_ready = True
                self._working_until = 0.0
                self._working_detail = detail
            else:
                self._listening = False
                self._explicit_ready = False
                self._listen_epoch += 1
                self._working_until = (time.monotonic() + float(hold_sec)) if hold_sec > 0 else 0.0
                self._working_detail = detail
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
                "working_expires_in_sec": None,
                "guide_only": False,
            }
        now = time.monotonic()
        rem = max(0.0, self._working_until - now)
        if self.recording_mode == "audio":
            mode = "recording_audio"
        elif self.recording_mode == "video":
            mode = "recording_video"
        elif self.encoding_in_progress:
            mode = "encoding"
        elif self.paused:
            mode = "paused"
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
        has_detail = mode == "working" and (self._working_depth > 0 or rem > 0.0)
        info: dict[str, Any] = {
            "mode": mode,
            "detail": self._working_detail if has_detail else "",
            "working_expires_in_sec": (
                round(rem, 2) if (mode == "working" and self._working_depth == 0 and rem > 0.0) else None
            ),
            "guide_only": self.guide_only,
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

    def _drain_and_mark_delivered_locked(self) -> list[dict[str, Any]]:
        if not self._pending:
            return []
        now = time.monotonic()
        clips = list(self._pending)
        self._pending.clear()
        for c in clips:
            self._delivered[c.id] = (c, now)
        return [c.to_dict() for c in clips]

    def drain_pending(self) -> list[dict[str, Any]]:
        with self._cond:
            return self._drain_and_mark_delivered_locked()

    def peek_pending(self) -> list[dict[str, Any]]:
        """Non-destructive snapshot of pending clips (for strictly read-only status calls)."""
        with self._cond:
            return [c.to_dict() for c in self._pending]

    def pop_delivered_for_cleanup(
        self,
        targets: Sequence[str] | None = None,
        min_age_sec: float = 0.0,
    ) -> list[GuidanceClip]:
        """Remove delivered clips eligible for deletion (by target id/path or grace age)."""
        with self._cond:
            if not self._delivered:
                return []
            popped: list[GuidanceClip] = []
            if targets:
                target_ids = {t.strip() for t in targets if t and t.strip()}
                target_paths: set[str] = set()
                for t in target_ids:
                    try:
                        target_paths.add(str(Path(t).resolve()).lower())
                    except OSError:
                        pass
                for cid, (clip, _ts) in list(self._delivered.items()):
                    try:
                        clip_path_norm = str(Path(clip.path).resolve()).lower()
                    except OSError:
                        clip_path_norm = clip.path.lower()
                    if cid in target_ids or clip_path_norm in target_paths:
                        popped.append(clip)
                        del self._delivered[cid]
            else:
                now = time.monotonic()
                threshold = max(0.0, float(min_age_sec))
                for cid, (clip, delivered_at) in list(self._delivered.items()):
                    if (now - delivered_at) >= threshold:
                        popped.append(clip)
                        del self._delivered[cid]

            if popped:
                removed_ids = {c.id for c in popped}
                self._recent = [c for c in self._recent if c.id not in removed_ids]
            return popped

    def pending_count(self) -> int:
        with self._cond:
            return len(self._pending)

    def tracked_clip_paths(self) -> list[str]:
        with self._cond:
            return [c.path for c in self._pending] + [
                c.path for c, _ts in self._delivered.values()
            ]

    def recent_clips(self) -> list[dict[str, Any]]:
        with self._cond:
            return [c.to_dict() for c in self._recent]

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "paused": self.paused,
                "guide_only": self.guide_only,
                "cancelled_by_user": self.cancelled_by_user,
                "recording_mode": self.recording_mode,
                "encoding_in_progress": self.encoding_in_progress,
                "pending_count": len(self._pending),
                "delivered_count": len(self._delivered),
                "session_active": self.session_active,
                "visual_mode": self._visual_status_locked()["mode"],
                "last_error": self.last_error,
            }

    def _cancelled_blocker_locked(self) -> dict[str, Any]:
        return {
            "blocked": True,
            "cancelled": True,
            "reason": "cancelled_by_user",
            "message": (
                "User pressed the Stop hotkey (Shift+F10) to cancel all current tasks. "
                "Abandon the previous task immediately and call wait_for_guidance() to "
                "wait for a new F8/F9 recording (or start_session() only if the user "
                "gives a new task in chat)."
            ),
            "pending_guidance": [],
        }

    def cancel_blocker(self) -> dict[str, Any] | None:
        """Return a blocker payload when the user cancelled the current task."""
        with self._cond:
            if self.cancelled_by_user:
                return self._cancelled_blocker_locked()
            return None

    def guard_action(
        self,
        allow_when_pending: bool = False,
        wait_recording_timeout: float = 60.0,
        mutating: bool = True,
    ) -> dict[str, Any] | None:
        """Return None if safe to proceed, else a blocker payload explaining why."""
        with self._cond:
            if self.cancelled_by_user:
                return self._cancelled_blocker_locked()
            if self.paused:
                return {
                    "blocked": True,
                    "reason": "paused_by_user_f10",
                    "message": "Agent input is paused. Do not retry until resumed.",
                    "pending_guidance": self._drain_and_mark_delivered_locked(),
                }
            if self.recording_mode is not None or self.encoding_in_progress:
                deadline = time.monotonic() + max(0.1, wait_recording_timeout)
                while self.recording_mode is not None or self.encoding_in_progress:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)
                if self.cancelled_by_user:
                    return self._cancelled_blocker_locked()
                return {
                    "blocked": True,
                    "reason": "user_interrupted_with_guidance",
                    "message": (
                        "User spoke/recorded during action. Action was skipped; "
                        "immediately call read_file on each pending_guidance path."
                    ),
                    "pending_guidance": self._drain_and_mark_delivered_locked(),
                }
            if not allow_when_pending and self._pending:
                return {
                    "blocked": True,
                    "reason": "pending_guidance_must_be_read_first",
                    "message": (
                        "Unread user guidance is queued. Action was skipped; "
                        "immediately call read_file on each pending_guidance path first."
                    ),
                    "pending_guidance": self._drain_and_mark_delivered_locked(),
                }
            if mutating and self.guide_only:
                return {
                    "blocked": True,
                    "reason": "guide_only_mode",
                    "message": (
                        "Session is in guide-only mode (mutating mouse/keyboard/clipboard/launch "
                        "actions are blocked). Use observation/pointing tools (screenshot, ocr_screen, "
                        "inspect_ui, highlight, speak, window_action focus) or call "
                        "set_guide_only(false) if the user asks."
                    ),
                    "pending_guidance": self._drain_and_mark_delivered_locked(),
                }
            return None

    def _format_guidance_result(
        self,
        *,
        received: bool,
        superseded: bool,
        paused: bool,
        clips: list[dict[str, Any]],
    ) -> dict[str, Any]:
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
            self._listen_epoch += 1
            my_epoch = self._listen_epoch
            self._listening = True
            self._explicit_ready = False
            self._working_until = 0.0
            self._working_detail = ""
            self.last_activity_at = time.monotonic()
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

        received = False
        superseded = False
        paused = False
        clips: list[dict[str, Any]] = []
        try:
            with self._cond:
                deadline = time.monotonic() + max(0.0, timeout_sec)
                while True:
                    if self._pending:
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
                                and not self._pending
                                and self._listen_epoch == my_epoch
                            ):
                                ext_rem = ext_deadline - time.monotonic()
                                if ext_rem <= 0:
                                    break
                                self._cond.wait(timeout=ext_rem)
                            if not self._pending and self._listen_epoch != my_epoch:
                                superseded = True
                        break
                    self._cond.wait(timeout=remaining)
                if not superseded:
                    clips = self._drain_and_mark_delivered_locked()
                    received = bool(clips)
                paused = self.paused
        finally:
            listeners = []
            with self._cond:
                updated = False
                if self._listen_epoch == my_epoch:
                    self._listening = False
                    updated = True
                now = time.monotonic()
                self.last_activity_at = now
                if received:
                    self._explicit_ready = False
                    self._working_until = now + 8.0
                    self._working_detail = "reading guidance"
                    updated = True
                if updated:
                    listeners = self._snapshot_listeners_locked()
            if listeners:
                self._notify_listeners(listeners)

        return self._format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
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
            self._listen_epoch += 1
            my_epoch = self._listen_epoch
            self._listening = True
            self._explicit_ready = False
            self._working_until = 0.0
            self._working_detail = ""
            self.last_activity_at = time.monotonic()
            if _on_change not in self._listeners:
                self._listeners.append(_on_change)
            self._cond.notify_all()
            listeners = self._snapshot_listeners_locked()
        self._notify_listeners(listeners)

        received = False
        superseded = False
        paused = False
        clips: list[dict[str, Any]] = []
        try:
            deadline = time.monotonic() + max(0.0, timeout_sec)
            ext_deadline: float | None = None
            while True:
                with self._cond:
                    if self._pending:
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
            listeners = []
            with self._cond:
                updated = False
                if self._listen_epoch == my_epoch:
                    self._listening = False
                    updated = True
                now = time.monotonic()
                self.last_activity_at = now
                if received:
                    self._explicit_ready = False
                    self._working_until = now + 8.0
                    self._working_detail = "reading guidance"
                    updated = True
                if updated:
                    listeners = self._snapshot_listeners_locked()
            if listeners:
                self._notify_listeners(listeners)

        return self._format_guidance_result(
            received=received,
            superseded=superseded,
            paused=paused,
            clips=clips,
        )

    def interruptible_wait(self, seconds: float = 1.5) -> dict[str, Any]:
        """Sleep up to `seconds`, waking immediately on pause, cancel, or F8/F9 guidance."""
        target_sec = max(0.05, min(30.0, float(seconds)))
        start = time.monotonic()
        deadline = start + target_sec
        with self._cond:
            while True:
                if self.cancelled_by_user:
                    return {
                        "ok": True,
                        "status": "cancelled_by_user",
                        "cancelled": True,
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": False,
                        "pending_guidance": [],
                        "instruction": (
                            "User pressed the Stop hotkey to cancel all current tasks. "
                            "Abandon the current task immediately and call "
                            "wait_for_guidance() to wait for a new F8/F9 recording."
                        ),
                    }
                if self.recording_mode is not None or self.encoding_in_progress:
                    ext_deadline = time.monotonic() + 60.0
                    while self.recording_mode is not None or self.encoding_in_progress:
                        ext_rem = ext_deadline - time.monotonic()
                        if ext_rem <= 0:
                            break
                        self._cond.wait(timeout=ext_rem)
                    if self.cancelled_by_user:
                        return {
                            "ok": True,
                            "status": "cancelled_by_user",
                            "cancelled": True,
                            "elapsed_sec": round(time.monotonic() - start, 3),
                            "paused": False,
                            "pending_guidance": [],
                            "instruction": (
                                "User pressed the Stop hotkey to cancel all current tasks. "
                                "Abandon the current task immediately and call "
                                "wait_for_guidance() to wait for a new F8/F9 recording."
                            ),
                        }
                    return {
                        "ok": True,
                        "status": "interrupted_by_guidance",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": self.paused,
                        "pending_guidance": self._drain_and_mark_delivered_locked(),
                        "instruction": "Call read_file on each path in pending_guidance before acting.",
                    }
                if self._pending:
                    return {
                        "ok": True,
                        "status": "interrupted_by_guidance",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": self.paused,
                        "pending_guidance": self._drain_and_mark_delivered_locked(),
                        "instruction": "Call read_file on each path in pending_guidance before acting.",
                    }
                if self.paused:
                    return {
                        "ok": True,
                        "status": "interrupted_by_pause",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": True,
                        "pending_guidance": [],
                    }
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            return {
                "ok": True,
                "status": "completed",
                "elapsed_sec": round(time.monotonic() - start, 3),
                "paused": self.paused,
                "pending_guidance": [],
            }
