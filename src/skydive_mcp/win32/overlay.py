"""Transparent click-through Win32 highlight overlay for visual pointing."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import threading

logger = logging.getLogger(__name__)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_COLORKEY = 0x00000001

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_TIMER = 0x0113

PS_SOLID = 0
NULL_BRUSH = 5
TRANSPARENT_BK = 1
DT_SINGLELINE = 0x0020
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
SW_SHOWNOACTIVATE = 4

COLOR_KEY_MAGENTA = 0x00FF00FF

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


def hex_to_colorref(color: str) -> int:
    """Convert '#RRGGBB' to Win32 COLORREF (0x00BBGGRR)."""
    raw = color.strip().lstrip("#")
    if len(raw) != 6:
        return 0x00303BFF
    try:
        r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return 0x00303BFF
    ref = (b << 16) | (g << 8) | r
    return 0x00FE00FF if ref == COLOR_KEY_MAGENTA else ref


def show_highlight(
    px: int,
    py: int,
    width: int,
    height: int,
    label: str = "",
    color: str = "#FF3B30",
    duration_ms: int = 2500,
    wait: bool = False,
) -> bool:
    """Display a temporary click-through highlight box (and optional label) on screen."""
    if sys.platform != "win32":
        return False

    box_w = max(24, int(width))
    box_h = max(24, int(height))
    label_h = 28 if label.strip() else 0
    win_x = int(px) - 4
    win_y = int(py) - 4 - label_h
    win_w = max(box_w + 8, min(600, max(120, len(label) * 9 + 20) if label_h else 0))
    win_h = box_h + 8 + label_h
    colorref = hex_to_colorref(color)
    dur = max(200, min(30000, int(duration_ms)))

    def _run() -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = (
            ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
        )
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"SkydiveHighlight_{threading.get_ident()}"

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                try:
                    bg_brush = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                    full_rc = wintypes.RECT(0, 0, win_w, win_h)
                    user32.FillRect(hdc, ctypes.byref(full_rc), bg_brush)
                    gdi32.DeleteObject(bg_brush)

                    pen = gdi32.CreatePen(PS_SOLID, 4, colorref)
                    old_pen = gdi32.SelectObject(hdc, pen)
                    old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                    gdi32.Rectangle(hdc, 2, label_h + 2, box_w + 6, label_h + box_h + 6)
                    gdi32.SelectObject(hdc, old_brush)
                    gdi32.SelectObject(hdc, old_pen)
                    gdi32.DeleteObject(pen)

                    if label_h > 0:
                        pill_w = min(win_w, max(80, len(label) * 9 + 20))
                        pill_rc = wintypes.RECT(0, 0, pill_w, label_h - 2)
                        pill_brush = gdi32.CreateSolidBrush(colorref)
                        user32.FillRect(hdc, ctypes.byref(pill_rc), pill_brush)
                        gdi32.DeleteObject(pill_brush)
                        gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                        gdi32.SetTextColor(hdc, 0x00FFFFFF)
                        user32.DrawTextW(
                            hdc, label, len(label), ctypes.byref(pill_rc),
                            DT_SINGLELINE | DT_CENTER | DT_VCENTER,
                        )
                finally:
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_TIMER:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wnd_proc_cb = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = wnd_proc_cb
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        ex_style = (
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        hwnd = user32.CreateWindowExW(
            ex_style, class_name, "SkydiveHighlight", WS_POPUP | WS_VISIBLE,
            win_x, win_y, win_w, win_h, None, None, hinst, None,
        )
        if not hwnd:
            logger.warning("Failed to create highlight overlay window")
            return
        try:
            user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY_MAGENTA, 0, LWA_COLORKEY)
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            user32.UpdateWindow(hwnd)
            user32.SetTimer(hwnd, 1, dur, None)
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                user32.UnregisterClassW(class_name, hinst)
            except Exception:
                pass

    t = threading.Thread(target=_run, daemon=True, name="skydive-highlight")
    t.start()
    if wait:
        t.join(timeout=(dur / 1000.0) + 2.0)
    return True
