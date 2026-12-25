"""OBS-style horizontal green/yellow/red dB meter bar layout and GDI renderer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from ._gdi_window import hex_to_colorref

TRACK_BORDER_HEX = "#1E293B"
TRACK_BG_HEX = "#0F172A"
ZONE_GREEN_HEX = "#22C55E"
ZONE_YELLOW_HEX = "#FACC15"
ZONE_RED_HEX = "#EF4444"
PEAK_LOW_HEX = "#FFFFFF"
PEAK_MID_HEX = "#FEF08A"
PEAK_HIGH_HEX = "#EF4444"

YELLOW_THRESHOLD = 0.65
RED_THRESHOLD = 0.85


@dataclass(frozen=True)
class MeterSegment:
    x: int
    width: int
    color_hex: str


@dataclass(frozen=True)
class MeterBarLayout:
    inner_x: int
    inner_y: int
    inner_w: int
    inner_h: int
    segments: tuple[MeterSegment, ...]
    peak_x: int | None
    peak_w: int
    peak_color_hex: str


def compute_meter_bar_layout(
    x: int,
    y: int,
    width: int,
    height: int,
    level: float,
    peak: float,
) -> MeterBarLayout:
    """Compute pixel layout for a horizontal OBS-style dB meter bar with peak hold."""
    inner_x = int(x) + 1
    inner_y = int(y) + 1
    inner_w = max(1, int(width) - 2)
    inner_h = max(1, int(height) - 2)

    lv = max(0.0, min(1.0, float(level)))
    pk = max(lv, min(1.0, float(peak)))

    fill_w = int(round(inner_w * lv))
    g_end = int(round(inner_w * YELLOW_THRESHOLD))
    y_end = int(round(inner_w * RED_THRESHOLD))

    segments: list[MeterSegment] = []
    green_w = min(fill_w, g_end)
    if green_w > 0:
        segments.append(MeterSegment(inner_x, green_w, ZONE_GREEN_HEX))
    if fill_w > g_end:
        yellow_w = min(fill_w, y_end) - g_end
        if yellow_w > 0:
            segments.append(MeterSegment(inner_x + g_end, yellow_w, ZONE_YELLOW_HEX))
    if fill_w > y_end:
        red_w = fill_w - y_end
        if red_w > 0:
            segments.append(MeterSegment(inner_x + y_end, red_w, ZONE_RED_HEX))

    peak_w = 2
    if pk > 0.02:
        peak_offset = max(0, min(inner_w - peak_w, int(round(inner_w * pk)) - 1))
        peak_x: int | None = inner_x + peak_offset
        if pk >= RED_THRESHOLD:
            peak_color = PEAK_HIGH_HEX
        elif pk >= YELLOW_THRESHOLD:
            peak_color = PEAK_MID_HEX
        else:
            peak_color = PEAK_LOW_HEX
    else:
        peak_x = None
        peak_color = PEAK_LOW_HEX

    return MeterBarLayout(
        inner_x=inner_x,
        inner_y=inner_y,
        inner_w=inner_w,
        inner_h=inner_h,
        segments=tuple(segments),
        peak_x=peak_x,
        peak_w=peak_w,
        peak_color_hex=peak_color,
    )


def _fill_rect_hex(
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


def draw_obs_meter_bar(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    x: int,
    y: int,
    width: int,
    height: int,
    level: float,
    peak: float,
) -> None:
    """Render an OBS-style horizontal green/yellow/red dB bar with peak hold onto a GDI DC."""
    left, top = int(x), int(y)
    w, h = max(4, int(width)), max(4, int(height))
    layout = compute_meter_bar_layout(left, top, w, h, level, peak)

    _fill_rect_hex(user32, gdi32, hdc, left, top, left + w, top + h, TRACK_BORDER_HEX)
    _fill_rect_hex(
        user32,
        gdi32,
        hdc,
        layout.inner_x,
        layout.inner_y,
        layout.inner_x + layout.inner_w,
        layout.inner_y + layout.inner_h,
        TRACK_BG_HEX,
    )
    bottom = layout.inner_y + layout.inner_h
    for seg in layout.segments:
        _fill_rect_hex(user32, gdi32, hdc, seg.x, layout.inner_y, seg.x + seg.width, bottom, seg.color_hex)

    if layout.peak_x is not None:
        _fill_rect_hex(
            user32,
            gdi32,
            hdc,
            layout.peak_x,
            layout.inner_y,
            layout.peak_x + layout.peak_w,
            bottom,
            layout.peak_color_hex,
        )
