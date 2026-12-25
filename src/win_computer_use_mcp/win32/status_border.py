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
from .meter_bar import draw_obs_meter_bar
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
DT_LEFT = 0x0000
DT_CALCRECT = 0x0400
SRCCOPY = 0x00CC0020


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


@dataclass(frozen=True)
class BorderAppearance:
    mode: str
    color_hex: str
    border_px: int
    label: str
    mic_level: float | None = None
    mic_peak: float | None = None
    mic_no_signal: bool = False


def resolve_border_appearance(
    visual_status: dict[str, Any],
    key_audio: str = "F8",
    key_video: str = "F9",
    key_pause: str = "F10",
) -> BorderAppearance:
    """Map current visual status to screen border color, thickness, pill label, and mic meter."""
    mode = str(visual_status.get("mode") or "ready")
    detail = str(visual_status.get("detail") or "").strip()
    guide_only = bool(visual_status.get("guide_only", False))
    ka, kv, kp = key_audio.upper(), key_video.upper(), key_pause.upper()
    hints = f"{ka} Audio · {kv} Screen"

    if mode == "inactive":
        return BorderAppearance("inactive", "#22C55E", 0, "")
    if mode in ("recording_audio", "recording_video"):
        elapsed = float(visual_status.get("recording_elapsed_sec") or 0.0)
        level = max(0.0, min(1.0, float(visual_status.get("recording_audio_level") or 0.0)))
        raw_peak = visual_status.get("recording_audio_peak")
        peak = level if raw_peak is None else max(level, min(1.0, float(raw_peak)))
        had_signal = bool(visual_status.get("recording_had_signal", False))
        no_mic = elapsed >= 2.0 and not had_signal
        timer = _format_mmss(elapsed)
        prefix = (
            f"REC {ka} · AUDIO {timer}"
            if mode == "recording_audio"
            else f"REC {kv} · SCREEN {timer}"
        )
        label = f"{prefix} · NO MIC" if no_mic else prefix
        color = "#3B82F6" if mode == "recording_audio" else "#0EA5E9"
        return BorderAppearance(
            mode,
            color,
            7,
            label,
            mic_level=0.0 if no_mic else level,
            mic_peak=0.0 if no_mic else peak,
            mic_no_signal=no_mic,
        )
    if mode == "encoding":
        return BorderAppearance(mode, "#2563EB", 6, "SAVING CLIP...")
    if mode == "paused":
        return BorderAppearance(mode, "#EF4444", 7, f"PAUSED ({kp})")
    if mode == "listening":
        label = (
            f"LISTENING · GUIDE ONLY · {hints}"
            if guide_only
            else f"LISTENING · {hints}"
        )
        return BorderAppearance(mode, "#14B8A6" if guide_only else "#10B981", 5, label)
    if mode == "stopped":
        return BorderAppearance(mode, "#22C55E", 5, f"STOPPED · {hints}")
    if mode == "working":
        if guide_only:
            label = f"WORKING · GUIDE ONLY · {detail}" if detail else "WORKING · GUIDE ONLY"
        else:
            label = f"WORKING · {detail}" if detail else "WORKING"
        if len(label) > 40:
            label = label[:37] + "..."
        return BorderAppearance(mode, "#F97316", 6, label)
    if guide_only:
        return BorderAppearance("ready", "#14B8A6", 4, f"GUIDE ONLY · {hints}")
    return BorderAppearance("ready", "#22C55E", 4, f"READY · {hints}")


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

        vx, vy, vw, vh = get_virtual_desktop_bounds()
        monitors = list_monitors()
        phys = monitors[1:] if len(monitors) > 1 else monitors
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"WinComputerUseStatusBorder_{threading.get_ident()}"
        font = gdi32.CreateFontW(
            -13, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, DEFAULT_CHARSET,
            0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI",
        )
        last_pill_rect: wintypes.RECT | None = None
        current_timer_ms = 250

        def _draw_pill_contents(
            target_dc: int,
            origin_x: int,
            origin_y: int,
            pill_w: int,
            pill_h: int,
            edge_brush: int,
            app: BorderAppearance,
            text_w: int,
            show_meter: bool,
            pad_x: int,
            meter_gap: int,
            meter_w: int,
            meter_h: int,
        ) -> None:
            local_rc = wintypes.RECT(origin_x, origin_y, origin_x + pill_w, origin_y + pill_h)
            user32.FillRect(target_dc, ctypes.byref(local_rc), edge_brush)
            old_font = gdi32.SelectObject(target_dc, font) if font else None
            gdi32.SetBkMode(target_dc, TRANSPARENT_BK)
            gdi32.SetTextColor(target_dc, 0x00FFFFFF)
            if show_meter and app.mic_level is not None:
                text_rc = wintypes.RECT(
                    origin_x + pad_x,
                    origin_y,
                    origin_x + pad_x + text_w,
                    origin_y + pill_h,
                )
                user32.DrawTextW(
                    target_dc, app.label, len(app.label), ctypes.byref(text_rc),
                    DT_SINGLELINE | DT_LEFT | DT_VCENTER,
                )
                meter_x = origin_x + pad_x + text_w + meter_gap
                meter_y = origin_y + (pill_h - meter_h) // 2
                meter_peak = app.mic_level if app.mic_peak is None else app.mic_peak
                draw_obs_meter_bar(
                    user32,
                    gdi32,
                    target_dc,
                    meter_x,
                    meter_y,
                    meter_w,
                    meter_h,
                    app.mic_level,
                    meter_peak,
                )
            else:
                user32.DrawTextW(
                    target_dc, app.label, len(app.label), ctypes.byref(local_rc),
                    DT_SINGLELINE | DT_CENTER | DT_VCENTER,
                )
            if old_font:
                gdi32.SelectObject(target_dc, old_font)

        def _paint(hwnd: int) -> None:
            nonlocal last_pill_rect
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            try:
                app = self.current_appearance()
                self._last_appearance = app
                colorref = hex_to_colorref(app.color_hex)

                pm = phys[0]
                pml, pmt, pmw = int(pm["left"]) - vx, int(pm["top"]) - vy, int(pm["width"])
                calc_rc = wintypes.RECT(0, 0, 0, 0)
                old_calc_font = gdi32.SelectObject(hdc, font) if font else None
                try:
                    if app.label:
                        user32.DrawTextW(
                            hdc, app.label, len(app.label), ctypes.byref(calc_rc),
                            DT_SINGLELINE | DT_CALCRECT,
                        )
                finally:
                    if old_calc_font:
                        gdi32.SelectObject(hdc, old_calc_font)
                text_w = max(0, int(calc_rc.right - calc_rc.left))
                show_meter = app.mic_level is not None and not app.mic_no_signal
                pad_x, meter_gap, meter_w, meter_h, pill_h = 12, 10, 88, 10, 26
                content_w = text_w + (meter_gap + meter_w if show_meter else 0)
                max_pill_w = max(172, pmw - 24)
                pill_w = max(172, min(max_pill_w, content_w + pad_x * 2))
                px1 = pml + (pmw - pill_w) // 2
                py1 = pmt
                pill_rc = wintypes.RECT(px1, py1, px1 + pill_w, py1 + pill_h)

                same_pill_bounds = (
                    last_pill_rect is not None
                    and last_pill_rect.left == pill_rc.left
                    and last_pill_rect.top == pill_rc.top
                    and last_pill_rect.right == pill_rc.right
                    and last_pill_rect.bottom == pill_rc.bottom
                )
                pill_only_paint = (
                    same_pill_bounds
                    and ps.rcPaint.left >= pill_rc.left
                    and ps.rcPaint.top >= pill_rc.top
                    and ps.rcPaint.right <= pill_rc.right
                    and ps.rcPaint.bottom <= pill_rc.bottom
                )

                edge = gdi32.CreateSolidBrush(colorref)
                try:
                    if not pill_only_paint:
                        bg = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                        try:
                            user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, vw, vh)), bg)
                        finally:
                            gdi32.DeleteObject(bg)

                        b = max(2, app.border_px)
                        for m in phys:
                            ml, mt = int(m["left"]) - vx, int(m["top"]) - vy
                            mw, mh = int(m["width"]), int(m["height"])
                            user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + mw, mt + b)), edge)
                            user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt + mh - b, ml + mw, mt + mh)), edge)
                            user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + b, mt + mh)), edge)
                            user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml + mw - b, mt, ml + mw, mt + mh)), edge)

                    mem_dc = gdi32.CreateCompatibleDC(hdc)
                    mem_bmp = gdi32.CreateCompatibleBitmap(hdc, pill_w, pill_h) if mem_dc else 0
                    if mem_dc and mem_bmp:
                        old_bmp = gdi32.SelectObject(mem_dc, mem_bmp)
                        try:
                            _draw_pill_contents(
                                mem_dc, 0, 0, pill_w, pill_h, edge, app,
                                text_w, show_meter, pad_x, meter_gap, meter_w, meter_h,
                            )
                            gdi32.BitBlt(hdc, px1, py1, pill_w, pill_h, mem_dc, 0, 0, SRCCOPY)
                        finally:
                            if old_bmp:
                                gdi32.SelectObject(mem_dc, old_bmp)
                            gdi32.DeleteObject(mem_bmp)
                            gdi32.DeleteDC(mem_dc)
                    else:
                        if mem_dc:
                            gdi32.DeleteDC(mem_dc)
                        if mem_bmp:
                            gdi32.DeleteObject(mem_bmp)
                        _draw_pill_contents(
                            hdc, px1, py1, pill_w, pill_h, edge, app,
                            text_w, show_meter, pad_x, meter_gap, meter_w, meter_h,
                        )
                finally:
                    gdi32.DeleteObject(edge)

                last_pill_rect = pill_rc
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal current_timer_ms
            if msg == WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == WM_APP_UPDATE or msg == WM_TIMER:
                nxt = self.current_appearance()
                desired_ms = 50 if nxt.mode in ("recording_audio", "recording_video") else 250
                if desired_ms != current_timer_ms:
                    user32.SetTimer(hwnd, 1, desired_ms, None)
                    current_timer_ms = desired_ms
                if nxt != self._last_appearance:
                    prev = self._last_appearance
                    meter_only = (
                        prev is not None
                        and last_pill_rect is not None
                        and prev.mode == nxt.mode
                        and prev.color_hex == nxt.color_hex
                        and prev.border_px == nxt.border_px
                        and prev.label == nxt.label
                        and prev.mic_no_signal == nxt.mic_no_signal
                    )
                    if meter_only and last_pill_rect is not None:
                        user32.InvalidateRect(hwnd, ctypes.byref(last_pill_rect), False)
                    else:
                        user32.InvalidateRect(hwnd, None, False)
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
