"""Shared Win32 layered-window constants, structs, GDI setup, and overlay runner."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
from collections.abc import Callable, Sequence
from ctypes import wintypes

from .overlay_capture import (
    ScreenRect,
    register_overlay,
    unregister_overlay,
)

logger = logging.getLogger(__name__)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
OVERLAY_EX_STYLE = (
    WS_EX_LAYERED
    | WS_EX_TRANSPARENT
    | WS_EX_TOPMOST
    | WS_EX_TOOLWINDOW
    | WS_EX_NOACTIVATE
)
LWA_COLORKEY = 0x00000001

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_QUIT = 0x0012
WM_DISPLAYCHANGE = 0x007E
WM_TIMER = 0x0113

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

PS_SOLID = 0
NULL_BRUSH = 5
TRANSPARENT_BK = 1
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_RIGHT = 0x0002
DT_VCENTER = 0x0004
DT_WORDBREAK = 0x00000010
DT_SINGLELINE = 0x0020
DT_CALCRECT = 0x0400
DT_NOPREFIX = 0x00000800
DT_END_ELLIPSIS = 0x00008000
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
FW_NORMAL = 400
FW_SEMIBOLD = 600
FW_BOLD = 700
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5
SRCCOPY = 0x00CC0020

COLOR_KEY_MAGENTA = 0x00FF00FF

_LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

WNDPROC = ctypes.WINFUNCTYPE(
    _LRESULT,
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


def make_gdi_dlls() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    """Return isolated user32/gdi32/kernel32 WinDLL handles with typed signatures."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = _LRESULT
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.UpdateWindow.restype = wintypes.BOOL
    user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
    user32.InvalidateRect.restype = wintypes.BOOL
    user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.BeginPaint.restype = wintypes.HDC
    user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.EndPaint.restype = wintypes.BOOL
    user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.FillRect.restype = ctypes.c_int
    user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
    user32.DrawTextW.restype = ctypes.c_int
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = _LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]

    gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    gdi32.CreatePen.restype = wintypes.HPEN
    gdi32.GetStockObject.argtypes = [ctypes.c_int]
    gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.Rectangle.restype = wintypes.BOOL
    gdi32.Ellipse.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.Ellipse.restype = wintypes.BOOL
    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBkMode.restype = ctypes.c_int
    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetTextColor.restype = wintypes.COLORREF
    gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetBkColor.restype = wintypes.COLORREF
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL

    return user32, gdi32, kernel32


def _make_msg_user32() -> ctypes.WinDLL:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    return user32


def post_window_message(hwnd: int, msg: int, wparam: int = 0, lparam: int = 0) -> None:
    if hwnd and sys.platform == "win32":
        with contextlib.suppress(Exception):
            _make_msg_user32().PostMessageW(wintypes.HWND(hwnd), msg, wparam, lparam)


def hide_and_close_window(hwnd: int) -> None:
    if hwnd and sys.platform == "win32":
        try:
            user32 = _make_msg_user32()
            user32.ShowWindow(wintypes.HWND(hwnd), SW_HIDE)
            user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
        except Exception:
            pass


def post_thread_quit(thread_id: int) -> None:
    if thread_id and sys.platform == "win32":
        _make_msg_user32().PostThreadMessageW(wintypes.DWORD(thread_id), WM_QUIT, 0, 0)


def ensure_window_topmost(
    user32: ctypes.WinDLL,
    hwnd: int,
    *,
    rect: tuple[int, int, int, int] | None = None,
) -> None:
    """Re-assert HWND_TOPMOST without activating, optionally updating window bounds."""
    if not hwnd:
        return
    flags = SWP_NOACTIVATE if rect is not None else (SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    x, y, w, h = rect if rect is not None else (0, 0, 0, 0)
    with contextlib.suppress(Exception):
        user32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(HWND_TOPMOST),
            x,
            y,
            w,
            h,
            flags,
        )


def create_segoe_ui_font(
    gdi32: ctypes.WinDLL,
    height: int = -13,
    weight: int = FW_SEMIBOLD,
    *,
    strikeout: bool = False,
) -> int:
    return gdi32.CreateFontW(
        height, 0, 0, 0, weight, 0, 0, 1 if strikeout else 0, DEFAULT_CHARSET,
        0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI",
    )


def run_layered_overlay_window(
    user32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
    *,
    class_name: str,
    title: str,
    rect: tuple[int, int, int, int],
    wnd_proc: Callable[[int, int, int, int], int],
    timer_ms: int,
    exclude_from_capture: bool | None = None,
    initial_rects: Sequence[ScreenRect] = (),
    warn_on_affinity_fail: bool = False,
    on_created: Callable[[int], bool] | None = None,
    on_ready: Callable[[], None] | None = None,
    on_cleanup: Callable[[], None] | None = None,
) -> bool:
    """Register, show, pump messages for, and tear down a click-through color-keyed overlay."""
    hinst = kernel32.GetModuleHandleW(None)
    wnd_cb = WNDPROC(wnd_proc)
    wc = WNDCLASSW()
    wc.lpfnWndProc = wnd_cb
    wc.hInstance = hinst
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    x, y, w, h = rect
    hwnd = user32.CreateWindowExW(
        OVERLAY_EX_STYLE,
        class_name,
        title,
        WS_POPUP,
        x, y, w, h,
        None, None, hinst, None,
    )
    if not hwnd:
        if on_cleanup is not None:
            on_cleanup()
        with contextlib.suppress(Exception):
            user32.UnregisterClassW(class_name, hinst)
        return False

    hwnd_int = int(hwnd)
    try:
        if on_created is not None and not on_created(hwnd_int):
            user32.DestroyWindow(hwnd)
            return False
        user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY_MAGENTA, 0, LWA_COLORKEY)
        register_overlay(
            hwnd_int,
            base_exclude=exclude_from_capture,
            rects=initial_rects,
            warn_on_fail=warn_on_affinity_fail,
        )
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        user32.UpdateWindow(hwnd)
        user32.SetTimer(hwnd, 1, timer_ms, None)
        if on_ready is not None:
            on_ready()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        return True
    finally:
        unregister_overlay(hwnd_int)
        if on_cleanup is not None:
            on_cleanup()
        with contextlib.suppress(Exception):
            user32.UnregisterClassW(class_name, hinst)
