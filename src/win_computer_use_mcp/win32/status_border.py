"""Always-on click-through screen border and compact status pill with live mic meter."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from functools import partial
from typing import Any

from ..config import ComputerUseConfig
from ..state import SessionState
from ._gdi_window import (
    COLOR_KEY_MAGENTA,
    DT_CALCRECT,
    DT_CENTER,
    DT_END_ELLIPSIS,
    DT_LEFT,
    DT_SINGLELINE,
    DT_VCENTER,
    FW_BOLD,
    FW_NORMAL,
    FW_SEMIBOLD,
    PAINTSTRUCT,
    SRCCOPY,
    TRANSPARENT_BK,
    WM_CLOSE,
    WM_DESTROY,
    WM_DISPLAYCHANGE,
    WM_PAINT,
    WM_TIMER,
    create_segoe_ui_font,
    ensure_window_topmost,
    hex_to_colorref,
    hide_and_close_window,
    make_gdi_dlls,
    post_thread_quit,
    post_window_message,
    run_layered_overlay_window,
)
from .border_appearance import (
    BorderAppearance,
    resolve_border_appearance,
)
from .dpi import (
    get_display_topology_key,
    get_monitor_work_area,
    get_virtual_desktop_bounds,
    list_monitors,
)
from .meter_bar import draw_obs_meter_bar
from .overlay_capture import (
    ScreenRect,
    set_default_exclude_from_capture,
    update_overlay_rects,
)
from .subtitle_bar import (
    SubtitleBarLayout,
    compute_subtitle_bar_layout,
    draw_subtitle_bar,
    max_subtitle_text_width,
    measure_subtitle_text,
)
from .task_card import TaskCardLayout, compute_task_card_layout, draw_task_card
from .tts_history_card import (
    TtsHistoryCardLayout,
    compute_tts_history_card_layout,
    draw_tts_history_card,
    history_card_width,
    max_history_text_width,
    measure_history_entry_height,
)

logger = logging.getLogger(__name__)

WM_APP_UPDATE = 0x8001

_METER_GAP = 10
_METER_W = 88
_METER_H = 10
_PILL_H = 28
_PILL_FRAME_PX = 2
_BADGE_PAD_X = 11
_HINTS_PAD_X = 12
_MIN_PILL_W = 172
_TRAY_BG_HEX = "#1E293B"
_HINTS_TEXT_HEX = "#F8FAFC"
_BADGE_TEXT_HEX = "#FFFFFF"


@dataclass(frozen=True)
class _PillLayout:
    rect: wintypes.RECT
    width: int
    height: int
    badge_w: int
    badge_text_w: int
    hints_text_w: int
    show_meter: bool


def _measure_text_w(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    font: int,
    text: str,
) -> int:
    if not text:
        return 0
    calc_rc = wintypes.RECT(0, 0, 0, 0)
    old_font = gdi32.SelectObject(hdc, font) if font else None
    try:
        user32.DrawTextW(
            hdc, text, len(text), ctypes.byref(calc_rc),
            DT_SINGLELINE | DT_CALCRECT,
        )
    finally:
        if old_font:
            gdi32.SelectObject(hdc, old_font)
    return max(0, int(calc_rc.right - calc_rc.left))


def _blit_offscreen(
    gdi32: ctypes.WinDLL,
    hdc: int,
    x: int,
    y: int,
    width: int,
    height: int,
    draw_fn: Callable[[int, int, int], None],
) -> None:
    if width <= 0 or height <= 0:
        draw_fn(hdc, x, y)
        return
    mem_dc = gdi32.CreateCompatibleDC(hdc)
    mem_bmp = gdi32.CreateCompatibleBitmap(hdc, width, height) if mem_dc else 0
    if mem_dc and mem_bmp:
        old_bmp = gdi32.SelectObject(mem_dc, mem_bmp)
        try:
            draw_fn(mem_dc, 0, 0)
            gdi32.BitBlt(hdc, x, y, width, height, mem_dc, 0, 0, SRCCOPY)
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
        draw_fn(hdc, x, y)


def _compute_pill_layout(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    badge_font: int,
    hint_font: int,
    app: BorderAppearance,
    mon: dict[str, Any],
    vx: int,
    vy: int,
    *,
    badge_text_w: int | None = None,
    hints_text_w: int | None = None,
) -> _PillLayout:
    ml = int(mon["left"]) - vx
    mt = int(mon["top"]) - vy
    mw = int(mon["width"])
    badge_text = app.badge or app.label
    hints_text = app.hints
    resolved_badge_w = (
        _measure_text_w(user32, gdi32, hdc, badge_font, badge_text)
        if badge_text_w is None
        else badge_text_w
    )
    resolved_hints_w = (
        _measure_text_w(user32, gdi32, hdc, hint_font, hints_text)
        if hints_text_w is None
        else hints_text_w
    )
    show_meter = app.mic_level is not None and not app.mic_no_signal
    badge_w = _PILL_FRAME_PX + _BADGE_PAD_X + resolved_badge_w + _BADGE_PAD_X
    has_tray = bool(hints_text or show_meter)
    tray_w = (
        _HINTS_PAD_X + resolved_hints_w + (_METER_GAP + _METER_W if show_meter else 0) + _HINTS_PAD_X
        if has_tray
        else 0
    )
    max_pill_w = max(_MIN_PILL_W, mw - 24)
    pill_w = max(_MIN_PILL_W, min(max_pill_w, badge_w + tray_w + _PILL_FRAME_PX))
    clamped_badge_w = min(badge_w, max(_PILL_FRAME_PX + 1, pill_w - _PILL_FRAME_PX))
    px1 = ml + (mw - pill_w) // 2
    pill_rc = wintypes.RECT(px1, mt, px1 + pill_w, mt + _PILL_H)
    return _PillLayout(
        rect=pill_rc,
        width=pill_w,
        height=_PILL_H,
        badge_w=clamped_badge_w,
        badge_text_w=resolved_badge_w,
        hints_text_w=resolved_hints_w,
        show_meter=show_meter,
    )


def _draw_pill_contents(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    target_dc: int,
    origin_x: int,
    origin_y: int,
    edge_brush: int,
    badge_font: int,
    hint_font: int,
    app: BorderAppearance,
    layout: _PillLayout,
) -> None:
    local_rc = wintypes.RECT(origin_x, origin_y, origin_x + layout.width, origin_y + layout.height)
    user32.FillRect(target_dc, ctypes.byref(local_rc), edge_brush)
    gdi32.SetBkMode(target_dc, TRANSPARENT_BK)

    inner_bottom = origin_y + layout.height - _PILL_FRAME_PX
    badge_right = origin_x + layout.badge_w
    tray_right = origin_x + layout.width - _PILL_FRAME_PX

    badge_brush = gdi32.CreateSolidBrush(hex_to_colorref(app.badge_bg_hex or app.color_hex))
    try:
        badge_rc = wintypes.RECT(origin_x + _PILL_FRAME_PX, origin_y, badge_right, inner_bottom)
        if badge_brush:
            user32.FillRect(target_dc, ctypes.byref(badge_rc), badge_brush)
        badge_text = app.badge or app.label
        old_font = gdi32.SelectObject(target_dc, badge_font) if badge_font else None
        try:
            gdi32.SetTextColor(target_dc, hex_to_colorref(_BADGE_TEXT_HEX))
            user32.DrawTextW(
                target_dc, badge_text, len(badge_text), ctypes.byref(badge_rc),
                DT_SINGLELINE | DT_CENTER | DT_VCENTER | DT_END_ELLIPSIS,
            )
        finally:
            if old_font:
                gdi32.SelectObject(target_dc, old_font)
    finally:
        if badge_brush:
            gdi32.DeleteObject(badge_brush)

    if tray_right > badge_right:
        tray_brush = gdi32.CreateSolidBrush(hex_to_colorref(_TRAY_BG_HEX))
        try:
            tray_rc = wintypes.RECT(badge_right, origin_y, tray_right, inner_bottom)
            if tray_brush:
                user32.FillRect(target_dc, ctypes.byref(tray_rc), tray_brush)
            text_left = badge_right + _HINTS_PAD_X
            if layout.show_meter and app.mic_level is not None:
                meter_x = tray_right - _HINTS_PAD_X - _METER_W
                text_right = max(text_left, meter_x - _METER_GAP)
            else:
                meter_x = 0
                text_right = max(text_left, tray_right - _HINTS_PAD_X)

            if app.hints and text_right > text_left:
                hints_rc = wintypes.RECT(text_left, origin_y, text_right, inner_bottom)
                old_font = gdi32.SelectObject(target_dc, hint_font) if hint_font else None
                try:
                    gdi32.SetTextColor(target_dc, hex_to_colorref(_HINTS_TEXT_HEX))
                    user32.DrawTextW(
                        target_dc, app.hints, len(app.hints), ctypes.byref(hints_rc),
                        DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_END_ELLIPSIS,
                    )
                finally:
                    if old_font:
                        gdi32.SelectObject(target_dc, old_font)

            if layout.show_meter and app.mic_level is not None:
                inner_h = max(1, inner_bottom - origin_y)
                meter_y = origin_y + (inner_h - _METER_H) // 2
                meter_peak = app.mic_level if app.mic_peak is None else app.mic_peak
                draw_obs_meter_bar(
                    user32, gdi32, target_dc,
                    meter_x, meter_y, _METER_W, _METER_H,
                    app.mic_level, meter_peak,
                )
        finally:
            if tray_brush:
                gdi32.DeleteObject(tray_brush)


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
    badge_font: int,
    hint_font: int,
    card_fonts: tuple[int, int, int, int],
    history_meta_font: int,
    subtitle_font: int,
    app: BorderAppearance,
    phys: list[dict[str, Any]],
    bounds: tuple[int, int, int, int],
    last_pill_rects: tuple[wintypes.RECT, ...] | None,
    *,
    allow_pill_only: bool = False,
) -> tuple[tuple[wintypes.RECT, ...], bool]:
    vx, vy, vw, vh = bounds
    ps = PAINTSTRUCT()
    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
    try:
        if not phys:
            return (), False
        colorref = hex_to_colorref(app.color_hex)
        badge_text = app.badge or app.label
        badge_text_w = _measure_text_w(user32, gdi32, hdc, badge_font, badge_text)
        hints_text_w = _measure_text_w(user32, gdi32, hdc, hint_font, app.hints)
        pill_layouts = tuple(
            _compute_pill_layout(
                user32,
                gdi32,
                hdc,
                badge_font,
                hint_font,
                app,
                m,
                vx,
                vy,
                badge_text_w=badge_text_w,
                hints_text_w=hints_text_w,
            )
            for m in phys
        )
        pill_rects = tuple(pl.rect for pl in pill_layouts)
        rects_match = (
            last_pill_rects is not None
            and len(last_pill_rects) == len(pill_rects)
            and all(_rect_eq(a, b) for a, b in zip(last_pill_rects, pill_rects, strict=True))
        )
        u_left = min(rc.left for rc in pill_rects)
        u_top = min(rc.top for rc in pill_rects)
        u_right = max(rc.right for rc in pill_rects)
        u_bottom = max(rc.bottom for rc in pill_rects)
        pill_only_paint = (
            allow_pill_only
            and rects_match
            and ps.rcPaint.left >= u_left
            and ps.rcPaint.top >= u_top
            and ps.rcPaint.right <= u_right
            and ps.rcPaint.bottom <= u_bottom
        )
        need_full_repaint = allow_pill_only and not pill_only_paint

        edge = gdi32.CreateSolidBrush(colorref)
        painted_rects: list[ScreenRect] = []
        try:
            if not pill_only_paint:
                bg = gdi32.CreateSolidBrush(COLOR_KEY_MAGENTA)
                try:
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, vw, vh)), bg)
                finally:
                    gdi32.DeleteObject(bg)

                b = max(2, app.border_px)
                for m in phys:
                    ml_s, mt_s = int(m["left"]), int(m["top"])
                    ml, mt = ml_s - vx, mt_s - vy
                    mw, mh = int(m["width"]), int(m["height"])
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + mw, mt + b)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt + mh - b, ml + mw, mt + mh)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml, mt, ml + b, mt + mh)), edge)
                    user32.FillRect(hdc, ctypes.byref(wintypes.RECT(ml + mw - b, mt, ml + mw, mt + mh)), edge)
                    painted_rects.extend(
                        (
                            (ml_s, mt_s, ml_s + mw, mt_s + b),
                            (ml_s, mt_s + mh - b, ml_s + mw, mt_s + mh),
                            (ml_s, mt_s, ml_s + b, mt_s + mh),
                            (ml_s + mw - b, mt_s, ml_s + mw, mt_s + mh),
                        )
                    )
                for pl in pill_layouts:
                    painted_rects.append(
                        (vx + pl.rect.left, vy + pl.rect.top, vx + pl.rect.right, vy + pl.rect.bottom)
                    )

            def _draw_pill(pl: _PillLayout, dc: int, ox: int, oy: int) -> None:
                _draw_pill_contents(
                    user32, gdi32, dc, ox, oy, edge, badge_font, hint_font, app, pl
                )

            for pl in pill_layouts:
                _blit_offscreen(
                    gdi32,
                    hdc,
                    pl.rect.left,
                    pl.rect.top,
                    pl.width,
                    pl.height,
                    partial(_draw_pill, pl),
                )

            if not pill_only_paint:
                if app.tasks:
                    card_header_font, card_active_font, card_normal_font, card_done_font = card_fonts
                    max_text_w = max(
                        (
                            _measure_text_w(user32, gdi32, hdc, card_active_font, t.title)
                            + (38 if t.subtasks else 0)
                            for t in app.tasks
                        ),
                        default=0,
                    )
                    for t in app.tasks:
                        if t.status in ("in_progress", "failed") and t.subtasks:
                            sub_max_w = max(
                                (
                                    _measure_text_w(user32, gdi32, hdc, card_active_font, s.title) + 16
                                    for s in t.subtasks
                                ),
                                default=0,
                            )
                            if sub_max_w > max_text_w:
                                max_text_w = sub_max_w

                    def _draw_task(cl: TaskCardLayout, dc: int, ox: int, oy: int) -> None:
                        draw_task_card(
                            user32,
                            gdi32,
                            dc,
                            ox,
                            oy,
                            cl,
                            header_font=card_header_font,
                            active_font=card_active_font,
                            normal_font=card_normal_font,
                            done_font=card_done_font,
                        )

                    for m in phys:
                        card_layout = compute_task_card_layout(
                            app.tasks,
                            accent_hex=app.color_hex,
                            primary_mon=m,
                            vx=vx,
                            vy=vy,
                            border_px=max(2, app.border_px),
                            max_text_px=max_text_w,
                        )
                        if card_layout is None:
                            continue
                        painted_rects.append(
                            (
                                vx + card_layout.x,
                                vy + card_layout.y,
                                vx + card_layout.x + card_layout.width,
                                vy + card_layout.y + card_layout.height,
                            )
                        )
                        _blit_offscreen(
                            gdi32,
                            hdc,
                            card_layout.x,
                            card_layout.y,
                            card_layout.width,
                            card_layout.height,
                            partial(_draw_task, card_layout),
                        )

                work_areas = (
                    [get_monitor_work_area(m) for m in phys]
                    if (app.tts_history_visible or app.subtitle)
                    else []
                )

                if app.tts_history_visible:
                    card_header_font, card_active_font, card_normal_font, _card_done_font = card_fonts
                    total_entries = len(app.tts_history)
                    hist_heights_cache: dict[int, list[int]] = {}

                    def _draw_hist(hl: TtsHistoryCardLayout, dc: int, ox: int, oy: int) -> None:
                        draw_tts_history_card(
                            user32,
                            gdi32,
                            dc,
                            ox,
                            oy,
                            hl,
                            header_font=card_header_font,
                            meta_font=history_meta_font,
                            latest_font=card_active_font,
                            body_font=card_normal_font,
                        )

                    for m, work_area in zip(phys, work_areas, strict=True):
                        hist_w = history_card_width(int(work_area["width"]))
                        hist_text_w = max_history_text_width(hist_w)
                        measured_heights = hist_heights_cache.get(hist_text_w)
                        if measured_heights is None:
                            measured_heights = [
                                measure_history_entry_height(
                                    user32,
                                    gdi32,
                                    hdc,
                                    card_active_font if idx == total_entries - 1 else card_normal_font,
                                    entry.text,
                                    hist_text_w,
                                )
                                for idx, entry in enumerate(app.tts_history)
                            ]
                            hist_heights_cache[hist_text_w] = measured_heights
                        hist_layout = compute_tts_history_card_layout(
                            app.tts_history,
                            tts_muted=app.tts_muted,
                            primary_mon=m,
                            work_area=work_area,
                            vx=vx,
                            vy=vy,
                            border_px=max(2, app.border_px),
                            key_mute=app.key_mute_label,
                            key_history=app.key_history_label,
                            measured_heights=measured_heights,
                        )
                        painted_rects.append(
                            (
                                vx + hist_layout.x,
                                vy + hist_layout.y,
                                vx + hist_layout.x + hist_layout.width,
                                vy + hist_layout.y + hist_layout.height,
                            )
                        )
                        _blit_offscreen(
                            gdi32,
                            hdc,
                            hist_layout.x,
                            hist_layout.y,
                            hist_layout.width,
                            hist_layout.height,
                            partial(_draw_hist, hist_layout),
                        )

                if app.subtitle:
                    sub_measure_cache: dict[int, tuple[int, int]] = {}

                    def _draw_sub(sl: SubtitleBarLayout, dc: int, ox: int, oy: int) -> None:
                        draw_subtitle_bar(
                            user32,
                            gdi32,
                            dc,
                            ox,
                            oy,
                            sl,
                            text_font=subtitle_font,
                        )

                    for m, work_area in zip(phys, work_areas, strict=True):
                        wrap_w = max_subtitle_text_width(int(work_area["width"]))
                        measured = sub_measure_cache.get(wrap_w)
                        if measured is None:
                            measured = measure_subtitle_text(
                                user32, gdi32, hdc, subtitle_font, app.subtitle, wrap_w
                            )
                            sub_measure_cache[wrap_w] = measured
                        text_w, text_h = measured
                        sub_layout = compute_subtitle_bar_layout(
                            app.subtitle,
                            speaking=app.subtitle_speaking,
                            primary_mon=m,
                            work_area=work_area,
                            vx=vx,
                            vy=vy,
                            border_px=max(2, app.border_px),
                            measured_text_w=text_w,
                            measured_text_h=text_h,
                        )
                        if sub_layout is None:
                            continue
                        painted_rects.append(
                            (
                                vx + sub_layout.x,
                                vy + sub_layout.y,
                                vx + sub_layout.x + sub_layout.width,
                                vy + sub_layout.y + sub_layout.height,
                            )
                        )
                        _blit_offscreen(
                            gdi32,
                            hdc,
                            sub_layout.x,
                            sub_layout.y,
                            sub_layout.width,
                            sub_layout.height,
                            partial(_draw_sub, sub_layout),
                        )
        finally:
            gdi32.DeleteObject(edge)
        if not pill_only_paint:
            update_overlay_rects(hwnd, painted_rects)
        return pill_rects, need_full_repaint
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
            key_text=self.config.key_text,
            key_audio=self.config.key_audio,
            key_video=self.config.key_video,
            key_pause=self.config.key_pause,
            key_stop=self.config.key_stop,
            key_exit=self.config.key_exit,
            subtitles_enabled=self.config.subtitles_enabled,
            key_mute=self.config.key_mute,
            key_history=self.config.key_history,
            key_share=self.config.key_share,
            show_share_hint=self.config.enable_share_hotkey,
        )

    def start(self) -> bool:
        if sys.platform != "win32":
            self._startup_error = "Border overlay requires Windows"
            return False
        if self.is_running:
            return True
        set_default_exclude_from_capture(
            self.state.overlay_exclude_capture, apply_existing=False
        )
        self._started = False
        self._last_appearance = None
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
                with contextlib.suppress(Exception):
                    post_thread_quit(tid)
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
        topo = get_display_topology_key()
        last_topo_check = time.monotonic()
        last_topmost_at = time.monotonic()
        badge_font = create_segoe_ui_font(gdi32, height=-13, weight=FW_BOLD)
        hint_font = create_segoe_ui_font(gdi32, height=-12, weight=FW_SEMIBOLD)
        card_header_font = create_segoe_ui_font(gdi32, height=-11, weight=FW_BOLD)
        card_active_font = create_segoe_ui_font(gdi32, height=-12, weight=FW_SEMIBOLD)
        card_normal_font = create_segoe_ui_font(gdi32, height=-12, weight=FW_NORMAL)
        card_done_font = create_segoe_ui_font(gdi32, height=-12, weight=FW_NORMAL, strikeout=True)
        card_fonts = (card_header_font, card_active_font, card_normal_font, card_done_font)
        history_meta_font = create_segoe_ui_font(gdi32, height=-11, weight=FW_NORMAL)
        subtitle_font = create_segoe_ui_font(gdi32, height=-16, weight=FW_SEMIBOLD)
        last_pill_rects: tuple[wintypes.RECT, ...] | None = None
        invalidate_mode = "full"
        current_timer_ms = 250

        def _refresh_display_geometry(hwnd: int) -> None:
            nonlocal bounds, monitors, phys, topo, last_pill_rects, invalidate_mode, last_topmost_at
            bounds = get_virtual_desktop_bounds()
            monitors = list_monitors()
            phys = monitors[1:] if len(monitors) > 1 else monitors
            topo = get_display_topology_key()
            last_pill_rects = None
            invalidate_mode = "full"
            ensure_window_topmost(user32, hwnd, rect=bounds)
            last_topmost_at = time.monotonic()
            user32.InvalidateRect(hwnd, None, False)

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal last_pill_rects, invalidate_mode, current_timer_ms, last_topo_check, last_topmost_at
            if msg == WM_PAINT:
                try:
                    allow_pill_only = invalidate_mode == "pill_only"
                    invalidate_mode = "none"
                    app = self.current_appearance()
                    self._last_appearance = app
                    last_pill_rects, need_full_repaint = _paint_border_and_pill(
                        user32,
                        gdi32,
                        hwnd,
                        badge_font,
                        hint_font,
                        card_fonts,
                        history_meta_font,
                        subtitle_font,
                        app,
                        phys,
                        bounds,
                        last_pill_rects,
                        allow_pill_only=allow_pill_only,
                    )
                    if need_full_repaint:
                        invalidate_mode = "full"
                        user32.InvalidateRect(hwnd, None, False)
                except Exception:
                    logger.debug("Status border paint error", exc_info=True)
                return 0
            if msg == WM_DISPLAYCHANGE:
                _refresh_display_geometry(hwnd)
                return 0
            if msg in (WM_APP_UPDATE, WM_TIMER):
                now = time.monotonic()
                if now - last_topo_check >= 1.0:
                    last_topo_check = now
                    if get_display_topology_key() != topo:
                        _refresh_display_geometry(hwnd)
                topmost_interval = 1.5 if msg == WM_TIMER else 0.5
                if now - last_topmost_at >= topmost_interval:
                    ensure_window_topmost(user32, hwnd)
                    last_topmost_at = now
                nxt = self.current_appearance()
                desired_ms = 50 if nxt.mode in ("recording_audio", "recording_video") else 250
                if desired_ms != current_timer_ms:
                    user32.SetTimer(hwnd, 1, desired_ms, None)
                    current_timer_ms = desired_ms
                if nxt != self._last_appearance:
                    prev = self._last_appearance
                    meter_only = (
                        prev is not None
                        and bool(last_pill_rects)
                        and prev.mode == nxt.mode
                        and prev.color_hex == nxt.color_hex
                        and prev.badge_bg_hex == nxt.badge_bg_hex
                        and prev.border_px == nxt.border_px
                        and prev.badge == nxt.badge
                        and prev.hints == nxt.hints
                        and prev.label == nxt.label
                        and prev.mic_no_signal == nxt.mic_no_signal
                        and prev.tasks == nxt.tasks
                        and prev.subtitle == nxt.subtitle
                        and prev.subtitle_speaking == nxt.subtitle_speaking
                        and prev.tts_muted == nxt.tts_muted
                        and prev.overlay_local_only == nxt.overlay_local_only
                        and prev.tts_history_visible == nxt.tts_history_visible
                        and prev.tts_history == nxt.tts_history
                    )
                    if meter_only and last_pill_rects and invalidate_mode != "full":
                        invalidate_mode = "pill_only"
                        for rc in last_pill_rects:
                            user32.InvalidateRect(hwnd, ctypes.byref(rc), False)
                    else:
                        invalidate_mode = "full"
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
            return not self._stop_requested.is_set()

        def _on_cleanup() -> None:
            self._started = False
            self._hwnd = 0
            self._thread_id = 0
            if badge_font:
                gdi32.DeleteObject(badge_font)
            if hint_font:
                gdi32.DeleteObject(hint_font)
            for fnt in card_fonts:
                if fnt:
                    gdi32.DeleteObject(fnt)
            if history_meta_font:
                gdi32.DeleteObject(history_meta_font)
            if subtitle_font:
                gdi32.DeleteObject(subtitle_font)

        created = run_layered_overlay_window(
            user32,
            kernel32,
            class_name=f"WinComputerUseStatusBorder_{threading.get_ident()}",
            title="WinComputerUseStatusBorder",
            rect=bounds,
            wnd_proc=_wnd_proc,
            timer_ms=250,
            exclude_from_capture=None,
            warn_on_affinity_fail=True,
            on_created=_on_created,
            on_ready=self._ready.set,
            on_cleanup=_on_cleanup,
        )
        if not created and not self._stop_requested.is_set():
            self._startup_error = "Failed to create status border overlay window"
            logger.warning("%s", self._startup_error)
        self._ready.set()
