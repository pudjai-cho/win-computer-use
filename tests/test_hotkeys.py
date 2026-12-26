"""Tests for HotkeyManager modifier parsing, disambiguation, toggle/hold modes, and stop/cancel."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media.hotkeys import HotkeyManager, HotkeySpec, parse_hotkey_spec
from win_computer_use_mcp.state import GuidanceClip, SessionState


def _make_manager(
    tmp_path: Path,
    *,
    recording_mode: str = "toggle",
    key_audio: str = "f8",
    key_video: str = "f9",
    key_pause: str = "f10",
    key_stop: str = "shift+f10",
    key_exit: str = "ctrl+shift+f10",
    on_stop=None,
    on_exit=None,
) -> tuple[HotkeyManager, MagicMock, SessionState]:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cfg = ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
        key_audio=key_audio,
        key_video=key_video,
        key_pause=key_pause,
        key_stop=key_stop,
        key_exit=key_exit,
        recording_mode=recording_mode,
    )
    state = SessionState()
    state.activate_session()
    recorder = MagicMock()
    mgr = HotkeyManager(
        recorder=recorder, state=state, config=cfg, on_stop=on_stop, on_exit=on_exit
    )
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
    assert mgr._match_binding(0x79, frozenset({"ctrl", "shift"})) == "exit"
    assert mgr._match_binding(0x79, frozenset({"shift"})) == "stop"
    assert mgr._match_binding(0x79, frozenset()) == "pause"
    assert mgr._match_binding(0x77, frozenset()) == "audio"
    assert mgr._match_binding(0x77, frozenset({"ctrl"})) is None
    assert mgr._match_binding(0x78, frozenset()) == "video"

    mgr_f12, _rec2, _state2 = _make_manager(tmp_path, key_stop="f12")
    assert mgr_f12._match_binding(0x7B, frozenset()) == "stop"
    assert mgr_f12._match_binding(0x79, frozenset()) == "pause"
    assert mgr_f12._match_binding(0x79, frozenset({"ctrl", "shift"})) == "exit"


def test_toggle_mode_starts_stops_and_does_not_hijack_other_mode(tmp_path: Path) -> None:
    mgr, recorder, state = _make_manager(tmp_path, recording_mode="toggle")
    state.set_visual_activity("ready")

    mgr._handle_command("toggle", "audio")
    recorder.start.assert_called_once_with("audio")
    assert state.begin_recording("audio") is True

    mgr._handle_command("toggle", "video")
    recorder.start.assert_called_once_with("audio")
    recorder.stop.assert_not_called()

    mgr._handle_command("toggle", "audio")
    recorder.stop.assert_called_once_with()
    state.finish_recording(None)

    mgr._handle_command("toggle", "video")
    assert recorder.start.call_args_list[-1].args == ("video",)


def test_hold_mode_down_starts_and_up_stops(tmp_path: Path) -> None:
    mgr, recorder, state = _make_manager(tmp_path, recording_mode="hold")
    state.set_visual_activity("ready")
    mgr._handle_command("down", "audio")
    recorder.start.assert_called_once_with("audio")
    mgr._handle_command("up", "audio")
    recorder.stop.assert_called_once_with()


def test_recording_hotkeys_gated_to_listening_ready_or_stopped(tmp_path: Path) -> None:
    mgr, recorder, state = _make_manager(tmp_path, recording_mode="toggle")

    # Orange working state: F8/F9 pass through, F10, Shift+F10, and Ctrl+Shift+F10 stay intercepted.
    assert state.visual_status()["mode"] == "working"
    assert mgr.should_intercept_action("audio") is False
    assert mgr.should_intercept_action("video") is False
    assert mgr.should_intercept_action("pause") is True
    assert mgr.should_intercept_action("stop") is True
    assert mgr.should_intercept_action("exit") is True

    mgr._handle_command("toggle", "audio")
    mgr._handle_command("down", "audio")
    recorder.start.assert_not_called()

    # After Shift+F10 stop -> STOPPED (green), F8/F9 become active.
    mgr._handle_command("down", "stop")
    assert state.visual_status()["mode"] == "stopped"
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True

    mgr._handle_command("toggle", "audio")
    recorder.start.assert_called_once_with("audio")
    assert state.begin_recording("audio") is True

    # Even if listening is cleared while recording, stopping the active recording works.
    state.clear_cancel()
    assert mgr.should_intercept_action("audio") is True
    mgr._handle_command("toggle", "audio")
    recorder.stop.assert_called_once_with()
    state.finish_recording(None)

    # Back in working without cancel/ready/listening: F8/F9 pass through again.
    assert mgr.should_intercept_action("audio") is False

    # Explicit ready state allows F8/F9.
    state.set_visual_activity("ready")
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True
    assert mgr.should_intercept_action("exit") is True

    # Paused state blocks starting new recordings, but exit stays intercepted.
    state.set_paused(True)
    assert mgr.should_intercept_action("audio") is False
    assert mgr.should_intercept_action("exit") is True
    state.set_paused(False)

    # Active hold recording can always be released to stop.
    mgr_hold, rec_hold, st_hold = _make_manager(tmp_path, recording_mode="hold")
    assert st_hold.begin_recording("video") is True
    mgr_hold._handle_command("up", "video")
    rec_hold.stop.assert_called_once_with()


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


def test_exit_command_invokes_callback_or_deactivates_state(tmp_path: Path) -> None:
    exited_cb = MagicMock()
    mgr, recorder, state = _make_manager(tmp_path, on_exit=exited_cb)
    mgr._handle_command("down", "exit")
    exited_cb.assert_called_once_with()
    assert state.session_active is True  # delegated to callback
    recorder.abort.assert_not_called()

    mgr_no_cb, rec_no_cb, st_no_cb = _make_manager(tmp_path)
    st_no_cb.finish_recording(
        GuidanceClip(
            id="e1",
            kind="audio",
            path=str((tmp_path / "recordings" / "exit.mp3").resolve()),
            duration_sec=1.0,
            created_at="2026-12-25T12:00:00+00:00",
        )
    )
    mgr_no_cb._handle_command("down", "exit")
    assert st_no_cb.session_active is False
    assert st_no_cb.ended_by_user is True
    assert st_no_cb.pending_count() == 0
    rec_no_cb.abort.assert_called_once_with()


def test_exit_self_stop_from_worker_allows_clean_restart(tmp_path: Path) -> None:
    import threading

    done = threading.Event()
    mgr_box: list[HotkeyManager] = []

    def _on_exit() -> None:
        mgr_box[0].stop()
        done.set()

    mgr, _recorder, _state = _make_manager(tmp_path, on_exit=_on_exit)
    mgr_box.append(mgr)

    assert mgr.start() is True
    mgr._cmd_queue.put_nowait(("down", "exit"))
    assert done.wait(timeout=2.0) is True
    deadline = threading.Event()
    deadline.wait(0.05)
    assert mgr.is_running is False
    assert mgr._hook_handle == 0

    # Restart cleanly after self-stop from worker thread.
    assert mgr.start() is True
    assert mgr.is_running is True
    mgr.stop()
    assert mgr.is_running is False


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
