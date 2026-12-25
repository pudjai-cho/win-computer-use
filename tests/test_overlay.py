"""Tests for managed HighlightManager (show/replace/clear) and click pulse ring."""

from __future__ import annotations

import time

from win_computer_use_mcp.win32.overlay import HighlightManager, show_click_pulse


def test_highlight_manager_show_replace_and_clear() -> None:
    mgr = HighlightManager()
    try:
        assert mgr.active_count() == 0
        # Top-edge coordinate tests label-below clamping safely
        assert mgr.show(120, 2, 180, 60, label="Top Edge", duration_ms=5000, replace=True) is True
        time.sleep(0.05)
        assert mgr.active_count() == 1

        # replace=True dismisses previous highlight window
        assert mgr.show(300, 200, 180, 60, label="Second", duration_ms=5000, replace=True) is True
        time.sleep(0.1)
        assert mgr.active_count() == 1

        cleared = mgr.clear()
        assert cleared == 1
        time.sleep(0.1)
        assert mgr.active_count() == 0
    finally:
        mgr.clear()


def test_show_click_pulse_smoke() -> None:
    assert show_click_pulse(200, 200, button="left", duration_ms=150) is True
    time.sleep(0.25)
