"""Subtle non-blocking Windows audio feedback cues."""

from __future__ import annotations

import sys
import threading

_PATTERNS: dict[str, list[tuple[int, int]]] = {
    "start_text": [(740, 55)],
    "start_audio": [(880, 70)],
    "start_video": [(660, 55), (990, 55)],
    "saved": [(1046, 70)],
    "silent_warning": [(440, 110), (330, 160)],
    "discarded": [(330, 90)],
    "error": [(260, 140)],
    "paused": [(440, 120)],
    "resumed": [(784, 120)],
    "stopped": [(587, 90), (392, 140)],
    "exited": [(523, 70), (392, 70), (262, 130)],
    "tts_muted": [(523, 70), (392, 70)],
    "tts_unmuted": [(660, 70), (880, 70)],
    "overlay_local": [(587, 65), (440, 75)],
    "overlay_shared": [(587, 65), (784, 75)],
}


def play_beep(kind: str, enabled: bool = True) -> None:
    """Play a subtle non-blocking beep pattern on a daemon thread."""
    if not enabled or sys.platform != "win32":
        return
    pattern = _PATTERNS.get(kind)
    if not pattern:
        return

    def _run() -> None:
        try:
            import winsound

            for freq, dur in pattern:
                winsound.Beep(freq, dur)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True, name="wcu-beep").start()
