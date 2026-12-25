"""Thread-safe shared state for recording, pause, and real-time guidance queues."""

from __future__ import annotations

from collections.abc import Sequence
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SkydiveState:
    """Coordinates push-to-talk recording state, F10 pause, and MCP tool guards."""

    def __init__(self, max_recent: int = 20) -> None:
        self._cond = threading.Condition()
        self._max_recent = max_recent
        self.paused: bool = False
        self.recording_mode: Literal["audio", "video"] | None = None
        self.encoding_in_progress: bool = False
        self.last_error: str | None = None
        self._pending: list[GuidanceClip] = []
        self._delivered: dict[str, tuple[GuidanceClip, float]] = {}
        self._recent: list[GuidanceClip] = []

    def begin_recording(self, mode: Literal["audio", "video"]) -> bool:
        with self._cond:
            if self.recording_mode is not None:
                return False
            self.recording_mode = mode
            self._cond.notify_all()
            return True

    def begin_encoding(self) -> None:
        with self._cond:
            self.recording_mode = None
            self.encoding_in_progress = True
            self._cond.notify_all()

    def finish_recording(
        self,
        clip: GuidanceClip | None,
        error: str | None = None,
    ) -> None:
        with self._cond:
            self.recording_mode = None
            self.encoding_in_progress = False
            self.last_error = error
            if clip is not None:
                self._pending.append(clip)
                self._recent.append(clip)
                if len(self._recent) > self._max_recent:
                    self._recent = self._recent[-self._max_recent :]
            self._cond.notify_all()

    def toggle_pause(self) -> bool:
        with self._cond:
            self.paused = not self.paused
            self._cond.notify_all()
            return self.paused

    def set_paused(self, paused: bool) -> bool:
        with self._cond:
            self.paused = bool(paused)
            self._cond.notify_all()
            return self.paused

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

    def recent_clips(self) -> list[dict[str, Any]]:
        with self._cond:
            return [c.to_dict() for c in self._recent]

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "paused": self.paused,
                "recording_mode": self.recording_mode,
                "encoding_in_progress": self.encoding_in_progress,
                "pending_count": len(self._pending),
                "delivered_count": len(self._delivered),
                "last_error": self.last_error,
            }

    def guard_action(
        self,
        allow_when_pending: bool = False,
        wait_recording_timeout: float = 60.0,
    ) -> dict[str, Any] | None:
        """Check whether a computer-use action may run.

        Returns None if safe to proceed, or a structured blocker payload if the
        user paused execution (F10), is currently recording/encoding guidance, or
        has unread guidance waiting to be inspected via read_file.
        """
        with self._cond:
            if self.paused:
                pending = self._drain_and_mark_delivered_locked()
                return {
                    "blocked": True,
                    "reason": "paused_by_user_f10",
                    "message": (
                        "Agent input is paused (F10). Do not retry actions until "
                        "the user resumes or asks you to continue."
                    ),
                    "pending_guidance": pending,
                }

            if self.recording_mode is not None or self.encoding_in_progress:
                deadline = time.monotonic() + max(0.1, wait_recording_timeout)
                while self.recording_mode is not None or self.encoding_in_progress:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)
                pending = self._drain_and_mark_delivered_locked()
                return {
                    "blocked": True,
                    "reason": "user_interrupted_with_guidance",
                    "message": (
                        "User spoke/recorded during action. Action was skipped; "
                        "immediately call read_file on each pending_guidance path "
                        "before taking your next action."
                    ),
                    "pending_guidance": pending,
                }

            if not allow_when_pending and self._pending:
                pending = self._drain_and_mark_delivered_locked()
                return {
                    "blocked": True,
                    "reason": "pending_guidance_must_be_read_first",
                    "message": (
                        "Unread user guidance is queued. Action was skipped; "
                        "immediately call read_file on each pending_guidance path first."
                    ),
                    "pending_guidance": pending,
                }

            return None

    def wait_for_guidance(self, timeout_sec: float = 120.0) -> dict[str, Any]:
        """Block until at least one guidance clip is queued or timeout expires.

        If the timeout expires while the user is actively holding F8/F9 or
        encoding is in progress, extends the wait by up to 60 seconds so we
        never cut off the user mid-sentence.
        """
        with self._cond:
            if self._pending:
                clips = self._drain_and_mark_delivered_locked()
                return {
                    "status": "guidance_received",
                    "paused": self.paused,
                    "pending_guidance": clips,
                    "instruction": (
                        "Call read_file on each path in pending_guidance to hear/watch "
                        "the user's guidance."
                    ),
                }

            deadline = time.monotonic() + max(0.0, timeout_sec)
            while not self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if self.recording_mode is not None or self.encoding_in_progress:
                        ext_deadline = time.monotonic() + 60.0
                        while (
                            self.recording_mode is not None or self.encoding_in_progress
                        ) and not self._pending:
                            ext_rem = ext_deadline - time.monotonic()
                            if ext_rem <= 0:
                                break
                            self._cond.wait(timeout=ext_rem)
                    break
                self._cond.wait(timeout=remaining)

            clips = self._drain_and_mark_delivered_locked()
            if clips:
                return {
                    "status": "guidance_received",
                    "paused": self.paused,
                    "pending_guidance": clips,
                    "instruction": (
                        "Call read_file on each path in pending_guidance to hear/watch "
                        "the user's guidance."
                    ),
                }
            return {
                "status": "timeout",
                "paused": self.paused,
                "pending_guidance": [],
                "instruction": (
                    "No F8/F9 guidance clip received before timeout. Check in with "
                    "the user or call wait_for_guidance again if staying in live mode."
                ),
            }

    def interruptible_wait(self, seconds: float = 1.5) -> dict[str, Any]:
        """Sleep up to `seconds`, waking immediately on pause or F8/F9 guidance."""
        target_sec = max(0.05, min(30.0, float(seconds)))
        start = time.monotonic()
        deadline = start + target_sec
        with self._cond:
            while True:
                if self.recording_mode is not None or self.encoding_in_progress:
                    ext_deadline = time.monotonic() + 60.0
                    while self.recording_mode is not None or self.encoding_in_progress:
                        ext_rem = ext_deadline - time.monotonic()
                        if ext_rem <= 0:
                            break
                        self._cond.wait(timeout=ext_rem)
                    clips = self._drain_and_mark_delivered_locked()
                    return {
                        "ok": True,
                        "status": "interrupted_by_guidance",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": self.paused,
                        "pending_guidance": clips,
                        "instruction": (
                            "Call read_file on each path in pending_guidance before "
                            "taking your next action."
                        ),
                    }
                if self._pending:
                    clips = self._drain_and_mark_delivered_locked()
                    return {
                        "ok": True,
                        "status": "interrupted_by_guidance",
                        "elapsed_sec": round(time.monotonic() - start, 3),
                        "paused": self.paused,
                        "pending_guidance": clips,
                        "instruction": (
                            "Call read_file on each path in pending_guidance before "
                            "taking your next action."
                        ),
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
