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
from ._gdi_window import (
    COLOR_KEY_MAGENTA,
    DT_CALCRECT,
    DT_CENTER,
    DT_LEFT,
    DT_SINGLELINE,
    DT_VCENTER,
    PAINTSTRUCT,
    SRCCOPY,
    TRANSPARENT_BK,
    WM_CLOSE,
    WM_DESTROY,
    WM_PAINT,
    WM_TIMER,
    create_segoe_ui_font,
    hex_to_colorref,
    hide_and_close_window,
    make_gdi_dlls,
    post_thread_quit,
    post_window_message,
    run_layered_overlay_window,
)
from .dpi import get_virtual_desktop_bounds, list_monitors
from .meter_bar import draw_obs_meter_bar

logger = logging.getLogger(__name__)

WM_APP_UPDATE = 0x8001

_PILL_PAD_X = 12
_METER_GAP = 10
_METER_W = 88
_METER_H = 10
_PILL_H = 26
_MIN_PILL_W = 172


def _format_mmss(elapsed_sec: float) -> str:
    total = max(0, int(elapsed_sec))
    return f"{total // 60}:{total % 60:02d}"


_MODIFIER_DISPLAY: dict[str, str] = {
    "shift": "Shift",
    "lshift": "LShift",
    "rshift": "RShift",
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "lctrl": "LCtrl",
    "rctrl": "RCtrl",
    "alt": "Alt",
    "menu": "Alt",
    "lalt": "LAlt",
    "ralt": "RAlt",
    "win": "Win",
    "lwin": "Win",
    "rwin": "RWin",
}


def _format_hotkey_label(spec: str) -> str:
    """Format a hotkey spec for display (e.g. 'shift+f10' -> 'Shift+F10')."""
    tokens = [tok.strip() for tok in (spec or "").split("+") if tok.strip()]
    parts = [_MODIFIER_DISPLAY.get(tok.lower(), tok.upper()) for tok in tokens]
    return "+".join(parts)


@dataclass(frozen=True)
class BorderAppearance:
    mode: str
    color_hex: str
    border_px: int
    label: str
    mic_level: float | None = None
    mic_peak: float | None = None
    mic_no_signal: bool = False


@dataclass(frozen=True)
class _PillLayout:
    rect: wintypes.RECT
    width: int
    height: int
    text_w: int
    show_meter: bool


def resolve_border_appearance(
    visual_status: dict[str, Any],
    key_audio: str = "F8",
    key_video: str = "F9",
    key_pause: str = "F10",
    key_stop: str = "Shift+F10",
    key_exit: str = "Ctrl+Shift+F10",
) -> BorderAppearance:
    """Map current visual status to screen border color, thickness, pill label, and mic meter."""
    mode = str(visual_status.get("mode") or "ready")
    detail = str(visual_status.get("detail") or "").strip()
    guide_only = bool(visual_status.get("guide_only", False))
    ka = _format_hotkey_label(key_audio)
    kv = _format_hotkey_label(key_video)
    kp = _format_hotkey_label(key_pause)
    ks = _format_hotkey_label(key_stop)
    ke = _format_hotkey_label(key_exit)
    all_hints = f"{ka} Audio · {kv} Screen · {kp} Pause · {ks} Stop · {ke} Exit"
    working_hints = f"{kp} Pause · {ks} Stop · {ke} Exit"
    paused_hints = f"{kp} Resume · {ks} Stop · {ke} Exit"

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
        rec_key = ka if mode == "recording_audio" else kv
        rec_kind = "AUDIO" if mode == "recording_audio" else "SCREEN"
        rec_hints = f"{rec_key} Done · {ks} Cancel · {ke} Exit"
        prefix = f"REC {rec_kind} {timer}"
        label = (
            f"{prefix} · NO MIC · {rec_hints}"
            if no_mic
            else f"{prefix} · {rec_hints}"
        )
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
        return BorderAppearance(mode, "#2563EB", 6, f"SAVING CLIP... · {ks} Cancel · {ke} Exit")
    if mode == "paused":
        return BorderAppearance(mode, "#EF4444", 7, f"PAUSED · {paused_hints}")
    if mode == "listening":
        label = (
            f"LISTENING · GUIDE ONLY · {all_hints}"
            if guide_only
            else f"LISTENING · {all_hints}"
        )
        return BorderAppearance(mode, "#14B8A6" if guide_only else "#10B981", 5, label)
    if mode == "stopped":
        return BorderAppearance(mode, "#22C55E", 5, f"STOPPED · {all_hints}")
    if mode == "working":
        if guide_only:
            prefix = f"WORKING · GUIDE ONLY · {detail}" if detail else "WORKING · GUIDE ONLY"
        else:
            prefix = f"WORKING · {detail}" if detail else "WORKING"
        if len(prefix) > 40:
            prefix = prefix[:37] + "..."
        label = f"{prefix} · {working_hints}"
        return BorderAppearance(mode, "#F97316", 6, label)
    if guide_only:
        return BorderAppearance("ready", "#14B8A6", 4, f"GUIDE ONLY · {all_hints}")
    return BorderAppearance("ready", "#22C55E", 4, f"READY · {all_hints}")


def _compute_pill_layout(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    font: int,
    app: BorderAppearance,
    primary_mon: dict[str, Any],
    vx: int,
    vy: int,
) -> _PillLayout:
    pml = int(primary_mon["left"]) - vx
    pmt = int(primary_mon["top"]) - vy
    pmw = int(primary_mon["width"])
    calc_rc = wintypes.RECT(0, 0, 0, 0)
    old_font = gdi32.SelectObject(hdc, font) if font else None
    try:
        if app.label:
            user32.DrawTextW(
                hdc, app.label, len(app.label), ctypes.byref(calc_rc),
                DT_SINGLELINE | DT_CALCRECT,
            )
    finally:
        if old_font:
            gdi32.SelectObject(hdc, old_font)
    text_w = max(0, int(calc_rc.right - calc_rc.left))
    show_meter = app.mic_level is not None and not app.mic_no_signal
    content_w = text_w + (_METER_GAP + _METER_W if show_meter else 0)
    max_pill_w = max(_MIN_PILL_W, pmw - 24)
    pill_w = max(_MIN_PILL_W, min(max_pill_w, content_w + _PILL_PAD_X * 2))
    px1 = pml + (pmw - pill_w) // 2
    pill_rc = wintypes.RECT(px1, pmt, px1 + pill_w, pmt + _PILL_H)
    return _PillLayout(rect=pill_rc, width=pill_w, height=_PILL_H, text_w=text_w, show_meter=show_meter)


def _draw_pill_contents(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    target_dc: int,
    origin_x: int,
    origin_y: int,
    edge_brush: int,
    font: int,
    app: BorderAppearance,
    layout: _PillLayout,
) -> None:
    local_rc = wintypes.RECT(origin_x, origin_y, origin_x + layout.width, origin_y + layout.height)
    user32.FillRect(target_dc, ctypes.byref(local_rc), edge_brush)
    old_font = gdi32.SelectObject(target_dc, font) if font else None
    gdi32.SetBkMode(target_dc, TRANSPARENT_BK)
    gdi32.SetTextColor(target_dc, 0x00FFFFFF)
    if layout.show_meter and app.mic_level is not None:
        text_rc = wintypes.RECT(
            origin_x + _PILL_PAD_X,
            origin_y,
            origin_x + _PILL_PAD_X + layout.text_w,
            origin_y + layout.height,
        )
        user32.DrawTextW(
            target_dc, app.label, len(app.label), ctypes.byref(text_rc),
            DT_SINGLELINE | DT_LEFT | DT_VCENTER,
        )
        meter_x = origin_x + _PILL_PAD_X + layout.text_w + _METER_GAP
        meter_y = origin_y + (layout.height - _METER_H) // 2
        meter_peak = app.mic_level if app.mic_peak is None else app.mic_peak
        draw_obs_meter_bar(
            user32, gdi32, target_dc,
            meter_x, meter_y, _METER_W, _METER_H,
            app.mic_level, meter_peak,
        )
    else:
        user32.DrawTextW(
            target_dc, app.label, len(app.label), ctypes.byref(local_rc),
            DT_SINGLELINE | DT_CENTER | DT_VCENTER,
        )
    if old_font:
        gdi32.SelectObject(target_dc, old_font)


def _rect_eq(a: wintypes.RECT | None, b: wintypes.RECT) -> bool:
    return (
        a is not None
        and a.left == b.left
        and a.top == b.top
        and a.right == b.right
        and a.bottom == b.bottom
    )


def _paint_border_and_pill(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hwnd: int,
    font: int,
    app: BorderAppearance,
    phys: list[dict[str, Any]],
    bounds: tuple[int, int, int, int],
    last_pill_rect: wintypes.RECT | None,
) -> wintypes.RECT:
    vx, vy, vw, vh = bounds
    ps = PAINTSTRUCT()
    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
    try:
        colorref = hex_to_colorref(app.color_hex)
        layout = _compute_pill_layout(user32, gdi32, hdc, font, app, phys[0], vx, vy)
        pill_rc = layout.rect
        pill_only_paint = (
            _rect_eq(last_pill_rect, pill_rc)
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
            mem_bmp = gdi32.CreateCompatibleBitmap(hdc, layout.width, layout.height) if mem_dc else 0
            if mem_dc and mem_bmp:
                old_bmp = gdi32.SelectObject(mem_dc, mem_bmp)
                try:
                    _draw_pill_contents(user32, gdi32, mem_dc, 0, 0, edge, font, app, layout)
                    gdi32.BitBlt(hdc, pill_rc.left, pill_rc.top, layout.width, layout.height, mem_dc, 0, 0, SRCCOPY)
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
                _draw_pill_contents(user32, gdi32, hdc, pill_rc.left, pill_rc.top, edge, font, app, layout)
        finally:
            gdi32.DeleteObject(edge)
        return pill_rc
    finally:
        user32.EndPaint(hwnd, ctypes.byref(ps))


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
            key_stop=self.config.key_stop,
            key_exit=self.config.key_exit,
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
        post_window_message(self._hwnd, WM_APP_UPDATE)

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
        hide_and_close_window(hwnd)
        if thread is not None and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
            if thread.is_alive() and tid and sys.platform == "win32":
                try:
                    post_thread_quit(tid)
                except Exception:
                    pass
                thread.join(timeout=1.0)
        self._thread = None
        self._hwnd = 0
        self._thread_id = 0

    def _ui_loop(self) -> None:
        user32, gdi32, kernel32 = make_gdi_dlls()
        self._thread_id = int(kernel32.GetCurrentThreadId())

        bounds = get_virtual_desktop_bounds()
        monitors = list_monitors()
        phys = monitors[1:] if len(monitors) > 1 else monitors
        font = create_segoe_ui_font(gdi32)
        last_pill_rect: wintypes.RECT | None = None
        current_timer_ms = 250

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal last_pill_rect, current_timer_ms
            if msg == WM_PAINT:
                app = self.current_appearance()
                self._last_appearance = app
                last_pill_rect = _paint_border_and_pill(
                    user32, gdi32, hwnd, font, app, phys, bounds, last_pill_rect
                )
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

        def _on_created(hwnd_int: int) -> bool:
            self._hwnd = hwnd_int
            if self._stop_requested.is_set():
                return False
            return True

        def _on_cleanup() -> None:
            self._hwnd = 0
            self._thread_id = 0
            if font:
                gdi32.DeleteObject(font)

        created = run_layered_overlay_window(
            user32,
            kernel32,
            class_name=f"WinComputerUseStatusBorder_{threading.get_ident()}",
            title="WinComputerUseStatusBorder",
            rect=bounds,
            wnd_proc=_wnd_proc,
            timer_ms=250,
            exclude_from_capture=self.config.border_exclude_capture,
            warn_on_affinity_fail=True,
            on_created=_on_created,
            on_ready=self._ready.set,
            on_cleanup=_on_cleanup,
        )
        if not created and not self._stop_requested.is_set():
            self._startup_error = "Failed to create status border overlay window"
            logger.warning("%s", self._startup_error)
        self._ready.set()
