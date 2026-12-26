"""Cursor queries and DPI-aware mouse move/click/drag/scroll with modifier support."""

from __future__ import annotations

from collections.abc import Sequence
import ctypes
from ctypes import wintypes
import time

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


def mouse_click(
    button: str = "left",
    clicks: int = 1,
    modifiers: Sequence[str] | None = None,
) -> None:
    btn = button.lower()
    if btn == "left":
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    elif btn == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif btn == "middle":
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        raise ValueError(f"Unsupported mouse button: {button!r}")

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
) -> None:
    with hold_modifiers(modifiers):
        mouse_move(px1, py1)
        time.sleep(0.025)
        send_inputs([make_mouse_input(MOUSEEVENTF_LEFTDOWN)])
        # Give DWM / WinUI 3 title bars and drag handlers time to capture the pointer.
        time.sleep(0.035)
        steps = max(4, min(30, duration_ms // 12))
        step_sleep = max(0.005, (duration_ms / 1000.0) / steps)
        try:
            for i in range(1, steps + 1):
                t = i / steps
                mouse_move(round(px1 + (px2 - px1) * t), round(py1 + (py2 - py1) * t))
                time.sleep(step_sleep)
            time.sleep(0.025)
        finally:
            send_inputs([make_mouse_input(MOUSEEVENTF_LEFTUP)])


def mouse_scroll(delta_y: int = 0, delta_x: int = 0) -> None:
    """Scroll vertically (+up/-down) and/or horizontally (+right/-left) in wheel notches."""
    events = []
    if delta_y:
        events.append(make_mouse_input(MOUSEEVENTF_WHEEL, mouse_data=int(delta_y) * WHEEL_DELTA))
    if delta_x:
        events.append(make_mouse_input(MOUSEEVENTF_HWHEEL, mouse_data=int(delta_x) * WHEEL_DELTA))
    if events:
        send_inputs(events)
