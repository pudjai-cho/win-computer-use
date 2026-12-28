"""Managed click-through Win32 highlight boxes (Segoe UI, edge-clamped) and click pulse rings."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes

from ._gdi_window import (
    COLOR_KEY_MAGENTA,
    DT_CENTER,
    DT_SINGLELINE,
    DT_VCENTER,
    NULL_BRUSH,
    PAINTSTRUCT,
    PS_SOLID,
    TRANSPARENT_BK,
    WM_CLOSE,
    WM_DESTROY,
    WM_PAINT,
    WM_TIMER,
    create_segoe_ui_font,
    hex_to_colorref,
    make_gdi_dlls,
    post_window_message,
    run_layered_overlay_window,
)
from .dpi import get_virtual_desktop_bounds

logger = logging.getLogger(__name__)


class HighlightManager:
    """Tracks active highlight overlay windows so they can be replaced or dismissed cleanly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_hwnds: set[int] = set()

    def clear(self) -> int:
        """Close all active highlight windows and return how many were signalled."""
        with self._lock:
            hwnds = list(self._active_hwnds)
            self._active_hwnds.clear()
        for hwnd in hwnds:
            post_window_message(hwnd, WM_CLOSE)
        return len(hwnds)

    def active_count(self) -> int:
        with self._lock:
            return len(self._active_hwnds)

    def show(
        self,
        px: int,
        py: int,
        width: int,
        height: int,
        label: str = "",
        color: str = "#FF3B30",
        duration_ms: int = 2500,
        replace: bool = True,
        exclude_from_capture: bool | None = None,
        wait: bool = False,
    ) -> bool:
        """Show a click-through highlight box (optionally replacing previous highlights)."""
        if sys.platform != "win32":
            return False
        if replace:
            self.clear()

        clean_label = (label or "").strip()
        box_w = max(24, int(width))
        box_h = max(24, int(height))
        label_h = 28 if clean_label else 0
        pill_w = min(560, max(96, len(clean_label) * 8 + 24)) if label_h else 0

        vx, vy, vw, vh = get_virtual_desktop_bounds()
        place_below = label_h > 0 and (int(py) - 4 - label_h < vy)

        win_x = max(vx, int(px) - 4)
        if place_below:
            win_y = int(py) - 4
            box_top = 2
            label_top = box_h + 8
        else:
            win_y = int(py) - 4 - label_h
            box_top = label_h + 2
            label_top = 0

        win_w = max(box_w + 8, pill_w)
        if win_x + win_w > vx + vw:
            win_x = max(vx, vx + vw - win_w)
        win_h = box_h + 8 + label_h
        if win_y + win_h > vy + vh:
            win_y = max(vy, vy + vh - win_h)

        colorref = hex_to_colorref(color)
        dur = max(200, min(30000, int(duration_ms)))
        ready = threading.Event()

        def _run() -> None:
            user32, gdi32, kernel32 = make_gdi_dlls()
            font = create_segoe_ui_font(gdi32)
            tracked_hwnd: list[int] = []

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_PAINT:
                    ps = PAINTSTRUCT()
                    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                    try:
                        bg_brush = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                        user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, win_w, win_h)), bg_brush)
                        gdi32.DeleteObject(bg_brush)

                        pen = gdi32.CreatePen(PS_SOLID, 4, colorref)
                        old_pen = gdi32.SelectObject(hdc, pen)
                        old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                        gdi32.Rectangle(hdc, 2, box_top, box_w + 6, box_top + box_h + 4)
                        gdi32.SelectObject(hdc, old_brush)
                        gdi32.SelectObject(hdc, old_pen)
                        gdi32.DeleteObject(pen)

                        if label_h > 0:
                            pw = min(win_w, pill_w)
                            pill_rc = wintypes.RECT(0, label_top, pw, label_top + label_h - 2)
                            pill_brush = gdi32.CreateSolidBrush(colorref)
                            user32.FillRect(hdc, ctypes.byref(pill_rc), pill_brush)
                            gdi32.DeleteObject(pill_brush)
                            old_font = gdi32.SelectObject(hdc, font) if font else None
                            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                            gdi32.SetTextColor(hdc, 0x00FFFFFF)
                            user32.DrawTextW(
                                hdc, clean_label, len(clean_label), ctypes.byref(pill_rc),
                                DT_SINGLELINE | DT_CENTER | DT_VCENTER,
                            )
                            if old_font:
                                gdi32.SelectObject(hdc, old_font)
                    finally:
                        user32.EndPaint(hwnd, ctypes.byref(ps))
                    return 0
                if msg in (WM_TIMER, WM_CLOSE):
                    user32.KillTimer(hwnd, 1)
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

            def _on_created(hwnd_int: int) -> bool:
                tracked_hwnd.append(hwnd_int)
                with self._lock:
                    self._active_hwnds.add(hwnd_int)
                return True

            def _on_cleanup() -> None:
                if tracked_hwnd:
                    with self._lock:
                        self._active_hwnds.discard(tracked_hwnd[0])
                if font:
                    gdi32.DeleteObject(font)

            created = run_layered_overlay_window(
                user32,
                kernel32,
                class_name=f"WinComputerUseHighlight_{threading.get_ident()}",
                title="WinComputerUseHighlight",
                rect=(win_x, win_y, win_w, win_h),
                wnd_proc=_wnd_proc,
                timer_ms=dur,
                exclude_from_capture=exclude_from_capture,
                initial_rects=((win_x, win_y, win_x + win_w, win_y + win_h),),
                on_created=_on_created,
                on_ready=ready.set,
                on_cleanup=_on_cleanup,
            )
            if not created:
                logger.warning("Failed to create highlight overlay window")
                ready.set()

        t = threading.Thread(target=_run, daemon=True, name="wcu-highlight")
        t.start()
        if wait:
            t.join(timeout=(dur / 1000.0) + 2.0)
        else:
            ready.wait(timeout=0.4)
        return True


def show_click_pulse(
    px: int,
    py: int,
    button: str = "left",
    duration_ms: int = 280,
    exclude_from_capture: bool | None = None,
) -> bool:
    """Show a brief click-through concentric ring pulse at `(px, py)` (follows capture policy)."""
    if sys.platform != "win32":
        return False
    color_map = {"left": "#F97316", "right": "#0EA5E9", "middle": "#10B981"}
    colorref = hex_to_colorref(color_map.get(button.lower(), "#F97316"))
    size = 56
    half = size // 2
    win_x = int(px) - half
    win_y = int(py) - half
    dur = max(120, min(1500, int(duration_ms)))

    def _run() -> None:
        user32, gdi32, kernel32 = make_gdi_dlls()

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                try:
                    bg = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, size, size)), bg)
                    gdi32.DeleteObject(bg)
                    pen = gdi32.CreatePen(PS_SOLID, 4, colorref)
                    old_pen = gdi32.SelectObject(hdc, pen)
                    old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                    gdi32.Ellipse(hdc, 6, 6, size - 6, size - 6)
                    gdi32.SelectObject(hdc, old_brush)
                    gdi32.SelectObject(hdc, old_pen)
                    gdi32.DeleteObject(pen)
                finally:
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg in (WM_TIMER, WM_CLOSE):
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        run_layered_overlay_window(
            user32,
            kernel32,
            class_name=f"WinComputerUseClickPulse_{threading.get_ident()}",
            title="WinComputerUseClickPulse",
            rect=(win_x, win_y, size, size),
            wnd_proc=_wnd_proc,
            timer_ms=dur,
            exclude_from_capture=exclude_from_capture,
            initial_rects=((win_x, win_y, win_x + size, win_y + size),),
        )

    threading.Thread(target=_run, daemon=True, name="wcu-click-pulse").start()
    return True


_DEFAULT_HIGHLIGHTS = HighlightManager()


def show_highlight(
    px: int,
    py: int,
    width: int,
    height: int,
    label: str = "",
    color: str = "#FF3B30",
    duration_ms: int = 2500,
    wait: bool = False,
    replace: bool = True,
    exclude_from_capture: bool | None = None,
) -> bool:
    """Convenience wrapper around the default `HighlightManager`."""
    return _DEFAULT_HIGHLIGHTS.show(
        px=px,
        py=py,
        width=width,
        height=height,
        label=label,
        color=color,
        duration_ms=duration_ms,
        replace=replace,
        exclude_from_capture=exclude_from_capture,
        wait=wait,
    )
