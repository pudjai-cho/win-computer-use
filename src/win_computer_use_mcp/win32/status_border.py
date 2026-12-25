"""Always-on click-through screen border and compact status pill with live mic meter."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import sys
import threading
from typing import Any

from ..config import ComputerUseConfig
from ..state import SessionState
from .dpi import get_virtual_desktop_bounds, list_monitors
from .overlay import (
    CLEARTYPE_QUALITY,
    COLOR_KEY_MAGENTA,
    DEFAULT_CHARSET,
    DT_CENTER,
    DT_SINGLELINE,
    DT_VCENTER,
    FW_SEMIBOLD,
    LWA_COLORKEY,
    PAINTSTRUCT,
    SW_SHOWNOACTIVATE,
    TRANSPARENT_BK,
    WDA_EXCLUDEFROMCAPTURE,
    WM_CLOSE,
    WM_DESTROY,
    WM_PAINT,
    WM_TIMER,
    WNDCLASSW,
    WNDPROC,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    WS_VISIBLE,
    hex_to_colorref,
)

logger = logging.getLogger(__name__)

WM_QUIT = 0x0012
WM_APP_UPDATE = 0x8001
SW_HIDE = 0


def _make_user32() -> ctypes.WinDLL:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    return user32


def _format_mmss(elapsed_sec: float) -> str:
    total = max(0, int(elapsed_sec))
    return f"{total // 60}:{total % 60:02d}"


def _format_mic_meter(level: float, elapsed_sec: float, had_signal: bool) -> str:
    if elapsed_sec >= 2.0 and not had_signal:
        return "NO MIC"
    filled = max(0, min(4, int(round(max(0.0, min(1.0, level)) * 4.0))))
    return "▮" * filled + "▯" * (4 - filled)


@dataclass(frozen=True)
class BorderAppearance:
    mode: str
    color_hex: str
    border_px: int
    label: str


def resolve_border_appearance(
    visual_status: dict[str, Any],
    key_audio: str = "F8",
    key_video: str = "F9",
    key_pause: str = "F10",
) -> BorderAppearance:
    """Map current visual status to screen border color, thickness, and pill label."""
    mode = str(visual_status.get("mode") or "ready")
    detail = str(visual_status.get("detail") or "").strip()
    guide_only = bool(visual_status.get("guide_only", False))
    ka, kv, kp = key_audio.upper(), key_video.upper(), key_pause.upper()

    if mode == "inactive":
        return BorderAppearance("inactive", "#22C55E", 0, "")
    if mode in ("recording_audio", "recording_video"):
        elapsed = float(visual_status.get("recording_elapsed_sec") or 0.0)
        level = float(visual_status.get("recording_audio_level") or 0.0)
        had_signal = bool(visual_status.get("recording_had_signal", False))
        meter = _format_mic_meter(level, elapsed, had_signal)
        timer = _format_mmss(elapsed)
        if mode == "recording_audio":
            return BorderAppearance(mode, "#3B82F6", 7, f"REC {ka} · AUDIO {timer} {meter}")
        return BorderAppearance(mode, "#0EA5E9", 7, f"REC {kv} · VIDEO {timer} {meter}")
    if mode == "encoding":
        return BorderAppearance(mode, "#2563EB", 6, "SAVING CLIP...")
    if mode == "paused":
        return BorderAppearance(mode, "#EF4444", 7, f"PAUSED ({kp})")
    if mode == "listening":
        suffix = " · GUIDE ONLY" if guide_only else ""
        return BorderAppearance(mode, "#14B8A6" if guide_only else "#10B981", 5, f"LISTENING ({ka} / {kv}){suffix}")
    if mode == "stopped":
        return BorderAppearance(mode, "#22C55E", 5, f"STOPPED · READY ({ka} / {kv})")
    if mode == "working":
        label = f"WORKING · {detail}" if detail else "WORKING"
        if len(label) > 40:
            label = label[:37] + "..."
        return BorderAppearance(mode, "#F97316", 6, label)
    if guide_only:
        return BorderAppearance("ready", "#14B8A6", 4, "COMPUTER USE · GUIDE ONLY")
    return BorderAppearance("ready", "#22C55E", 4, "COMPUTER USE · READY")


class StatusBorderOverlay:
    """Single-window click-through screen border showing live session state and mic meter."""

    def __init__(self, state: SessionState, config: ComputerUseConfig) -> None:
        self.state = state
        self.config = config
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._started = False
        self._last_appearance: BorderAppearance | None = None
        self._startup_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._started and self._thread is not None and self._thread.is_alive()

    @property
    def startup_error(self) -> str | None:
        return self._startup_error

    def current_appearance(self) -> BorderAppearance:
        return resolve_border_appearance(
            self.state.visual_status(),
            key_audio=self.config.key_audio,
            key_video=self.config.key_video,
            key_pause=self.config.key_pause,
        )

    def start(self) -> bool:
        if sys.platform != "win32":
            self._startup_error = "Border overlay requires Windows"
            return False
        if self._started:
            return True
        self._ready.clear()
        self._stop_requested.clear()
        self._thread_id = 0
        self._startup_error = None
        self._thread = threading.Thread(
            target=self._ui_loop,
            daemon=True,
            name="wcu-status-border",
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)
        self._started = self._startup_error is None and self._hwnd != 0
        return self._started

    def notify_state_changed(self) -> None:
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                user32 = _make_user32()
                user32.PostMessageW(wintypes.HWND(hwnd), WM_APP_UPDATE, 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        if (
            not self._started
            and not self._hwnd
            and self._thread is None
            and not self._thread_id
        ):
            return
        self._stop_requested.set()
        self._started = False
        hwnd = self._hwnd
        thread = self._thread
        tid = self._thread_id
        if hwnd and sys.platform == "win32":
            try:
                user32 = _make_user32()
                user32.ShowWindow(wintypes.HWND(hwnd), SW_HIDE)
                user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        if thread is not None and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
            if thread.is_alive() and tid and sys.platform == "win32":
                try:
                    _make_user32().PostThreadMessageW(wintypes.DWORD(tid), WM_QUIT, 0, 0)
                except Exception:
                    pass
                thread.join(timeout=1.0)
        self._thread = None
        self._hwnd = 0
        self._thread_id = 0

    def _ui_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        lres_t = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self._thread_id = int(kernel32.GetCurrentThreadId())

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = lres_t
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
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
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF

        vx, vy, vw, vh = get_virtual_desktop_bounds()
        monitors = list_monitors()
        phys = monitors[1:] if len(monitors) > 1 else monitors
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"WinComputerUseStatusBorder_{threading.get_ident()}"
        font = gdi32.CreateFontW(
            -13, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, DEFAULT_CHARSET,
            0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI",
        )

        def _paint(hwnd: int) -> None:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            try:
                app = self.current_appearance()
                self._last_appearance = app
                colorref = hex_to_colorref(app.color_hex)

                bg = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, vw, vh)), bg)
                gdi32.DeleteObject(bg)

                edge = gdi32.CreateSolidBrush(colorref)
                b = max(2, app.border_px)
                for m in phys:
                    ml, mt = int(m["left"]) - vx, int(m["top"]) - vy
                    mw, mh = int(m["width"]), int(m["height"])
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + mw, mt + b)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt + mh - b, ml + mw, mt + mh)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + b, mt + mh)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml + mw - b, mt, ml + mw, mt + mh)), edge)

                pm = phys[0]
                pml, pmt, pmw = int(pm["left"]) - vx, int(pm["top"]) - vy, int(pm["width"])
                pill_w = max(172, min(420, len(app.label) * 8 + 30))
                pill_h = 24
                px1 = pml + (pmw - pill_w) // 2
                pill_rc = wintypes.RECT(px1, pmt, px1 + pill_w, pmt + pill_h)
                user32.FillRect(hdc, ctypes.byref(pill_rc), edge)
                gdi32.DeleteObject(edge)

                old_font = gdi32.SelectObject(hdc, font) if font else None
                gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                gdi32.SetTextColor(hdc, 0x00FFFFFF)
                user32.DrawTextW(
                    hdc, app.label, len(app.label), ctypes.byref(pill_rc),
                    DT_SINGLELINE | DT_CENTER | DT_VCENTER,
                )
                if old_font:
                    gdi32.SelectObject(hdc, old_font)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == WM_APP_UPDATE or msg == WM_TIMER:
                nxt = self.current_appearance()
                if nxt != self._last_appearance:
                    user32.InvalidateRect(hwnd, None, True)
                return 0
            if msg == WM_CLOSE:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wnd_cb = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = wnd_cb
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        ex_style = (
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        hwnd = user32.CreateWindowExW(
            ex_style, class_name, "WinComputerUseStatusBorder", WS_POPUP | WS_VISIBLE,
            vx, vy, vw, vh, None, None, hinst, None,
        )
        if not hwnd:
            self._startup_error = "Failed to create status border overlay window"
            logger.warning("%s", self._startup_error)
            if font:
                gdi32.DeleteObject(font)
            self._ready.set()
            return

        self._hwnd = int(hwnd)
        try:
            if self._stop_requested.is_set():
                user32.DestroyWindow(hwnd)
                self._ready.set()
                return
            user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY_MAGENTA, 0, LWA_COLORKEY)
            if self.config.border_exclude_capture:
                ok = user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
                if not ok:
                    logger.warning("SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) unsupported/failed")
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            user32.UpdateWindow(hwnd)
            user32.SetTimer(hwnd, 1, 250, None)
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            self._thread_id = 0
            if font:
                gdi32.DeleteObject(font)
            try:
                user32.UnregisterClassW(class_name, hinst)
            except Exception:
                pass
