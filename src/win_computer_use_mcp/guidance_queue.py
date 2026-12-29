"""Guidance clip model and in-memory pending/delivered/recent queue."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal


@dataclass(frozen=True)
class GuidanceClip:
    id: str
    kind: Literal["audio", "video", "text"]
    path: str = ""
    duration_sec: float = 0.0
    created_at: str = ""
    monitor: dict[str, Any] | None = None
    note: str = ""
    audio_peak_db: float | None = None
    audio_rms_db: float | None = None
    audio_silent: bool = False
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "text":
            out: dict[str, Any] = {
                "id": self.id,
                "kind": "text",
                "text": self.text,
                "created_at": self.created_at,
            }
            if self.note:
                out["note"] = self.note
            return out
        out = asdict(self)
        if not out.get("text"):
            out.pop("text", None)
        return out


class GuidanceQueue:
    """Tracks pending, delivered, and recent guidance clips (caller holds lock)."""

    def __init__(self, max_recent: int = 20) -> None:
        self._max_recent = max_recent
        self._pending: list[GuidanceClip] = []
        self._delivered: dict[str, tuple[GuidanceClip, float]] = {}
        self._recent: list[GuidanceClip] = []

    @property
    def has_pending(self) -> bool:
        return bool(self._pending)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def delivered_count(self) -> int:
        return len(self._delivered)

    def add(self, clip: GuidanceClip) -> None:
        self._pending.append(clip)
        self._recent.append(clip)
        if len(self._recent) > self._max_recent:
            self._recent = self._recent[-self._max_recent :]

    def drop_pending(self) -> list[GuidanceClip]:
        dropped = list(self._pending)
        self._pending.clear()
        if dropped:
            dropped_ids = {c.id for c in dropped}
            self._recent = [c for c in self._recent if c.id not in dropped_ids]
        return dropped

    def drain_to_delivered(self, now: float) -> list[dict[str, Any]]:
        if not self._pending:
            return []
        clips = list(self._pending)
        self._pending.clear()
        for clip in clips:
            if clip.path:
                self._delivered[clip.id] = (clip, now)
        return [c.to_dict() for c in clips]

    def peek_pending(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self._pending]

    def pop_delivered_for_cleanup(
        self,
        *,
        targets: Sequence[str] | None = None,
        min_age_sec: float = 0.0,
        scale_by_duration: bool = False,
        now: float,
    ) -> list[GuidanceClip]:
        if not self._delivered:
            return []
        popped: list[GuidanceClip] = []
        if targets:
            target_ids = {t.strip() for t in targets if t and t.strip()}
            target_paths: set[str] = set()
            for t in target_ids:
                with contextlib.suppress(OSError):
                    target_paths.add(str(Path(t).resolve()).lower())
            for cid, (clip, _ts) in list(self._delivered.items()):
                try:
                    clip_path_norm = str(Path(clip.path).resolve()).lower()
                except OSError:
                    clip_path_norm = clip.path.lower()
                if cid in target_ids or clip_path_norm in target_paths:
                    popped.append(clip)
                    del self._delivered[cid]
        else:
            threshold = max(0.0, float(min_age_sec))
            for cid, (clip, delivered_at) in list(self._delivered.items()):
                effective_threshold = threshold
                if scale_by_duration and threshold > 0.0 and clip.duration_sec > 30.0:
                    effective_threshold = max(threshold, min(600.0, clip.duration_sec + 60.0))
                if (now - delivered_at) >= effective_threshold:
                    popped.append(clip)
                    del self._delivered[cid]

        if popped:
            removed_ids = {c.id for c in popped}
            self._recent = [c for c in self._recent if c.id not in removed_ids]
        return popped

    def tracked_paths(self) -> list[str]:
        return [c.path for c in self._pending if c.path] + [
            c.path for c, _ts in self._delivered.values() if c.path
        ]

    def recent_dicts(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self._recent]
