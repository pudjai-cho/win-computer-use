"""Tests for visual border state priority, appearance mapping, and overlay lifecycle."""

from __future__ import annotations

import time

from skydive_mcp.config import SkydiveConfig
from skydive_mcp.state import SkydiveState
from skydive_mcp.win32.status_border import StatusBorderOverlay, resolve_border_appearance


def test_border_appearance_colors_and_custom_keys() -> None:
    assert resolve_border_appearance({"mode": "ready"}).color_hex == "#22C55E"
    assert resolve_border_appearance({"mode": "listening"}, key_audio="f6", key_video="f7").label == (
        "SKYDIVE · LISTENING (F6 / F7)"
    )
    w = resolve_border_appearance({"mode": "working", "detail": "click"})
    assert w.color_hex == "#F97316"
    assert "click" in w.label
    assert resolve_border_appearance({"mode": "recording_audio"}).color_hex == "#3B82F6"
    assert resolve_border_appearance({"mode": "recording_video"}).color_hex == "#0EA5E9"
    assert resolve_border_appearance({"mode": "encoding"}).color_hex == "#2563EB"
    assert resolve_border_appearance({"mode": "paused"}, key_pause="f12").label == "PAUSED (F12)"
    assert resolve_border_appearance({"mode": "paused"}).color_hex == "#EF4444"


def test_visual_status_priority_and_working_decay() -> None:
    state = SkydiveState()
    events: list[str] = []
    state.add_listener(lambda: events.append(state.visual_status()["mode"]))

    assert state.visual_status()["mode"] == "ready"
    with state.track_working("typing", hold_sec=0.05):
        assert state.visual_status()["mode"] == "working"
        assert state.visual_status()["detail"] == "typing"
        state.toggle_pause()
        assert state.visual_status()["mode"] == "paused"
        state.begin_recording("video")
        assert state.visual_status()["mode"] == "recording_video"
        state.begin_encoding()
        assert state.visual_status()["mode"] == "encoding"
        state.finish_recording(None)
        assert state.visual_status()["mode"] == "paused"
        state.set_paused(False)

    assert state.visual_status()["mode"] == "working"
    time.sleep(0.08)
    assert state.visual_status()["mode"] == "ready"
    assert "recording_video" in events and "paused" in events


def test_status_border_overlay_lifecycle_smoke() -> None:
    cfg = SkydiveConfig.from_env()
    state = SkydiveState()
    border = StatusBorderOverlay(state=state, config=cfg)
    state.add_listener(border.notify_state_changed)
    try:
        assert border.start() is True
        assert border.is_running is True
        state.set_visual_activity("working", "smoke", hold_sec=1.0)
        time.sleep(0.08)
        state.set_paused(True)
        time.sleep(0.08)
        state.set_paused(False)
        state.set_visual_activity("ready")
        time.sleep(0.08)
    finally:
        border.stop()
    assert border.is_running is False
