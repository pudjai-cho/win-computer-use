"""Pure TTS speech history data model, normalization, and reading-delay helpers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

MAX_TTS_HISTORY = 50


@dataclass(frozen=True)
class TtsHistoryEntry:
    """Immutable single entry in the TTS speech history overlay."""

    seq: int
    text: str
    timestamp: str
    created_at: str
    muted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "text": self.text,
            "timestamp": self.timestamp,
            "created_at": self.created_at,
            "muted": self.muted,
        }


def normalize_tts_history(
    entries: Sequence[TtsHistoryEntry | dict[str, Any] | Any] | None,
    max_items: int = MAX_TTS_HISTORY,
) -> tuple[TtsHistoryEntry, ...]:
    """Normalize TTS history entries into a bounded tuple keeping the latest valid items."""
    if not entries or max_items <= 0:
        return ()
    out: list[TtsHistoryEntry] = []
    for raw in entries:
        if isinstance(raw, TtsHistoryEntry):
            raw_seq = raw.seq
            raw_text = raw.text
            raw_ts = raw.timestamp
            raw_created = raw.created_at
            raw_muted = raw.muted
        elif isinstance(raw, dict):
            raw_seq = raw.get("seq", 0)
            raw_text = raw.get("text", "")
            raw_ts = raw.get("timestamp", "")
            raw_created = raw.get("created_at", "")
            raw_muted = raw.get("muted", False)
        else:
            raw_seq = getattr(raw, "seq", 0)
            raw_text = getattr(raw, "text", "")
            raw_ts = getattr(raw, "timestamp", "")
            raw_created = getattr(raw, "created_at", "")
            raw_muted = getattr(raw, "muted", False)

        text = " ".join(str(raw_text or "").split())
        if not text:
            continue
        try:
            seq = int(raw_seq or 0)
        except (TypeError, ValueError):
            seq = 0
        timestamp = str(raw_ts or "").strip()
        created_at = str(raw_created or "").strip()
        out.append(
            TtsHistoryEntry(
                seq=seq,
                text=text,
                timestamp=timestamp,
                created_at=created_at,
                muted=bool(raw_muted),
            )
        )
    if len(out) > max_items:
        out = out[-max_items:]
    return tuple(out)


def estimate_muted_subtitle_sec(text: str, linger_sec: float = 2.0) -> float:
    """Estimate how long a muted subtitle should stay visible for comfortable reading."""
    cleaned = " ".join((text or "").split())
    weighted_len = sum(2.5 if ord(ch) > 0x2E80 else 1.0 for ch in cleaned)
    read_sec = max(2.5, min(12.0, weighted_len / 14.0))
    return read_sec + max(0.0, float(linger_sec))
