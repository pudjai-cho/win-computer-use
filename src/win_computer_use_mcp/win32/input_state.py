"""Thread-safe tracker of agent-held mouse buttons and keys with atomic LIFO release."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from .send_input import (
    INPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    make_key_input,
    make_mouse_input,
    send_inputs,
)

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_HELD_BUTTON_UPS: list[int] = []
_HELD_KEYS: list[tuple[int, bool]] = []


def track_mouse_down(up_flag: int) -> None:
    """Record an agent-pressed mouse button by its corresponding UP event flag."""
    with _LOCK:
        if up_flag not in _HELD_BUTTON_UPS:
            _HELD_BUTTON_UPS.append(up_flag)


def untrack_mouse_up(up_flag: int) -> bool:
    """Remove a tracked mouse button UP flag; return False if already emergency-released."""
    with _LOCK:
        try:
            _HELD_BUTTON_UPS.remove(up_flag)
            return True
        except ValueError:
            return False


def track_key_down(vk: int, extended: bool) -> None:
    """Record an agent-pressed key in press order."""
    with _LOCK:
        _HELD_KEYS.append((int(vk), bool(extended)))


def untrack_key_up(vk: int, extended: bool) -> bool:
    """Remove the most recent matching tracked key; return False if already emergency-released."""
    target = (int(vk), bool(extended))
    with _LOCK:
        for i in range(len(_HELD_KEYS) - 1, -1, -1):
            if _HELD_KEYS[i] == target:
                del _HELD_KEYS[i]
                return True
        return False


def held_inputs_snapshot() -> tuple[list[int], list[tuple[int, bool]]]:
    """Return copies of currently tracked `(button_up_flags, held_keys)`."""
    with _LOCK:
        return list(_HELD_BUTTON_UPS), list(_HELD_KEYS)


def clear_held_inputs() -> None:
    """Clear tracked inputs without emitting any Win32 events (for tests)."""
    with _LOCK:
        _HELD_BUTTON_UPS.clear()
        _HELD_KEYS.clear()


def release_all_held_inputs(*, send_fn: Callable[[list[INPUT]], Any] | None = None) -> int:
    """Atomically drain and release all agent-held mouse buttons and keys in LIFO order.

    Returns the number of release events submitted (0 without calling SendInput if idle).
    """
    with _LOCK:
        if not _HELD_BUTTON_UPS and not _HELD_KEYS:
            return 0
        buttons = list(_HELD_BUTTON_UPS)
        keys = list(_HELD_KEYS)
        _HELD_BUTTON_UPS.clear()
        _HELD_KEYS.clear()

    events: list[INPUT] = []
    seen_buttons: set[int] = set()
    for up_flag in reversed(buttons):
        if up_flag not in seen_buttons:
            seen_buttons.add(up_flag)
            events.append(make_mouse_input(up_flag))

    seen_keys: set[tuple[int, bool]] = set()
    for vk, ext in reversed(keys):
        key = (vk, ext)
        if key not in seen_keys:
            seen_keys.add(key)
            flags = (KEYEVENTF_EXTENDEDKEY if ext else 0) | KEYEVENTF_KEYUP
            events.append(make_key_input(vk=vk, flags=flags))

    emitter = send_fn or send_inputs
    try:
        emitter(events)
    except Exception as exc:
        logger.warning("Emergency release of %d held input(s) failed: %s", len(events), exc)
    return len(events)
