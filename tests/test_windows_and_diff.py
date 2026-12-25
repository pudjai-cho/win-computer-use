"""Tests for window metadata/filtering, window-scoped & grid screenshots, and thumbnail diff."""

from __future__ import annotations

import numpy as np

from win_computer_use_mcp.media.screenshot import capture_screenshot, thumbnail_diff
from win_computer_use_mcp.win32.windows import list_windows


def test_list_windows_metadata_and_noise_filtering() -> None:
    wins = list_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert "process_name" in w
        assert "class_name" in w
        assert w["title"] not in {
            "Program Manager",
            "WinComputerUseStatusBorder",
            "WinComputerUseHighlight",
            "WinComputerUseClickPulse",
        }


def test_thumbnail_diff_identical_vs_changed() -> None:
    a = np.zeros((90, 160), dtype=np.float32)
    b = np.zeros((90, 160), dtype=np.float32)
    c = np.ones((90, 160), dtype=np.float32)
    assert thumbnail_diff(a, b) == 0.0
    assert thumbnail_diff(a, c) == 1.0
    assert thumbnail_diff(a, np.zeros((10, 10), dtype=np.float32)) == 1.0


def test_capture_screenshot_grid_and_window_only() -> None:
    jpeg_grid, meta_grid = capture_screenshot(monitor="primary", max_width=640, grid=True)
    assert len(jpeg_grid) > 1000
    assert meta_grid["grid"] is True

    jpeg_win, meta_win = capture_screenshot(monitor="primary", max_width=640, window_only=True)
    assert len(jpeg_win) > 500
    assert meta_win["image_size"]["width"] <= 640
