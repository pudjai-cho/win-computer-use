"""DPI awareness, monitor enumeration, and normalized 0..1000 coordinate math."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Sequence
from ctypes import wintypes
from typing import Any

import mss

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CMONITORS = 80

_DPI_AWARENESS_MODE = "unknown"
_USER32: ctypes.WinDLL | None = None
_SHCORE: ctypes.WinDLL | None = None


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        u32.GetSystemMetrics.argtypes = [ctypes.c_int]
        u32.GetSystemMetrics.restype = ctypes.c_int
        u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        u32.MonitorFromPoint.restype = wintypes.HMONITOR
        u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        u32.GetMonitorInfoW.restype = wintypes.BOOL
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        _USER32 = u32
    return _USER32


def _get_shcore() -> ctypes.WinDLL:
    global _SHCORE
    if _SHCORE is None:
        sh = ctypes.WinDLL("shcore", use_last_error=True)
        sh.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        sh.SetProcessDpiAwareness.restype = ctypes.c_long
        _SHCORE = sh
    return _SHCORE


def ensure_dpi_awareness() -> str:
    """Enable Per-Monitor DPI Awareness V2 on Windows so coordinates match pixels."""
    global _DPI_AWARENESS_MODE
    if sys.platform != "win32":
        _DPI_AWARENESS_MODE = "non-windows"
        return _DPI_AWARENESS_MODE
    try:
        user32 = _get_user32()
        ctypes.set_last_error(0)
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _DPI_AWARENESS_MODE = "per_monitor_v2"
            return _DPI_AWARENESS_MODE
        if ctypes.get_last_error() == 5:
            _DPI_AWARENESS_MODE = "already_set"
            return _DPI_AWARENESS_MODE
    except Exception:
        pass
    try:
        hr = int(_get_shcore().SetProcessDpiAwareness(2))
        if hr == 0:
            _DPI_AWARENESS_MODE = "per_monitor_v1"
        elif hr == -2147024891:  # E_ACCESSDENIED
            _DPI_AWARENESS_MODE = "already_set"
        else:
            _DPI_AWARENESS_MODE = f"hr={hr}"
    except Exception as exc:
        _DPI_AWARENESS_MODE = f"error:{exc}"
    return _DPI_AWARENESS_MODE


def get_dpi_awareness_mode() -> str:
    return _DPI_AWARENESS_MODE


if sys.platform == "win32":
    ensure_dpi_awareness()


def normalized_to_screen(x: float, y: float, mon: dict[str, int]) -> tuple[int, int]:
    """Map normalized 0..1000 coordinates within `mon` to virtual-desktop pixels."""
    cx = max(0.0, min(1000.0, float(x)))
    cy = max(0.0, min(1000.0, float(y)))
    w = max(1, int(mon["width"]))
    h = max(1, int(mon["height"]))
    px = int(mon["left"]) + round((cx / 1000.0) * (w - 1))
    py = int(mon["top"]) + round((cy / 1000.0) * (h - 1))
    return px, py


def screen_to_normalized(px: int, py: int, mon: dict[str, int]) -> tuple[float, float]:
    """Map virtual-desktop pixels to normalized 0..1000 coordinates within `mon`."""
    w = max(1, int(mon["width"]) - 1)
    h = max(1, int(mon["height"]) - 1)
    nx = ((px - int(mon["left"])) / w) * 1000.0
    ny = ((py - int(mon["top"])) / h) * 1000.0
    return round(nx, 1), round(ny, 1)


def region_normalized_to_screen(
    region: Sequence[float],
    mon: dict[str, int],
) -> dict[str, int]:
    """Convert normalized `[x, y, width, height]` (0..1000) to clamped screen rect."""
    if len(region) != 4:
        raise ValueError("region must be [x, y, width, height] in 0..1000 coordinates")
    rx, ry, rw, rh = (float(v) for v in region)
    if rw <= 0 or rh <= 0:
        raise ValueError("region width and height must be positive")
    x1 = max(0.0, min(1000.0, rx))
    y1 = max(0.0, min(1000.0, ry))
    x2 = max(x1, min(1000.0, rx + rw))
    y2 = max(y1, min(1000.0, ry + rh))

    mon_left = int(mon["left"])
    mon_top = int(mon["top"])
    mon_w = int(mon["width"])
    mon_h = int(mon["height"])

    left = mon_left + int(round((x1 / 1000.0) * mon_w))
    top = mon_top + int(round((y1 / 1000.0) * mon_h))
    right = mon_left + int(round((x2 / 1000.0) * mon_w))
    bottom = mon_top + int(round((y2 / 1000.0) * mon_h))

    left = max(mon_left, min(mon_left + mon_w - 1, left))
    top = max(mon_top, min(mon_top + mon_h - 1, top))
    width = max(1, min(mon_left + mon_w - left, right - left))
    height = max(1, min(mon_top + mon_h - top, bottom - top))
    return {"left": left, "top": top, "width": width, "height": height}


def screen_to_virtual_absolute_from_bounds(
    px: int, py: int, vx: int, vy: int, vw: int, vh: int
) -> tuple[int, int]:
    """Map virtual-desktop pixels to 0..65535 SendInput absolute coords."""
    dw = max(1, vw - 1)
    dh = max(1, vh - 1)
    ax = round(((px - vx) * 65535) / dw)
    ay = round(((py - vy) * 65535) / dh)
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def get_virtual_desktop_bounds() -> tuple[int, int, int, int]:
    user32 = _get_user32()
    return (
        int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
    )


def get_monitor_work_area(mon: dict[str, Any]) -> dict[str, int]:
    """Return the usable work area rect (excluding taskbar) for `mon`."""
    fallback = {
        "left": int(mon["left"]),
        "top": int(mon["top"]),
        "width": int(mon["width"]),
        "height": int(mon["height"]),
    }
    if sys.platform != "win32":
        return fallback
    try:
        user32 = _get_user32()
        cx = int(mon["left"]) + int(mon["width"]) // 2
        cy = int(mon["top"]) + int(mon["height"]) // 2
        hmon = user32.MonitorFromPoint(wintypes.POINT(cx, cy), 2)  # MONITOR_DEFAULTTONEAREST
        if not hmon:
            return fallback
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return fallback
        rc = mi.rcWork
        w = int(rc.right - rc.left)
        h = int(rc.bottom - rc.top)
        if w <= 0 or h <= 0:
            return fallback
        return {
            "left": int(rc.left),
            "top": int(rc.top),
            "width": w,
            "height": h,
        }
    except Exception:
        return fallback


def get_display_topology_key() -> tuple[int, int, int, int, int]:
    """Return a lightweight `(vx, vy, vw, vh, count)` key that changes on display hot-plug/resize."""
    if sys.platform != "win32":
        return (0, 0, 0, 0, 0)
    try:
        user32 = _get_user32()
        return (
            int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CMONITORS)),
        )
    except Exception:
        return (0, 0, 0, 0, 0)


def screen_to_virtual_absolute(px: int, py: int) -> tuple[int, int]:
    vx, vy, vw, vh = get_virtual_desktop_bounds()
    return screen_to_virtual_absolute_from_bounds(px, py, vx, vy, vw, vh)


def _cursor_xy() -> tuple[int, int]:
    pt = wintypes.POINT()
    if _get_user32().GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def list_monitors() -> list[dict[str, Any]]:
    """List physical monitors (1-indexed) plus virtual desktop (index 0)."""
    cx, cy = _cursor_xy()
    mss_cls = getattr(mss, "MSS", mss.mss)
    with mss_cls() as sct:
        result: list[dict[str, Any]] = []
        for idx, m in enumerate(sct.monitors):
            contains = (
                idx > 0
                and m["left"] <= cx < m["left"] + m["width"]
                and m["top"] <= cy < m["top"] + m["height"]
            )
            result.append(
                {
                    "index": idx,
                    "kind": "virtual_all" if idx == 0 else ("primary" if idx == 1 else "secondary"),
                    "left": int(m["left"]),
                    "top": int(m["top"]),
                    "width": int(m["width"]),
                    "height": int(m["height"]),
                    "contains_cursor": contains,
                }
            )
        return result


def resolve_monitor(monitor: str = "active") -> dict[str, Any]:
    """Resolve monitor selector ('active'/'cursor', 'primary', 'all', or '1'/'2'/...)."""
    monitors = list_monitors()
    physical = monitors[1:] if len(monitors) > 1 else monitors
    mode = (monitor or "active").strip().lower()

    if mode in {"active", "cursor"}:
        cx, cy = _cursor_xy()
        for m in physical:
            if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                return m
        return physical[0]
    if mode == "primary":
        return physical[0]
    if mode == "all":
        return monitors[0]
    if mode.isdigit():
        idx = int(mode)
        for m in monitors:
            if m["index"] == idx:
                return m
        raise ValueError(f"Monitor index {idx} not found (available: 0..{len(monitors) - 1})")
    raise ValueError(f"Invalid monitor selector: {monitor!r}")


def resolve_monitor_for_rect(rect: dict[str, int], fallback: str = "active") -> dict[str, Any]:
    """Return the physical monitor with the largest overlap with `rect` (or nearest center)."""
    monitors = list_monitors()
    physical = monitors[1:] if len(monitors) > 1 else monitors
    if not physical:
        return resolve_monitor(fallback)

    rl = int(rect["left"])
    rt = int(rect["top"])
    rr = rl + int(rect["width"])
    rb = rt + int(rect["height"])

    best_mon: dict[str, Any] | None = None
    best_area = 0
    for m in physical:
        ml, mt = int(m["left"]), int(m["top"])
        mr, mb = ml + int(m["width"]), mt + int(m["height"])
        ow = max(0, min(rr, mr) - max(rl, ml))
        oh = max(0, min(rb, mb) - max(rt, mt))
        area = ow * oh
        if area > best_area:
            best_area = area
            best_mon = m
    if best_mon is not None:
        return best_mon

    cx = rl + (rr - rl) / 2.0
    cy = rt + (rb - rt) / 2.0
    return min(
        physical,
        key=lambda m: (
            (int(m["left"]) + int(m["width"]) / 2.0 - cx) ** 2
            + (int(m["top"]) + int(m["height"]) / 2.0 - cy) ** 2
        ),
    )
