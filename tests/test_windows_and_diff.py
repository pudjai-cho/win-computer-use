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


def test_mss_resets_on_display_topology_change(monkeypatch) -> None:
    from win_computer_use_mcp.media import screenshot as sc_mod

    topo = {"val": (0, 0, 1920, 1080, 1)}
    created: list[object] = []
    closed: list[object] = []

    class _FakeMSS:
        def __init__(self) -> None:
            created.append(self)

        def close(self) -> None:
            closed.append(self)

    prev_sct = getattr(sc_mod._MSS_LOCAL, "sct", None)
    prev_topo = getattr(sc_mod._MSS_LOCAL, "topo", None)
    sc_mod._MSS_LOCAL.sct = None
    sc_mod._MSS_LOCAL.topo = None
    monkeypatch.setattr(sc_mod, "get_display_topology_key", lambda: topo["val"])
    monkeypatch.setattr(sc_mod.mss, "MSS", _FakeMSS)
    try:
        s1 = sc_mod._get_mss()
        s2 = sc_mod._get_mss()
        assert s1 is s2
        assert len(created) == 1
        assert closed == []

        # Simulate plugging in a second monitor
        topo["val"] = (0, 0, 4480, 1440, 2)
        s3 = sc_mod._get_mss()
        assert s3 is not s1
        assert len(created) == 2
        assert closed == [s1]
    finally:
        sc_mod._MSS_LOCAL.sct = prev_sct
        sc_mod._MSS_LOCAL.topo = prev_topo
