"""Tests for monitor coordinate mapping, multi-monitor bounds, and zoomed region crop math."""

from __future__ import annotations

import pytest

from win_computer_use_mcp.win32.dpi import (
    normalized_to_screen,
    region_normalized_to_screen,
    screen_to_normalized,
    screen_to_virtual_absolute_from_bounds,
)


def test_normalized_to_screen_primary_monitor() -> None:
    mon = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    assert normalized_to_screen(0, 0, mon) == (0, 0)
    assert normalized_to_screen(1000, 1000, mon) == (1919, 1079)
    assert normalized_to_screen(-50, 1500, mon) == (0, 1079)
    mid = normalized_to_screen(500, 500, mon)
    assert 958 <= mid[0] <= 961
    assert 538 <= mid[1] <= 541


def test_normalized_to_screen_negative_offset_secondary() -> None:
    mon = {"left": -1920, "top": -120, "width": 1920, "height": 1080}
    assert normalized_to_screen(0, 0, mon) == (-1920, -120)
    assert normalized_to_screen(1000, 1000, mon) == (-1, 959)
    assert screen_to_normalized(-1920, -120, mon) == (0.0, 0.0)


def test_virtual_absolute_mapping_multi_monitor() -> None:
    assert screen_to_virtual_absolute_from_bounds(-1920, 0, -1920, 0, 3840, 1080) == (0, 0)
    assert screen_to_virtual_absolute_from_bounds(1919, 1079, -1920, 0, 3840, 1080) == (65535, 65535)
    mid_x, mid_y = screen_to_virtual_absolute_from_bounds(0, 540, -1920, 0, 3840, 1080)
    assert 32700 <= mid_x <= 32850
    assert 32700 <= mid_y <= 32850


def test_region_normalized_to_screen_clamping() -> None:
    mon = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    rect = region_normalized_to_screen([250, 250, 500, 500], mon)
    assert rect == {"left": 480, "top": 270, "width": 960, "height": 540}

    clamped = region_normalized_to_screen([900, 900, 500, 500], mon)
    assert clamped["left"] + clamped["width"] <= 1920
    assert clamped["top"] + clamped["height"] <= 1080

    with pytest.raises(ValueError):
        region_normalized_to_screen([0, 0, 0, 100], mon)
    with pytest.raises(ValueError):
        region_normalized_to_screen([0, 0, 100], mon)


def test_resolve_monitor_for_rect_mismatched_and_negative_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    from win_computer_use_mcp.win32 import dpi as dpi_mod

    monitors = [
        {"index": 0, "kind": "virtual_all", "left": -1920, "top": 0, "width": 6400, "height": 1440},
        {"index": 1, "kind": "primary", "left": 0, "top": 0, "width": 1920, "height": 1080},
        {"index": 2, "kind": "secondary", "left": 1920, "top": 0, "width": 2560, "height": 1440},
        {"index": 3, "kind": "secondary", "left": -1920, "top": 0, "width": 1920, "height": 1080},
    ]
    monkeypatch.setattr(dpi_mod, "list_monitors", lambda: monitors)

    # Fully inside negative-offset monitor 3
    assert dpi_mod.resolve_monitor_for_rect({"left": -1500, "top": 100, "width": 800, "height": 600})["index"] == 3
    # Straddling monitor 1 (200px wide overlap) and monitor 2 (600px wide overlap) -> picks 2
    assert dpi_mod.resolve_monitor_for_rect({"left": 1720, "top": 100, "width": 800, "height": 600})["index"] == 2
    # Off-screen near monitor 2 bottom -> nearest center picks 2
    assert dpi_mod.resolve_monitor_for_rect({"left": 2500, "top": 2000, "width": 200, "height": 200})["index"] == 2


def test_resolve_capture_rect_follows_window_monitor_when_cursor_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from win_computer_use_mcp.win32 import geometry as geo_mod

    mon1 = {"index": 1, "kind": "primary", "left": 0, "top": 0, "width": 1920, "height": 1080}
    mon2 = {"index": 2, "kind": "secondary", "left": 1920, "top": 0, "width": 2560, "height": 1440}
    fg_win = {"hwnd": 202, "title": "Editor", "rect": {"left": 2000, "top": 100, "right": 3200, "bottom": 900}}

    monkeypatch.setattr(geo_mod, "resolve_monitor", lambda _m: mon1)
    monkeypatch.setattr(geo_mod, "get_foreground_window_info", lambda: fg_win)
    monkeypatch.setattr(
        geo_mod,
        "get_window_rect",
        lambda hwnd: {"left": 2000, "top": 100, "width": 1200, "height": 800} if hwnd == 202 else None,
    )
    monkeypatch.setattr(geo_mod, "resolve_monitor_for_rect", lambda _r, fallback="active": mon2)

    mon, rect, win_info = geo_mod.resolve_capture_rect(monitor="active", window_only=True)
    assert mon["index"] == 2
    assert rect == {"left": 2000, "top": 100, "width": 1200, "height": 800}
    assert win_info["hwnd"] == 202
