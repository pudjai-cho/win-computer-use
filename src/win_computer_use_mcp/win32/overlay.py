"""Managed click-through Win32 highlight boxes (Segoe UI, edge-clamped) and click pulse rings."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import threading

from .dpi import get_virtual_desktop_bounds

logger = logging.getLogger(__name__)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_COLORKEY = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

WM_CLOSE = 0x0010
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
FW_SEMIBOLD = 600
DEFAULT_CHARSET = 1
CLEARTYPE_QUALITY = 5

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


def _configure_win32_apis(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
) -> None:
    lres_t = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = lres_t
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
    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.UpdateWindow.restype = wintypes.BOOL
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
    user32.DispatchMessageW.restype = lres_t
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


def _post_close(hwnd: int) -> None:
    if hwnd and sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW.argtypes = [
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            ]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
        except Exception:
            pass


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
            _post_close(hwnd)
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
        exclude_from_capture: bool = True,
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
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            _configure_win32_apis(user32, gdi32, kernel32)

            hinst = kernel32.GetModuleHandleW(None)
            class_name = f"WinComputerUseHighlight_{threading.get_ident()}"
            font = gdi32.CreateFontW(
                -13, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, DEFAULT_CHARSET,
                0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI",
            )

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
                if msg == WM_TIMER or msg == WM_CLOSE:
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
                ex_style, class_name, "WinComputerUseHighlight", WS_POPUP | WS_VISIBLE,
                win_x, win_y, win_w, win_h, None, None, hinst, None,
            )
            if not hwnd:
                logger.warning("Failed to create highlight overlay window")
                if font:
                    gdi32.DeleteObject(font)
                ready.set()
                return

            hwnd_int = int(hwnd)
            with self._lock:
                self._active_hwnds.add(hwnd_int)
            try:
                user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY_MAGENTA, 0, LWA_COLORKEY)
                if exclude_from_capture:
                    user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
                user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                user32.UpdateWindow(hwnd)
                user32.SetTimer(hwnd, 1, dur, None)
                ready.set()
                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                with self._lock:
                    self._active_hwnds.discard(hwnd_int)
                if font:
                    gdi32.DeleteObject(font)
                try:
                    user32.UnregisterClassW(class_name, hinst)
                except Exception:
                    pass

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
) -> bool:
    """Show a brief click-through concentric ring pulse at `(px, py)` (excluded from capture)."""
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
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _configure_win32_apis(user32, gdi32, kernel32)

        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"WinComputerUseClickPulse_{threading.get_ident()}"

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
            if msg == WM_TIMER or msg == WM_CLOSE:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        cb = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = cb
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        ex_style = (
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        hwnd = user32.CreateWindowExW(
            ex_style, class_name, "WinComputerUseClickPulse", WS_POPUP | WS_VISIBLE,
            win_x, win_y, size, size, None, None, hinst, None,
        )
        if not hwnd:
            return
        try:
            user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY_MAGENTA, 0, LWA_COLORKEY)
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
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
    exclude_from_capture: bool = True,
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
