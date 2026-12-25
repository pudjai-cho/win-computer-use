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
