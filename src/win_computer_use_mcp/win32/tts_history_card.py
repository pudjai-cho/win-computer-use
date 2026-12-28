"""Pure layout and GDI renderer for the top-left click-through TTS speech history HUD card."""

from __future__ import annotations

import ctypes
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ..tts_history import TtsHistoryEntry
from ._gdi_window import (
    DT_CALCRECT,
    DT_END_ELLIPSIS,
    DT_LEFT,
    DT_NOPREFIX,
    DT_RIGHT,
    DT_SINGLELINE,
    DT_VCENTER,
    DT_WORDBREAK,
    TRANSPARENT_BK,
    hex_to_colorref,
)

_CARD_MARGIN_X = 12
_CARD_TOP_OFFSET = 38
_CARD_BORDER_PX = 2
_HEADER_H = 24
_FOOTER_H = 20
_BODY_PAD_Y = 6
_PAD_X = 10
_TIME_COL_W = 54
_TIME_GAP = 8
_ROW_PAD_Y = 4
_MIN_ROW_TEXT_H = 18
_MAX_ROW_TEXT_H = 54
_STRIPE_W = 3
_DIVIDER_H = 1
_CARD_MIN_W = 280
_CARD_MAX_W = 440
_CARD_MAX_H = 520
_BOTTOM_RESERVE = 140
_EMPTY_BODY_H = 34

_BODY_BG_HEX = "#0F172A"
_HEADER_BG_HEX = "#1E293B"
_FOOTER_BG_HEX = "#1E293B"
_DIVIDER_HEX = "#1E293B"
_ACTIVE_ROW_BG_HEX = "#243247"
_ACCENT_NORMAL_HEX = "#38BDF8"
_ACCENT_MUTED_HEX = "#F59E0B"
_HEADER_TEXT_HEX = "#E2E8F0"
_HEADER_MUTED_HEX = "#FBBF24"
_COUNTER_TEXT_HEX = "#94A3B8"
_FOOTER_TEXT_HEX = "#94A3B8"
_TIME_TEXT_HEX = "#94A3B8"
_TIME_MUTED_HEX = "#FBBF24"
_LATEST_TEXT_HEX = "#F8FAFC"
_OLDER_TEXT_HEX = "#CBD5E1"
_EMPTY_TEXT_HEX = "#64748B"


@dataclass(frozen=True)
class TtsHistoryRowLayout:
    """Resolved geometry and styling for one TTS history entry row (card-local y coordinates)."""

    seq: int
    timestamp: str
    muted_tag: str
    text: str
    muted: bool
    is_latest: bool
    bg_hex: str
    accent_stripe_hex: str
    time_hex: str
    text_hex: str
    y: int
    height: int
    text_height: int


@dataclass(frozen=True)
class TtsHistoryCardLayout:
    """Resolved geometry and styling for the full top-left TTS history HUD card."""

    x: int
    y: int
    width: int
    height: int
    border_px: int
    accent_hex: str
    header_text: str
    header_hex: str
    progress_text: str
    footer_text: str
    empty_text: str
    rows: tuple[TtsHistoryRowLayout, ...]


def history_card_width(work_w: int) -> int:
    """Return the target card width in pixels for a monitor work-area width."""
    return max(_CARD_MIN_W, min(_CARD_MAX_W, int(max(1, work_w) * 0.30)))


def max_history_text_width(card_w: int) -> int:
    """Return the wrapped message column width inside a history card of width `card_w`."""
    return max(
        80,
        int(card_w) - _CARD_BORDER_PX * 2 - _PAD_X * 2 - _TIME_COL_W - _TIME_GAP,
    )


def measure_history_entry_height(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    font: int,
    text: str,
    text_w: int,
) -> int:
    """Measure wrapped entry text height using DrawTextW, clamped to [_MIN_ROW_TEXT_H, _MAX_ROW_TEXT_H]."""
    if not text:
        return _MIN_ROW_TEXT_H
    wrap_w = max(80, int(text_w))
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
    measured_h = int(rc.bottom - rc.top)
    return max(_MIN_ROW_TEXT_H, min(_MAX_ROW_TEXT_H, measured_h))


def _estimate_entry_text_height(text: str, text_w: int) -> int:
    avg_char_w = 7.2
    chars_per_line = max(12, int(max(80, text_w) / avg_char_w))
    lines = max(1, (len(text) + chars_per_line - 1) // chars_per_line)
    return max(_MIN_ROW_TEXT_H, min(_MAX_ROW_TEXT_H, lines * 18))


def compute_tts_history_card_layout(
    entries: Sequence[TtsHistoryEntry],
    *,
    tts_muted: bool,
    primary_mon: dict[str, Any],
    work_area: dict[str, int] | None = None,
    vx: int = 0,
    vy: int = 0,
    border_px: int = 6,
    key_mute: str = "Shift+F8",
    key_history: str = "Shift+F9",
    measured_heights: Sequence[int] | None = None,
) -> TtsHistoryCardLayout:
    """Compute top-left TTS history HUD card geometry in virtual-desktop window coordinates."""
    ml = int(primary_mon["left"]) - vx
    mt = int(primary_mon["top"]) - vy
    wa = work_area if work_area is not None else primary_mon
    wt = int(wa["top"]) - vy
    ww = max(1, int(wa["width"]))
    wh = max(1, int(wa["height"]))
    work_bottom = wt + wh

    card_w = history_card_width(ww)
    text_w = max_history_text_width(card_w)
    x = ml + border_px + _CARD_MARGIN_X
    y = mt + max(border_px + 8, _CARD_TOP_OFFSET)

    max_h = min(_CARD_MAX_H, max(160, work_bottom - y - _BOTTOM_RESERVE))
    chrome_h = _CARD_BORDER_PX * 2 + _HEADER_H + _BODY_PAD_Y * 2 + _FOOTER_H
    max_body_h = max(_EMPTY_BODY_H, max_h - chrome_h)

    accent_hex = _ACCENT_MUTED_HEX if tts_muted else _ACCENT_NORMAL_HEX
    header_text = "TTS HISTORY · MUTED" if tts_muted else "TTS HISTORY"
    header_hex = _HEADER_MUTED_HEX if tts_muted else _HEADER_TEXT_HEX
    mute_label = "Unmute" if tts_muted else "Mute"
    footer_text = f"{key_mute} {mute_label} · {key_history} Hide"

    total = len(entries)
    if total == 0:
        return TtsHistoryCardLayout(
            x=x,
            y=y,
            width=card_w,
            height=chrome_h + _EMPTY_BODY_H,
            border_px=_CARD_BORDER_PX,
            accent_hex=accent_hex,
            header_text=header_text,
            header_hex=header_hex,
            progress_text="0",
            footer_text=footer_text,
            empty_text="No speech history yet.",
            rows=(),
        )

    # Walk newest-to-oldest picking entries that fit inside max_body_h (always keep the newest).
    selected: list[tuple[int, TtsHistoryEntry, int]] = []
    used_h = 0
    for idx in range(total - 1, -1, -1):
        entry = entries[idx]
        if measured_heights is not None and idx < len(measured_heights):
            text_h = max(_MIN_ROW_TEXT_H, min(_MAX_ROW_TEXT_H, int(measured_heights[idx])))
        else:
            text_h = _estimate_entry_text_height(entry.text, text_w)
        row_h = _ROW_PAD_Y * 2 + text_h
        extra_h = row_h + (_DIVIDER_H if selected else 0)
        if selected and used_h + extra_h > max_body_h:
            break
        selected.append((idx, entry, text_h))
        used_h += extra_h

    selected.reverse()
    shown = len(selected)
    progress_text = f"{shown}" if shown == total else f"{shown}/{total}"

    rows: list[TtsHistoryRowLayout] = []
    row_y = _CARD_BORDER_PX + _HEADER_H + _BODY_PAD_Y
    for pos, (orig_idx, entry, text_h) in enumerate(selected):
        is_latest = orig_idx == total - 1
        row_h = _ROW_PAD_Y * 2 + text_h
        rows.append(
            TtsHistoryRowLayout(
                seq=entry.seq,
                timestamp=entry.timestamp,
                muted_tag="[M]" if entry.muted else "",
                text=entry.text,
                muted=entry.muted,
                is_latest=is_latest,
                bg_hex=_ACTIVE_ROW_BG_HEX if is_latest else "",
                accent_stripe_hex=(_ACCENT_MUTED_HEX if entry.muted else accent_hex)
                if is_latest
                else "",
                time_hex=_TIME_MUTED_HEX if entry.muted else _TIME_TEXT_HEX,
                text_hex=_LATEST_TEXT_HEX if is_latest else _OLDER_TEXT_HEX,
                y=row_y,
                height=row_h,
                text_height=text_h,
            )
        )
        row_y += row_h
        if pos < shown - 1:
            row_y += _DIVIDER_H

    body_h = max(_EMPTY_BODY_H, used_h)
    return TtsHistoryCardLayout(
        x=x,
        y=y,
        width=card_w,
        height=chrome_h + body_h,
        border_px=_CARD_BORDER_PX,
        accent_hex=accent_hex,
        header_text=header_text,
        header_hex=header_hex,
        progress_text=progress_text,
        footer_text=footer_text,
        empty_text="",
        rows=tuple(rows),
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


def _draw_text(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    text: str,
    left: int,
    top: int,
    right: int,
    bottom: int,
    font: int,
    color_hex: str,
    flags: int,
) -> None:
    if not text or right <= left or bottom <= top:
        return
    rc = wintypes.RECT(left, top, right, bottom)
    old_font = gdi32.SelectObject(hdc, font) if font else None
    try:
        gdi32.SetTextColor(hdc, hex_to_colorref(color_hex))
        user32.DrawTextW(hdc, text, len(text), ctypes.byref(rc), flags)
    finally:
        if old_font:
            gdi32.SelectObject(hdc, old_font)


def draw_tts_history_card(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    target_dc: int,
    origin_x: int,
    origin_y: int,
    layout: TtsHistoryCardLayout,
    *,
    header_font: int,
    meta_font: int,
    latest_font: int,
    body_font: int,
) -> None:
    """Paint the top-left TTS history HUD card into target_dc at (origin_x, origin_y)."""
    gdi32.SetBkMode(target_dc, TRANSPARENT_BK)
    b = layout.border_px
    right = origin_x + layout.width
    bottom = origin_y + layout.height
    inner_left = origin_x + b
    inner_top = origin_y + b
    inner_right = right - b
    inner_bottom = bottom - b
    text_left = inner_left + _PAD_X
    text_right = inner_right - _PAD_X

    # Outer frame and dark-slate body
    _fill_solid(user32, gdi32, target_dc, origin_x, origin_y, right, bottom, layout.accent_hex)
    _fill_solid(user32, gdi32, target_dc, inner_left, inner_top, inner_right, inner_bottom, _BODY_BG_HEX)

    # Header bar
    header_bottom = inner_top + _HEADER_H
    _fill_solid(user32, gdi32, target_dc, inner_left, inner_top, inner_right, header_bottom, _HEADER_BG_HEX)
    _draw_text(
        user32, gdi32, target_dc, layout.header_text,
        text_left, inner_top, text_right - 56, header_bottom,
        header_font, layout.header_hex,
        DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX,
    )
    _draw_text(
        user32, gdi32, target_dc, layout.progress_text,
        text_right - 56, inner_top, text_right, header_bottom,
        header_font, _COUNTER_TEXT_HEX,
        DT_SINGLELINE | DT_RIGHT | DT_VCENTER | DT_NOPREFIX,
    )

    # Footer bar
    footer_top = inner_bottom - _FOOTER_H
    _fill_solid(user32, gdi32, target_dc, inner_left, footer_top, inner_right, inner_bottom, _FOOTER_BG_HEX)
    _draw_text(
        user32, gdi32, target_dc, layout.footer_text,
        text_left, footer_top, text_right, inner_bottom,
        meta_font, _FOOTER_TEXT_HEX,
        DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS,
    )

    if not layout.rows:
        _draw_text(
            user32, gdi32, target_dc, layout.empty_text,
            text_left, header_bottom + _BODY_PAD_Y, text_right, footer_top - _BODY_PAD_Y,
            body_font, _EMPTY_TEXT_HEX,
            DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX,
        )
        return

    msg_left = text_left + _TIME_COL_W + _TIME_GAP
    for pos, row in enumerate(layout.rows):
        ry1 = origin_y + row.y
        ry2 = ry1 + row.height
        if row.bg_hex:
            _fill_solid(user32, gdi32, target_dc, inner_left, ry1, inner_right, ry2, row.bg_hex)
        if row.accent_stripe_hex:
            _fill_solid(
                user32, gdi32, target_dc, inner_left, ry1, inner_left + _STRIPE_W, ry2,
                row.accent_stripe_hex,
            )

        time_top = ry1 + _ROW_PAD_Y
        if row.muted_tag:
            _draw_text(
                user32, gdi32, target_dc, row.timestamp,
                text_left, time_top, text_left + _TIME_COL_W, time_top + 15,
                meta_font, row.time_hex,
                DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX,
            )
            _draw_text(
                user32, gdi32, target_dc, row.muted_tag,
                text_left, time_top + 14, text_left + _TIME_COL_W, min(ry2 - 1, time_top + 29),
                meta_font, _TIME_MUTED_HEX,
                DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX,
            )
        else:
            _draw_text(
                user32, gdi32, target_dc, row.timestamp,
                text_left, time_top, text_left + _TIME_COL_W, time_top + 18,
                meta_font, row.time_hex,
                DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_NOPREFIX,
            )

        msg_font = latest_font if row.is_latest else body_font
        _draw_text(
            user32, gdi32, target_dc, row.text,
            msg_left, ry1 + _ROW_PAD_Y, text_right, ry2 - _ROW_PAD_Y,
            msg_font, row.text_hex,
            DT_LEFT | DT_WORDBREAK | DT_NOPREFIX | DT_END_ELLIPSIS,
        )

        if pos < len(layout.rows) - 1:
            _fill_solid(user32, gdi32, target_dc, text_left, ry2, text_right, ry2 + _DIVIDER_H, _DIVIDER_HEX)
