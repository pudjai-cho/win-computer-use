"""Tests for F7 floating text steering model, state guards, layout, border, hotkeys, and popup."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.guidance_queue import GuidanceClip, GuidanceQueue
from win_computer_use_mcp.media.hotkeys import HotkeyManager
from win_computer_use_mcp.state import SessionState, utc_now_iso
from win_computer_use_mcp.win32.border_appearance import resolve_border_appearance
from win_computer_use_mcp.win32.text_input_popup import (
    TextInputPopup,
    compute_text_input_layout,
)


def _make_config(tmp_path: Path, **overrides: object) -> ComputerUseConfig:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, object] = {
        "recordings_dir": rec_dir,
        "ffmpeg_path": "ffmpeg",
        "disable_hotkeys": True,
        "border_enabled": False,
        "beeps_enabled": False,
    }
    kwargs.update(overrides)
    return ComputerUseConfig(**kwargs)  # type: ignore[arg-type]


def test_text_guidance_clip_to_dict_and_queue_skips_delivered() -> None:
    audio = GuidanceClip(
        id="a1",
        kind="audio",
        path="C:/tmp/a1.mp3",
        duration_sec=2.0,
        created_at=utc_now_iso(),
    )
    text_clip = GuidanceClip(
        id="t1",
        kind="text",
        text="Click Save instead",
        created_at=utc_now_iso(),
    )
    assert "text" not in audio.to_dict()
    assert text_clip.to_dict() == {
        "id": "t1",
        "kind": "text",
        "text": "Click Save instead",
        "created_at": text_clip.created_at,
    }

    q = GuidanceQueue()
    q.add(audio)
    q.add(text_clip)
    assert q.tracked_paths() == ["C:/tmp/a1.mp3"]

    drained = q.drain_to_delivered(now=100.0)
    assert [d["id"] for d in drained] == ["a1", "t1"]
    assert q.delivered_count == 1
    assert q.tracked_paths() == ["C:/tmp/a1.mp3"]


def test_text_input_lifecycle_and_mutual_exclusion() -> None:
    state = SessionState()
    assert state.can_open_text_input() is False
    assert state.begin_text_input() is False

    state.activate_session(task="Opening app")
    assert state.can_open_text_input() is True
    assert state.begin_text_input() is True
    assert state.text_input_open is True
    assert state.should_stop_input() is True
    assert state.can_record_guidance() is False
    assert state.can_open_text_input() is True  # F7 can toggle closed
    assert state.begin_text_input() is False
    assert state.visual_status()["mode"] == "typing_text"
    assert state.snapshot()["text_input_open"] is True
    assert state.is_idle_expired(0.0, 0.0) is False

    # Recording cannot start while text popup is open
    assert state.can_record_guidance() is False

    # Cancel (None or whitespace) clears without queuing
    assert state.finish_text_input("   ") is None
    assert state.text_input_open is False
    assert state.pending_count() == 0
    assert state.can_record_guidance() is True

    # Cannot open text input during audio/video recording or encoding
    assert state.begin_recording("audio") is True
    assert state.can_open_text_input() is False
    assert state.begin_text_input() is False
    state.begin_encoding()
    assert state.can_open_text_input() is False
    assert state.begin_text_input() is False
    state.finish_recording(None)
    assert state.can_open_text_input() is True

    # Submit enqueues inline text and clears cancelled_by_user
    state.cancel_current_task()
    assert state.begin_text_input() is True
    clip = state.finish_text_input("  Switch to dark mode  ")
    assert clip is not None
    assert clip.kind == "text"
    assert clip.text == "Switch to dark mode"
    assert state.cancelled_by_user is False
    assert state.pending_count() == 1
    assert state.visual_status()["mode"] == "steering_queued"


def test_text_input_guards_wait_and_esc_resume() -> None:
    state = SessionState()
    state.activate_session()

    # Submit while guard_action is waiting -> interrupts with text-only message
    assert state.begin_text_input() is True
    out: list[dict | None] = []

    def _guard_caller() -> None:
        out.append(state.guard_action(wait_recording_timeout=5.0))

    t = threading.Thread(target=_guard_caller)
    t.start()
    time.sleep(0.06)
    assert t.is_alive()
    state.finish_text_input("Stop and open Notepad")
    t.join(timeout=2.0)
    assert not t.is_alive()
    blocker = out[0]
    assert blocker is not None
    assert blocker["reason"] == "user_interrupted_with_guidance"
    assert "no read_file" in blocker["message"]
    assert blocker["pending_guidance"][0]["kind"] == "text"
    assert blocker["pending_guidance"][0]["text"] == "Stop and open Notepad"

    # Unread text blocks next action with text-only wording
    state.submit_text_guidance("Second order")
    b2 = state.guard_guidance_only()
    assert b2 is not None
    assert b2["reason"] == "pending_guidance_must_be_read_first"
    assert "no read_file" in b2["message"]

    # Esc cancel while guard_action is waiting -> resumes cleanly (returns None)
    assert state.begin_text_input() is True
    out_esc: list[dict | None] = []
    t_esc = threading.Thread(target=lambda: out_esc.append(state.guard_action(wait_recording_timeout=5.0)))
    t_esc.start()
    time.sleep(0.06)
    state.finish_text_input(None)
    t_esc.join(timeout=2.0)
    assert out_esc == [None]

    # Esc cancel still respects pause / guide_only
    state.set_paused(True)
    assert state.begin_text_input() is True
    out_paused: list[dict | None] = []
    t_p = threading.Thread(target=lambda: out_paused.append(state.guard_action(wait_recording_timeout=5.0)))
    t_p.start()
    time.sleep(0.06)
    state.finish_text_input(None)
    t_p.join(timeout=2.0)
    assert out_paused[0] is not None
    assert out_paused[0]["reason"] == "paused_by_user_f10"
    state.set_paused(False)

    state.set_guide_only(True)
    assert state.begin_text_input() is True
    out_go: list[dict | None] = []
    t_go = threading.Thread(target=lambda: out_go.append(state.guard_action(wait_recording_timeout=5.0, mutating=True)))
    t_go.start()
    time.sleep(0.06)
    state.finish_text_input(None)
    t_go.join(timeout=2.0)
    assert out_go[0] is not None
    assert out_go[0]["reason"] == "guide_only_mode"
    state.set_guide_only(False)

    # interruptible_wait resumes on Esc and wakes on submit
    assert state.begin_text_input() is True
    threading.Timer(0.05, lambda: state.finish_text_input(None)).start()
    res_esc = state.interruptible_wait(seconds=0.15)
    assert res_esc["status"] == "completed"

    assert state.begin_text_input() is True
    threading.Timer(0.05, lambda: state.finish_text_input("Wait no, click Cancel")).start()
    res_sub = state.interruptible_wait(seconds=2.0)
    assert res_sub["status"] == "interrupted_by_guidance"
    assert "no read_file" in res_sub["instruction"]
    assert res_sub["pending_guidance"][0]["text"] == "Wait no, click Cancel"


@pytest.mark.asyncio
async def test_wait_for_guidance_with_text_submit_and_grace_timeout() -> None:
    state = SessionState()
    state.activate_session()

    assert state.begin_text_input() is True
    in_prog = state.wait_for_guidance(timeout_sec=0.05, recording_grace_sec=0.05)
    assert in_prog["status"] == "recording_in_progress"
    assert in_prog["recording_mode"] == "text"
    assert "typing text steering" in in_prog["instruction"]

    in_prog_async = await state.wait_for_guidance_async(timeout_sec=0.05, recording_grace_sec=0.05)
    assert in_prog_async["status"] == "recording_in_progress"
    assert in_prog_async["recording_mode"] == "text"

    threading.Timer(0.05, lambda: state.finish_text_input("Open Settings")).start()
    got = await state.wait_for_guidance_async(timeout_sec=2.0)
    assert got["status"] == "guidance_received"
    assert "no read_file" in got["instruction"]
    assert got["pending_guidance"][0]["kind"] == "text"
    assert got["pending_guidance"][0]["text"] == "Open Settings"


def test_text_input_layout_geometry() -> None:
    std = compute_text_input_layout({"left": 0, "top": 0, "width": 1920, "height": 1040})
    assert std.width == 680
    assert std.height == 114
    assert std.x == (1920 - 680) // 2
    assert std.y == int(1040 * 0.20)
    assert std.edit_w > 600 and std.edit_h > 40

    narrow = compute_text_input_layout({"left": 100, "top": 50, "width": 360, "height": 400})
    assert narrow.width == 344
    assert narrow.x >= 108
    assert narrow.x + narrow.width <= 100 + 360 - 8

    neg = compute_text_input_layout({"left": -1920, "top": -100, "width": 1920, "height": 1080})
    assert neg.x == -1920 + (1920 - 680) // 2
    assert neg.y >= -100 + 48


def test_border_appearance_typing_text_states() -> None:
    normal = resolve_border_appearance({"mode": "typing_text"})
    assert normal.color_hex == "#06B6D4"
    assert normal.badge_bg_hex == "#0E7490"
    assert normal.border_px == 6
    assert normal.badge == "TYPING STEERING"
    assert normal.hints == "Enter Send · Shift+Enter Newline · Esc Cancel · Shift+F10 Stop · Ctrl+Shift+F10 Exit"

    combos = resolve_border_appearance(
        {
            "mode": "typing_text",
            "paused": True,
            "guide_only": True,
            "tts_muted": True,
            "overlay_exclude_capture": True,
        }
    )
    assert combos.badge == "TYPING STEERING · PAUSED · GUIDE ONLY · MUTED · LOCAL ONLY"

    custom = resolve_border_appearance({"mode": "ready"}, key_text="ctrl+space")
    assert custom.hints.startswith("Ctrl+SPACE Text · ")


def test_hotkey_manager_text_binding_and_callbacks(tmp_path: Path) -> None:
    calls: list[str] = []
    cfg = _make_config(tmp_path)
    state = SessionState()
    state.activate_session()
    recorder = MagicMock()
    mgr = HotkeyManager(
        recorder=recorder,
        state=state,
        config=cfg,
        on_record_start=lambda: calls.append("cancel_speech"),
        on_text_toggle=lambda: calls.append("toggle_text"),
    )

    assert mgr._match_binding(0x76, frozenset()) == "text"
    assert mgr.should_intercept_action("text") is True

    mgr._handle_command("down", "text")
    assert calls == ["cancel_speech", "toggle_text"]

    # Pressing F7 while already open calls on_text_toggle without cancelling speech again
    calls.clear()
    assert state.begin_text_input() is True
    assert mgr.should_intercept_action("text") is True
    assert mgr.should_intercept_action("audio") is False
    assert mgr.should_intercept_action("video") is False
    mgr._handle_command("down", "text")
    assert calls == ["toggle_text"]
    state.finish_text_input(None)

    # Custom key_text
    cfg_custom = _make_config(tmp_path, key_text="shift+f7")
    mgr_custom = HotkeyManager(recorder=recorder, state=state, config=cfg_custom)
    assert mgr_custom._match_binding(0x76, frozenset({"shift"})) == "text"
    assert mgr_custom._match_binding(0x76, frozenset()) is None

    # Stop with pending text clip (no file path) succeeds cleanly
    state.submit_text_guidance("drop me")
    mgr._handle_command("down", "stop")
    assert state.pending_count() == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 popup test")
def test_text_input_popup_open_and_close_smoke(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    state = SessionState()
    state.activate_session()
    popup = TextInputPopup(state=state, config=cfg)
    try:
        assert popup.open() is True
        assert popup.is_open is True
        assert state.text_input_open is True
        assert state.visual_status()["mode"] == "typing_text"
        popup.close()
        assert popup.is_open is False
        assert state.text_input_open is False
    finally:
        popup.close()
