"""Cursor queries and DPI-aware mouse move/click/drag/scroll with modifier support."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes
from typing import Any

from .dpi import screen_to_virtual_absolute
from .input_state import track_mouse_down, untrack_mouse_up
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
    SendInputError,
    make_mouse_input,
    send_inputs,
)

logger = logging.getLogger(__name__)

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
CLICK_MOVE_SETTLE_SEC = 0.025
CLICK_HOLD_SEC = 0.020

_USER32: ctypes.WinDLL | None = None


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u32.GetAsyncKeyState.restype = wintypes.SHORT
        _USER32 = u32
    return _USER32


def get_cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return 0, 0
    pt = wintypes.POINT()
    if _get_user32().GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def is_mouse_button_down(vk_button: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(_get_user32().GetAsyncKeyState(vk_button) & 0x8000)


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
    *,
    hold_sec: float = CLICK_HOLD_SEC,
) -> None:
    down, up = _button_flags(button)

    with hold_modifiers(modifiers):
        for i in range(max(1, clicks)):
            if hold_sec > 0:
                send_inputs([make_mouse_input(down)])
                track_mouse_down(up)
                had_error = False
                try:
                    time.sleep(hold_sec)
                except BaseException:
                    had_error = True
                    raise
                finally:
                    if untrack_mouse_up(up):
                        try:
                            send_inputs([make_mouse_input(up)])
                        except SendInputError as exc:
                            if not had_error:
                                raise
                            logger.warning("Failed to release mouse button after error: %s", exc)
            else:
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
        track_mouse_down(up)
        # Give DWM / WinUI 3 title bars and drag handlers time to capture the pointer.
        had_error = False
        try:
            time.sleep(0.035)
            steps = max(4, min(30, duration_ms // 12))
            step_sleep = max(0.005, (duration_ms / 1000.0) / steps)
            for i in range(1, steps + 1):
                if should_stop is not None and should_stop():
                    break
                t = i / steps
                mouse_move(round(px1 + (px2 - px1) * t), round(py1 + (py2 - py1) * t))
                time.sleep(step_sleep)
            time.sleep(0.025)
        except BaseException:
            had_error = True
            raise
        finally:
            if untrack_mouse_up(up):
                try:
                    send_inputs([make_mouse_input(up)])
                except SendInputError as exc:
                    if not had_error:
                        raise
                    logger.warning("Failed to release mouse button after error: %s", exc)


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
        button_held = False
        had_error = False
        if down_up is not None:
            down, up = down_up
            time.sleep(0.025)
            send_inputs([make_mouse_input(down)])
            track_mouse_down(up)
            button_held = True
        try:
            if button_held:
                time.sleep(0.035)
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
            if button_held and not interrupted:
                time.sleep(0.025)
        except BaseException:
            had_error = True
            raise
        finally:
            if down_up is not None and button_held and untrack_mouse_up(down_up[1]):
                try:
                    send_inputs([make_mouse_input(down_up[1])])
                except SendInputError as exc:
                    if not had_error:
                        raise
                    logger.warning("Failed to release mouse button after error: %s", exc)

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
