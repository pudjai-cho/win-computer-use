"""Tests for visual border states (mic meter, NO MIC warning, guide-only) and overlay restarts."""

from __future__ import annotations

import time

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.state import SessionState
from win_computer_use_mcp.win32.status_border import StatusBorderOverlay, resolve_border_appearance


def test_border_appearance_colors_mic_meter_and_guide_only() -> None:
    inactive = resolve_border_appearance({"mode": "inactive"})
    assert inactive.mode == "inactive" and inactive.border_px == 0 and inactive.label == ""

    ready = resolve_border_appearance({"mode": "ready"})
    assert ready.color_hex == "#22C55E" and ready.label == "COMPUTER USE · READY"

    guide = resolve_border_appearance({"mode": "ready", "guide_only": True})
    assert guide.color_hex == "#14B8A6" and "GUIDE ONLY" in guide.label

    listening = resolve_border_appearance({"mode": "listening"}, key_audio="f6", key_video="f7")
    assert listening.label == "LISTENING (F6 / F7)"

    listening_guide = resolve_border_appearance({"mode": "listening", "guide_only": True})
    assert "GUIDE ONLY" in listening_guide.label and listening_guide.color_hex == "#14B8A6"

    stopped = resolve_border_appearance({"mode": "stopped"})
    assert stopped.color_hex == "#22C55E" and stopped.label == "STOPPED · READY (F8 / F9)"

    working = resolve_border_appearance({"mode": "working", "detail": "click"})
    assert working.color_hex == "#F97316" and "click" in working.label

    rec_a = resolve_border_appearance({
        "mode": "recording_audio",
        "recording_elapsed_sec": 5.2,
        "recording_audio_level": 0.75,
        "recording_had_signal": True,
    })
    assert rec_a.color_hex == "#3B82F6"
    assert "0:05" in rec_a.label and "▮▮▮▯" in rec_a.label

    rec_v_silent = resolve_border_appearance({
        "mode": "recording_video",
        "recording_elapsed_sec": 3.1,
        "recording_audio_level": 0.0,
        "recording_had_signal": False,
    })
    assert rec_v_silent.color_hex == "#0EA5E9"
    assert "0:03" in rec_v_silent.label and "NO MIC" in rec_v_silent.label

    assert resolve_border_appearance({"mode": "encoding"}).color_hex == "#2563EB"
    assert resolve_border_appearance({"mode": "paused"}, key_pause="f12").label == "PAUSED (F12)"
    assert resolve_border_appearance({"mode": "paused"}).color_hex == "#EF4444"


def test_visual_status_priority_and_session_lifecycle() -> None:
    state = SessionState()
    events: list[str] = []
    state.add_listener(lambda: events.append(state.visual_status()["mode"]))

    assert state.session_active is False
    assert state.visual_status()["mode"] == "inactive"
    assert state.is_idle_expired(0.01) is False

    assert state.activate_session() is True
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
    assert state.is_idle_expired(0.02) is True

    assert state.deactivate_session() is True
    assert state.session_active is False
    assert state.visual_status()["mode"] == "inactive"
    assert "recording_video" in events and "inactive" in events


def test_status_border_overlay_restart_cycle_smoke() -> None:
    cfg = ComputerUseConfig.from_env()
    state = SessionState()
    border = StatusBorderOverlay(state=state, config=cfg)
    state.add_listener(border.notify_state_changed)
    for _ in range(2):
        state.activate_session()
        try:
            assert border.start() is True
            assert border.is_running is True
            state.set_visual_activity("working", "smoke", hold_sec=1.0)
            time.sleep(0.05)
            state.set_guide_only(True)
            state.set_visual_activity("ready")
            time.sleep(0.05)
            state.set_paused(True)
            time.sleep(0.05)
            state.set_paused(False)
            state.set_guide_only(False)
        finally:
            border.stop()
            state.deactivate_session()
        assert border.is_running is False
