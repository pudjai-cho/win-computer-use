"""Tests for HotkeyManager modifier parsing, disambiguation, toggle/hold modes, and stop/cancel."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from skydive_mcp.config import SkydiveConfig
from skydive_mcp.media.hotkeys import HotkeyManager, HotkeySpec, parse_hotkey_spec
from skydive_mcp.state import GuidanceClip, SkydiveState


def _make_manager(
    tmp_path: Path,
    *,
    recording_mode: str = "toggle",
    key_audio: str = "f8",
    key_video: str = "f9",
    key_pause: str = "f10",
    key_stop: str = "shift+f10",
    on_stop=None,
) -> tuple[HotkeyManager, MagicMock, SkydiveState]:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cfg = SkydiveConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
        key_audio=key_audio,
        key_video=key_video,
        key_pause=key_pause,
        key_stop=key_stop,
        recording_mode=recording_mode,
    )
    state = SkydiveState()
    state.activate_session()
    recorder = MagicMock()
    mgr = HotkeyManager(recorder=recorder, state=state, config=cfg, on_stop=on_stop)
    return mgr, recorder, state


def test_parse_hotkey_spec_single_combo_and_fallback() -> None:
    assert parse_hotkey_spec("f8", 0x77) == HotkeySpec(0x77, frozenset())
    assert parse_hotkey_spec("shift+f10", 0x79) == HotkeySpec(0x79, frozenset({"shift"}))
    assert parse_hotkey_spec("ctrl+shift+f10", 0x79) == HotkeySpec(
        0x79, frozenset({"ctrl", "shift"})
    )
    assert parse_hotkey_spec("invalid++", 0x7B, frozenset({"shift"})) == HotkeySpec(
        0x7B, frozenset({"shift"})
    )


def test_match_binding_disambiguates_modifiers_and_custom_stop(tmp_path: Path) -> None:
    mgr, _rec, _state = _make_manager(tmp_path)
    assert mgr._match_binding(0x79, frozenset({"shift"})) == "stop"
    assert mgr._match_binding(0x79, frozenset()) == "pause"
    assert mgr._match_binding(0x77, frozenset()) == "audio"
    assert mgr._match_binding(0x77, frozenset({"ctrl"})) is None
    assert mgr._match_binding(0x78, frozenset()) == "video"

    mgr_f12, _rec2, _state2 = _make_manager(tmp_path, key_stop="f12")
    assert mgr_f12._match_binding(0x7B, frozenset()) == "stop"
    assert mgr_f12._match_binding(0x79, frozenset()) == "pause"


def test_toggle_mode_starts_stops_and_does_not_hijack_other_mode(tmp_path: Path) -> None:
    mgr, recorder, state = _make_manager(tmp_path, recording_mode="toggle")

    # First F8 tap starts audio
    mgr._handle_command("toggle", "audio")
    recorder.start.assert_called_once_with("audio")
    assert state.begin_recording("audio") is True

    # Tapping F9 while audio is active is ignored
    mgr._handle_command("toggle", "video")
    recorder.start.assert_called_once_with("audio")
    recorder.stop.assert_not_called()

    # Second F8 tap stops audio
    mgr._handle_command("toggle", "audio")
    recorder.stop.assert_called_once_with()
    state.finish_recording(None)

    # First F9 tap starts video
    mgr._handle_command("toggle", "video")
    assert recorder.start.call_args_list[-1].args == ("video",)


def test_hold_mode_down_starts_and_up_stops(tmp_path: Path) -> None:
    mgr, recorder, _state = _make_manager(tmp_path, recording_mode="hold")
    mgr._handle_command("down", "audio")
    recorder.start.assert_called_once_with("audio")
    mgr._handle_command("up", "audio")
    recorder.stop.assert_called_once_with()


def test_stop_command_aborts_cancels_deletes_pending_and_keeps_session_active(
    tmp_path: Path,
) -> None:
    stopped_cb = MagicMock()
    mgr, recorder, state = _make_manager(tmp_path, on_stop=stopped_cb)

    clip_path = tmp_path / "recordings" / "unread.mp3"
    clip_path.write_bytes(b"audio")
    state.finish_recording(
        GuidanceClip(
            id="u1",
            kind="audio",
            path=str(clip_path.resolve()),
            duration_sec=2.0,
            created_at="2026-12-25T12:00:00+00:00",
        )
    )
    state.set_paused(True)

    mgr._handle_command("down", "stop")

    recorder.abort.assert_called_once_with()
    stopped_cb.assert_called_once_with()
    assert state.session_active is True
    assert state.cancelled_by_user is True
    assert state.paused is False
    assert state.pending_count() == 0
    assert not clip_path.exists()
    assert state.visual_status()["mode"] == "stopped"


def test_hotkey_manager_start_and_stop_cleans_up_threads_and_hook(tmp_path: Path) -> None:
    mgr, _recorder, _state = _make_manager(tmp_path)
    for _ in range(2):
        assert mgr.start() is True
        assert mgr.is_running is True
        assert mgr._hook_handle != 0
        mgr.stop()
        assert mgr.is_running is False
        assert mgr._hook_handle == 0
        assert mgr._hook_thread is None
        assert mgr._worker_thread is None

