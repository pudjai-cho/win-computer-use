"""Pure layout and GDI renderer for the bottom-center click-through TTS subtitle bar."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ._gdi_window import (
    DT_CALCRECT,
    DT_END_ELLIPSIS,
    DT_LEFT,
    DT_NOPREFIX,
    DT_WORDBREAK,
    TRANSPARENT_BK,
    hex_to_colorref,
)

_CARD_BORDER_PX = 2
_STRIPE_W = 4
_PAD_X = 16
_PAD_Y = 10
_BOTTOM_MARGIN = 16
_TOP_CLEARANCE = 48
_MIN_CARD_W = 240
_MAX_CARD_W = 780
_MAX_TEXT_H = 104

_BODY_BG_HEX = "#0F172A"
_TEXT_HEX = "#F8FAFC"
_SPEAKING_BORDER_HEX = "#38BDF8"
_SPEAKING_STRIPE_HEX = "#38BDF8"
_LINGERING_BORDER_HEX = "#334155"
_LINGERING_STRIPE_HEX = "#64748B"


@dataclass(frozen=True)
class SubtitleBarLayout:
    """Resolved geometry and styling for the bottom-center TTS subtitle overlay."""

    x: int
    y: int
    width: int
    height: int
    border_px: int
    stripe_w: int
    pad_x: int
    pad_y: int
    bg_hex: str
    border_hex: str
    stripe_hex: str
    text_hex: str
    text: str
    speaking: bool


def max_subtitle_text_width(work_w: int) -> int:
    """Return the maximum wrapped text width in pixels for a monitor work-area width."""
    max_w = min(_MAX_CARD_W, max(320, int(work_w * 0.62)))
    return max(120, max_w - _CARD_BORDER_PX * 2 - _STRIPE_W - _PAD_X * 2)


def measure_subtitle_text(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    font: int,
    text: str,
    max_text_w: int,
) -> tuple[int, int]:
    """Measure wrapped subtitle text bounds using DrawTextW."""
    if not text:
        return 0, 0
    wrap_w = max(80, int(max_text_w))
    rc = wintypes.RECT(0, 0, wrap_w, 0)
    old_font = gdi32.SelectObject(hdc, font) if font else None
    try:
        user32.DrawTextW(
            hdc,
            text,
            len(text),
            ctypes.byref(rc),
            DT_LEFT | DT_WORDBREAK | DT_NOPREFIX | DT_CALCRECT,
        )
    finally:
        if old_font:
            gdi32.SelectObject(hdc, old_font)
    measured_w = max(0, min(wrap_w, int(rc.right - rc.left)))
    measured_h = max(0, int(rc.bottom - rc.top))
    return measured_w, measured_h


def compute_subtitle_bar_layout(
    text: str,
    *,
    speaking: bool,
    primary_mon: dict[str, Any],
    work_area: dict[str, int] | None = None,
    vx: int = 0,
    vy: int = 0,
    border_px: int = 6,
    measured_text_w: int = 0,
    measured_text_h: int = 0,
) -> SubtitleBarLayout | None:
    """Compute bottom-center subtitle bar geometry in virtual-desktop window coordinates."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return None

    ml = int(primary_mon["left"]) - vx
    mt = int(primary_mon["top"]) - vy
    mw = int(primary_mon["width"])
    mh = int(primary_mon["height"])

    wa = work_area if work_area is not None else primary_mon
    wl = int(wa["left"]) - vx
    wt = int(wa["top"]) - vy
    ww = max(1, int(wa["width"]))
    wh = max(1, int(wa["height"]))
    work_bottom = wt + wh
    mon_bottom = mt + mh

    max_w = min(_MAX_CARD_W, max(320, int(ww * 0.62)))
    min_w = min(_MIN_CARD_W, max_w)
    chrome_w = _CARD_BORDER_PX * 2 + _STRIPE_W + _PAD_X * 2
    if measured_text_w > 0:
        card_w = max(min_w, min(max_w, measured_text_w + chrome_w + 4))
    else:
        approx_w = min(max_w, max(min_w, len(cleaned) * 9 + chrome_w))
        card_w = approx_w

    text_h = max(22, min(_MAX_TEXT_H, measured_text_h if measured_text_h > 0 else 24))
    card_h = _CARD_BORDER_PX * 2 + _PAD_Y * 2 + text_h

    x = wl + (ww - card_w) // 2
    x = max(ml + border_px + 4, min(ml + mw - border_px - 4 - card_w, x))

    anchor_bottom = min(work_bottom - _BOTTOM_MARGIN, mon_bottom - border_px - 10)
    y = max(mt + _TOP_CLEARANCE, anchor_bottom - card_h)

    return SubtitleBarLayout(
        x=x,
        y=y,
        width=card_w,
        height=card_h,
        border_px=_CARD_BORDER_PX,
        stripe_w=_STRIPE_W,
        pad_x=_PAD_X,
        pad_y=_PAD_Y,
        bg_hex=_BODY_BG_HEX,
        border_hex=_SPEAKING_BORDER_HEX if speaking else _LINGERING_BORDER_HEX,
        stripe_hex=_SPEAKING_STRIPE_HEX if speaking else _LINGERING_STRIPE_HEX,
        text_hex=_TEXT_HEX,
        text=cleaned,
        speaking=bool(speaking),
    )


def _fill_solid(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    color_hex: str,
) -> None:
    if right <= left or bottom <= top:
        return
    brush = gdi32.CreateSolidBrush(hex_to_colorref(color_hex))
    if not brush:
        return
    try:
        user32.FillRect(hdc, ctypes.byref(wintypes.RECT(left, top, right, bottom)), brush)
    finally:
        gdi32.DeleteObject(brush)


def draw_subtitle_bar(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    target_dc: int,
    origin_x: int,
    origin_y: int,
    layout: SubtitleBarLayout,
    *,
    text_font: int,
) -> None:
    """Paint the bottom-center TTS subtitle card into target_dc at (origin_x, origin_y)."""
    gdi32.SetBkMode(target_dc, TRANSPARENT_BK)
    b = layout.border_px
    right = origin_x + layout.width
    bottom = origin_y + layout.height
    inner_left = origin_x + b
    inner_top = origin_y + b
    inner_right = right - b
    inner_bottom = bottom - b

    _fill_solid(user32, gdi32, target_dc, origin_x, origin_y, right, bottom, layout.border_hex)
    _fill_solid(user32, gdi32, target_dc, inner_left, inner_top, inner_right, inner_bottom, layout.bg_hex)
    _fill_solid(
        user32,
        gdi32,
        target_dc,
        inner_left,
        inner_top,
        inner_left + layout.stripe_w,
        inner_bottom,
        layout.stripe_hex,
    )

    text_left = inner_left + layout.stripe_w + layout.pad_x
    text_right = inner_right - layout.pad_x
    text_top = inner_top + layout.pad_y
    text_bottom = inner_bottom - layout.pad_y
    if text_right <= text_left or text_bottom <= text_top:
        return

    rc = wintypes.RECT(text_left, text_top, text_right, text_bottom)
    old_font = gdi32.SelectObject(target_dc, text_font) if text_font else None
    try:
        gdi32.SetTextColor(target_dc, hex_to_colorref(layout.text_hex))
        user32.DrawTextW(
            target_dc,
            layout.text,
            len(layout.text),
            ctypes.byref(rc),
            DT_LEFT | DT_WORDBREAK | DT_NOPREFIX | DT_END_ELLIPSIS,
        )
    finally:
        if old_font:
            gdi32.SelectObject(target_dc, old_font)
