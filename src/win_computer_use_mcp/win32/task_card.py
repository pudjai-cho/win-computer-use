"""Pure layout and GDI renderer for the top-right click-through task checklist card."""

from __future__ import annotations

import ctypes
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ..task_list import (
    SubtaskItem,
    TaskItem,
    all_tasks_finished,
    count_finished_subtasks,
    count_finished_tasks,
)
from ._gdi_window import (
    DT_CENTER,
    DT_END_ELLIPSIS,
    DT_LEFT,
    DT_RIGHT,
    DT_SINGLELINE,
    DT_VCENTER,
    TRANSPARENT_BK,
    hex_to_colorref,
)

_CARD_MARGIN_X = 12
_CARD_TOP_OFFSET = 38
_CARD_BORDER_PX = 2
_HEADER_H = 24
_ROW_H = 22
_SUBTASK_ROW_H = 19
_SUBTASK_INDENT_X = 16
_PROGRESS_BADGE_W = 38
_BODY_PAD_Y = 6
_PAD_X = 10
_INDICATOR_W = 14
_STRIPE_W = 3
_CARD_MIN_W = 210
_CARD_MAX_W = 360
DEFAULT_MAX_VISIBLE_SUBTASKS = 6

_BODY_BG_HEX = "#0F172A"
_HEADER_BG_HEX = "#1E293B"
_ACTIVE_ROW_BG_HEX = "#243247"
_SUBTASK_ACTIVE_BG_HEX = "#1B283C"
_SUBTASK_GUIDE_HEX = "#334155"
_HEADER_TEXT_HEX = "#E2E8F0"
_HEADER_DONE_HEX = "#34D399"
_COUNTER_TEXT_HEX = "#94A3B8"

_IN_PROGRESS_TEXT_HEX = "#F8FAFC"
_IN_PROGRESS_IND_HEX = "#FB923C"
_DONE_TEXT_HEX = "#64748B"
_DONE_IND_HEX = "#475569"
_PENDING_TEXT_HEX = "#CBD5E1"
_PENDING_IND_HEX = "#64748B"
_SUBTASK_PENDING_TEXT_HEX = "#94A3B8"
_OVERFLOW_TEXT_HEX = "#64748B"
_FAILED_TEXT_HEX = "#FCA5A5"
_FAILED_IND_HEX = "#F87171"


@dataclass(frozen=True)
class TaskCardRowLayout:
    """Resolved geometry and styling for one checklist row (card-local y coordinates)."""

    title: str
    status: str
    indicator: str
    text_hex: str
    indicator_hex: str
    bg_hex: str
    accent_stripe_hex: str
    strikeout: bool
    bold: bool
    y: int
    height: int
    is_subtask: bool = False
    is_overflow: bool = False
    progress_badge: str = ""
    progress_done: bool = False


@dataclass(frozen=True)
class TaskCardLayout:
    """Resolved geometry and styling for the full top-right task checklist card."""

    x: int
    y: int
    width: int
    height: int
    border_px: int
    accent_hex: str
    header_text: str
    progress_text: str
    all_done: bool
    rows: tuple[TaskCardRowLayout, ...]


def _select_expanded_task_index(tasks: Sequence[TaskItem]) -> int | None:
    """Pick the first in-progress task with subtasks, else first failed task with subtasks."""
    for idx, item in enumerate(tasks):
        if item.status == "in_progress" and item.subtasks:
            return idx
    for idx, item in enumerate(tasks):
        if item.status == "failed" and item.subtasks:
            return idx
    return None


def _window_subtasks(
    subtasks: Sequence[SubtaskItem],
    max_visible: int,
) -> tuple[int, tuple[SubtaskItem, ...], int]:
    """Keep the visible subtask list compact and centered around the active step."""
    total = len(subtasks)
    if max_visible <= 0 or total <= max_visible:
        return 0, tuple(subtasks), 0

    focus_idx = 0
    for target_status in ("in_progress", "failed", "pending"):
        found = next(
            (i for i, sub in enumerate(subtasks) if sub.status == target_status),
            None,
        )
        if found is not None:
            focus_idx = found
            break
    else:
        focus_idx = total - 1

    start = max(0, min(focus_idx - 2, total - max_visible))
    end = min(total, start + max_visible)
    return start, tuple(subtasks[start:end]), total - end


def _row_style_for_status(
    status: str,
    *,
    accent_hex: str,
    is_subtask: bool,
) -> tuple[str, str, str, str, str, bool, bool]:
    if status == "in_progress":
        return (
            "▸",
            _IN_PROGRESS_TEXT_HEX,
            _IN_PROGRESS_IND_HEX,
            _SUBTASK_ACTIVE_BG_HEX if is_subtask else _ACTIVE_ROW_BG_HEX,
            accent_hex,
            False,
            True,
        )
    if status in ("done", "skipped"):
        return ("•", _DONE_TEXT_HEX, _DONE_IND_HEX, "", "", True, False)
    if status == "failed":
        return ("!", _FAILED_TEXT_HEX, _FAILED_IND_HEX, "", "", False, True)
    return (
        "○",
        _SUBTASK_PENDING_TEXT_HEX if is_subtask else _PENDING_TEXT_HEX,
        _PENDING_IND_HEX,
        "",
        "",
        False,
        False,
    )


def compute_task_card_layout(
    tasks: Sequence[TaskItem],
    *,
    accent_hex: str,
    primary_mon: dict[str, Any],
    vx: int,
    vy: int,
    border_px: int = 6,
    max_text_px: int = 0,
    max_visible_subtasks: int = DEFAULT_MAX_VISIBLE_SUBTASKS,
) -> TaskCardLayout | None:
    """Compute top-right task card geometry in virtual-desktop window coordinates."""
    if not tasks:
        return None
    pml = int(primary_mon["left"]) - vx
    pmt = int(primary_mon["top"]) - vy
    pmw = int(primary_mon["width"])

    max_w = min(_CARD_MAX_W, max(_CARD_MIN_W, pmw // 3))
    if max_text_px > 0:
        desired_w = max_text_px + _CARD_BORDER_PX * 2 + _PAD_X * 2 + _INDICATOR_W + 12
        card_w = max(_CARD_MIN_W, min(max_w, desired_w))
    else:
        card_w = _CARD_MIN_W

    expanded_idx = _select_expanded_task_index(tasks)
    all_done = all_tasks_finished(tasks)
    finished_count = count_finished_tasks(tasks)
    header_text = "TASKS · DONE" if all_done else "TASKS"
    progress_text = f"{finished_count}/{len(tasks)}"

    rows: list[TaskCardRowLayout] = []
    row_y = _CARD_BORDER_PX + _HEADER_H + _BODY_PAD_Y
    for idx, item in enumerate(tasks):
        indicator, text_hex, ind_hex, bg_hex, stripe_hex, strikeout, bold = (
            _row_style_for_status(item.status, accent_hex=accent_hex, is_subtask=False)
        )
        progress_badge = ""
        progress_done = False
        if item.subtasks:
            sub_done = count_finished_subtasks(item.subtasks)
            progress_badge = f"{sub_done}/{len(item.subtasks)}"
            progress_done = sub_done == len(item.subtasks)
        rows.append(
            TaskCardRowLayout(
                title=item.title,
                status=item.status,
                indicator=indicator,
                text_hex=text_hex,
                indicator_hex=ind_hex,
                bg_hex=bg_hex,
                accent_stripe_hex=stripe_hex,
                strikeout=strikeout,
                bold=bold,
                y=row_y,
                height=_ROW_H,
                progress_badge=progress_badge,
                progress_done=progress_done,
            )
        )
        row_y += _ROW_H

        if expanded_idx == idx and item.subtasks:
            hidden_before, visible_subs, hidden_after = _window_subtasks(
                item.subtasks, max_visible_subtasks
            )
            if hidden_before > 0:
                rows.append(
                    TaskCardRowLayout(
                        title=f"… +{hidden_before} earlier",
                        status="pending",
                        indicator="",
                        text_hex=_OVERFLOW_TEXT_HEX,
                        indicator_hex=_OVERFLOW_TEXT_HEX,
                        bg_hex="",
                        accent_stripe_hex="",
                        strikeout=False,
                        bold=False,
                        y=row_y,
                        height=_SUBTASK_ROW_H,
                        is_subtask=True,
                        is_overflow=True,
                    )
                )
                row_y += _SUBTASK_ROW_H
            for sub in visible_subs:
                (
                    s_ind,
                    s_text_hex,
                    s_ind_hex,
                    s_bg_hex,
                    s_stripe_hex,
                    s_strikeout,
                    s_bold,
                ) = _row_style_for_status(
                    sub.status, accent_hex=accent_hex, is_subtask=True
                )
                rows.append(
                    TaskCardRowLayout(
                        title=sub.title,
                        status=sub.status,
                        indicator=s_ind,
                        text_hex=s_text_hex,
                        indicator_hex=s_ind_hex,
                        bg_hex=s_bg_hex,
                        accent_stripe_hex=s_stripe_hex,
                        strikeout=s_strikeout,
                        bold=s_bold,
                        y=row_y,
                        height=_SUBTASK_ROW_H,
                        is_subtask=True,
                    )
                )
                row_y += _SUBTASK_ROW_H
            if hidden_after > 0:
                rows.append(
                    TaskCardRowLayout(
                        title=f"… +{hidden_after} more",
                        status="pending",
                        indicator="",
                        text_hex=_OVERFLOW_TEXT_HEX,
                        indicator_hex=_OVERFLOW_TEXT_HEX,
                        bg_hex="",
                        accent_stripe_hex="",
                        strikeout=False,
                        bold=False,
                        y=row_y,
                        height=_SUBTASK_ROW_H,
                        is_subtask=True,
                        is_overflow=True,
                    )
                )
                row_y += _SUBTASK_ROW_H

    card_h = _CARD_BORDER_PX * 2 + _HEADER_H + _BODY_PAD_Y * 2 + sum(r.height for r in rows)
    x = max(pml + border_px + 4, pml + pmw - border_px - _CARD_MARGIN_X - card_w)
    y = pmt + max(border_px + 8, _CARD_TOP_OFFSET)

    return TaskCardLayout(
        x=x,
        y=y,
        width=card_w,
        height=card_h,
        border_px=_CARD_BORDER_PX,
        accent_hex=accent_hex,
        header_text=header_text,
        progress_text=progress_text,
        all_done=all_done,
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


def draw_task_card(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    target_dc: int,
    origin_x: int,
    origin_y: int,
    layout: TaskCardLayout,
    *,
    header_font: int,
    active_font: int,
    normal_font: int,
    done_font: int,
) -> None:
    """Paint the task checklist card into target_dc at (origin_x, origin_y)."""
    gdi32.SetBkMode(target_dc, TRANSPARENT_BK)
    b = layout.border_px
    right = origin_x + layout.width
    bottom = origin_y + layout.height
    inner_left = origin_x + b
    inner_top = origin_y + b
    inner_right = right - b
    inner_bottom = bottom - b

    # Outer accent frame and dark slate interior
    _fill_solid(user32, gdi32, target_dc, origin_x, origin_y, right, bottom, layout.accent_hex)
    _fill_solid(user32, gdi32, target_dc, inner_left, inner_top, inner_right, inner_bottom, _BODY_BG_HEX)

    # Header bar
    header_bottom = inner_top + _HEADER_H
    _fill_solid(user32, gdi32, target_dc, inner_left, inner_top, inner_right, header_bottom, _HEADER_BG_HEX)
    hdr_color = _HEADER_DONE_HEX if layout.all_done else _HEADER_TEXT_HEX
    cnt_color = _HEADER_DONE_HEX if layout.all_done else _COUNTER_TEXT_HEX
    text_left = inner_left + _PAD_X
    text_right = inner_right - _PAD_X
    _draw_text(
        user32, gdi32, target_dc, layout.header_text,
        text_left, inner_top, text_right - 40, header_bottom,
        header_font, hdr_color, DT_SINGLELINE | DT_LEFT | DT_VCENTER,
    )
    _draw_text(
        user32, gdi32, target_dc, layout.progress_text,
        text_right - 48, inner_top, text_right, header_bottom,
        header_font, cnt_color, DT_SINGLELINE | DT_RIGHT | DT_VCENTER,
    )

    # Checklist rows
    for row in layout.rows:
        ry1 = origin_y + row.y
        ry2 = ry1 + row.height
        if row.bg_hex:
            _fill_solid(user32, gdi32, target_dc, inner_left, ry1, inner_right, ry2, row.bg_hex)

        if row.is_subtask:
            guide_x = text_left + 4
            _fill_solid(
                user32, gdi32, target_dc,
                guide_x, ry1, guide_x + 2, ry2,
                row.accent_stripe_hex or _SUBTASK_GUIDE_HEX,
            )
            ind_left = text_left + _SUBTASK_INDENT_X - 2
            title_left = text_left + _SUBTASK_INDENT_X + (0 if row.is_overflow else _INDICATOR_W)
            if not row.is_overflow and row.indicator:
                ind_font = active_font if row.bold else normal_font
                _draw_text(
                    user32, gdi32, target_dc, row.indicator,
                    ind_left, ry1, ind_left + _INDICATOR_W, ry2,
                    ind_font, row.indicator_hex, DT_SINGLELINE | DT_CENTER | DT_VCENTER,
                )
            row_font = (
                header_font
                if row.is_overflow
                else (done_font if row.strikeout else (active_font if row.bold else normal_font))
            )
            _draw_text(
                user32, gdi32, target_dc, row.title,
                title_left, ry1, text_right, ry2,
                row_font, row.text_hex, DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_END_ELLIPSIS,
            )
            continue

        if row.accent_stripe_hex:
            _fill_solid(
                user32, gdi32, target_dc, inner_left, ry1, inner_left + _STRIPE_W, ry2,
                row.accent_stripe_hex,
            )

        ind_font = active_font if row.bold else normal_font
        _draw_text(
            user32, gdi32, target_dc, row.indicator,
            text_left - 2, ry1, text_left + _INDICATOR_W - 2, ry2,
            ind_font, row.indicator_hex, DT_SINGLELINE | DT_CENTER | DT_VCENTER,
        )

        title_right = text_right - _PROGRESS_BADGE_W if row.progress_badge else text_right
        row_font = done_font if row.strikeout else (active_font if row.bold else normal_font)
        _draw_text(
            user32, gdi32, target_dc, row.title,
            text_left + _INDICATOR_W, ry1, title_right, ry2,
            row_font, row.text_hex, DT_SINGLELINE | DT_LEFT | DT_VCENTER | DT_END_ELLIPSIS,
        )
        if row.progress_badge:
            badge_color = _HEADER_DONE_HEX if row.progress_done else _COUNTER_TEXT_HEX
            _draw_text(
                user32, gdi32, target_dc, row.progress_badge,
                text_right - _PROGRESS_BADGE_W, ry1, text_right, ry2,
                header_font, badge_color, DT_SINGLELINE | DT_RIGHT | DT_VCENTER,
            )
