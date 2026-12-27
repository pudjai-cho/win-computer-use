"""Cursor queries and DPI-aware mouse move/click/drag/scroll with modifier support."""

from __future__ import annotations

import ctypes
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes
from typing import Any

from .dpi import screen_to_virtual_absolute
from .keyboard import hold_modifiers
from .send_input import (
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    WHEEL_DELTA,
    make_mouse_input,
    send_inputs,
)

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def is_mouse_button_down(vk_button: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk_button) & 0x8000)


def mouse_move(px: int, py: int) -> None:
    ax, ay = screen_to_virtual_absolute(px, py)
    flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    send_inputs([make_mouse_input(flags, dx=ax, dy=ay)])


def _button_flags(button: str) -> tuple[int, int]:
    btn = button.lower()
    if btn == "left":
        return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    if btn == "right":
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if btn == "middle":
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    raise ValueError(f"Unsupported mouse button: {button!r}")


def mouse_click(
    button: str = "left",
    clicks: int = 1,
    modifiers: Sequence[str] | None = None,
) -> None:
    down, up = _button_flags(button)

    with hold_modifiers(modifiers):
        for i in range(max(1, clicks)):
            send_inputs([make_mouse_input(down), make_mouse_input(up)])
            if i + 1 < clicks:
                time.sleep(0.05)


def mouse_drag(
    px1: int,
    py1: int,
    px2: int,
    py2: int,
    duration_ms: int = 180,
    modifiers: Sequence[str] | None = None,
    *,
    button: str = "left",
    should_stop: Callable[[], bool] | None = None,
) -> None:
    down, up = _button_flags(button)
    with hold_modifiers(modifiers):
        mouse_move(px1, py1)
        time.sleep(0.025)
        send_inputs([make_mouse_input(down)])
        # Give DWM / WinUI 3 title bars and drag handlers time to capture the pointer.
        time.sleep(0.035)
        steps = max(4, min(30, duration_ms // 12))
        step_sleep = max(0.005, (duration_ms / 1000.0) / steps)
        try:
            for i in range(1, steps + 1):
                if should_stop is not None and should_stop():
                    break
                t = i / steps
                mouse_move(round(px1 + (px2 - px1) * t), round(py1 + (py2 - py1) * t))
                time.sleep(step_sleep)
            time.sleep(0.025)
        finally:
            send_inputs([make_mouse_input(up)])


def mouse_path(
    points: Sequence[tuple[int, int]],
    *,
    press_button: str | None = None,
    duration_ms: int = 400,
    modifiers: Sequence[str] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Move or drag the cursor along a sequence of pixel points with deadline-paced timing."""
    if not points:
        raise ValueError("points must contain at least 1 point")

    down_up: tuple[int, int] | None = (
        _button_flags(press_button) if press_button is not None else None
    )
    sent = 0
    interrupted = False
    total_sec = max(0, min(30000, int(duration_ms))) / 1000.0

    with hold_modifiers(modifiers):
        mouse_move(points[0][0], points[0][1])
        sent = 1
        if down_up is not None:
            down, up = down_up
            time.sleep(0.025)
            send_inputs([make_mouse_input(down)])
            time.sleep(0.035)
        try:
            start_t = time.monotonic()
            seg_count = len(points) - 1
            for idx, (px, py) in enumerate(points[1:], start=1):
                if should_stop is not None and should_stop():
                    interrupted = True
                    break
                mouse_move(px, py)
                sent += 1
                if total_sec > 0.0 and seg_count > 0:
                    remaining = (start_t + total_sec * (idx / seg_count)) - time.monotonic()
                    if remaining > 0.001:
                        time.sleep(remaining)
            if down_up is not None and not interrupted:
                time.sleep(0.025)
        finally:
            if down_up is not None:
                send_inputs([make_mouse_input(down_up[1])])

    return {
        "points_sent": sent,
        "total_points": len(points),
        "interrupted": interrupted,
    }


def mouse_scroll(delta_y: int = 0, delta_x: int = 0) -> None:
    """Scroll vertically (+up/-down) and/or horizontally (+right/-left) in wheel notches."""
    events = []
    if delta_y:
        events.append(make_mouse_input(MOUSEEVENTF_WHEEL, mouse_data=int(delta_y) * WHEEL_DELTA))
    if delta_x:
        events.append(make_mouse_input(MOUSEEVENTF_HWHEEL, mouse_data=int(delta_x) * WHEEL_DELTA))
    if events:
        send_inputs(events)
