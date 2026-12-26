"""Shared screen-rect clamping, capture-rect resolution, and box normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .dpi import region_normalized_to_screen, resolve_monitor, resolve_monitor_for_rect
from .windows import get_foreground_window_info, get_window_rect


def clamp_rect_to_monitor(
    rect: dict[str, int],
    mon: dict[str, int],
) -> dict[str, int] | None:
    """Clamp a screen rect `{left, top, width, height}` to monitor bounds."""
    ml, mt = int(mon["left"]), int(mon["top"])
    mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
    left = max(ml, int(rect["left"]))
    top = max(mt, int(rect["top"]))
    right = min(mr, int(rect["left"]) + int(rect["width"]))
    bottom = min(mb, int(rect["top"]) + int(rect["height"]))
    if right <= left or bottom <= top:
        return None
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


def resolve_capture_rect(
    monitor: str = "active",
    hwnd: int | None = None,
    window_only: bool = False,
    region: Sequence[float] | None = None,
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any] | None]:
    """Resolve `(monitor_info, capture_rect, window_info)` clamped to monitor bounds."""
    fg = get_foreground_window_info()

    if region is not None:
        mon = resolve_monitor(monitor)
        return mon, region_normalized_to_screen(region, mon), fg

    if hwnd or window_only:
        target_hwnd = int(hwnd) if hwnd else (int(fg["hwnd"]) if fg else 0)
        if target_hwnd:
            wrect = get_window_rect(target_hwnd)
            if wrect is not None:
                mode = (monitor or "active").strip().lower()
                mon = (
                    resolve_monitor_for_rect(wrect, fallback=monitor)
                    if mode in {"active", "cursor"}
                    else resolve_monitor(monitor)
                )
                clamped = clamp_rect_to_monitor(wrect, mon)
                if clamped is not None:
                    win_info = (
                        fg
                        if (fg and int(fg["hwnd"]) == target_hwnd)
                        else {"hwnd": target_hwnd, "rect": wrect}
                    )
                    return mon, clamped, win_info

    mon = resolve_monitor(monitor)
    full_rect = {
        "left": int(mon["left"]),
        "top": int(mon["top"]),
        "width": int(mon["width"]),
        "height": int(mon["height"]),
    }
    return mon, full_rect, fg


def rect_to_normalized_box(
    x: float,
    y: float,
    w: float,
    h: float,
    mon: dict[str, int],
    *,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
) -> dict[str, Any]:
    """Convert pixel rectangle `(x, y, w, h)` relative to `(origin_x, origin_y)` into 0..1000 coords."""
    mw = max(1.0, float(mon["width"]))
    mh = max(1.0, float(mon["height"]))
    ml = float(mon["left"])
    mt = float(mon["top"])
    nx = round(((origin_x + x - ml) / mw) * 1000.0, 1)
    ny = round(((origin_y + y - mt) / mh) * 1000.0, 1)
    nw = round((w / mw) * 1000.0, 1)
    nh = round((h / mh) * 1000.0, 1)
    return {
        "rect_normalized": {"x": nx, "y": ny, "width": nw, "height": nh},
        "center": [round(nx + nw / 2.0, 1), round(ny + nh / 2.0, 1)],
    }
