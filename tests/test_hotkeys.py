"""Tests for HotkeyManager modifier parsing, disambiguation, toggle/hold modes, and stop/cancel."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media.hotkeys import (
    WM_KEYDOWN,
    HotkeyManager,
    HotkeySpec,
    parse_hotkey_spec,
)
from win_computer_use_mcp.state import GuidanceClip, SessionState


def _make_manager(
    tmp_path: Path,
    *,
    recording_mode: str = "toggle",
    key_text: str = "f7",
    key_audio: str = "f8",
    key_video: str = "f9",
    key_pause: str = "f10",
    key_stop: str = "shift+f10",
    key_exit: str = "ctrl+shift+f10",
    key_mute: str = "shift+f8",
    key_history: str = "shift+f9",
    key_share: str = "ctrl+shift+f9",
    enable_share_hotkey: bool = False,
    on_stop=None,
    on_exit=None,
    on_record_start=None,
    on_mute_toggle=None,
    on_share_toggle=None,
) -> tuple[HotkeyManager, MagicMock, SessionState]:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cfg = ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
        key_text=key_text,
        key_audio=key_audio,
        key_video=key_video,
        key_pause=key_pause,
        key_stop=key_stop,
        key_exit=key_exit,
        key_mute=key_mute,
        key_history=key_history,
        key_share=key_share,
        enable_share_hotkey=enable_share_hotkey,
        recording_mode=recording_mode,
    )
    state = SessionState()
    state.activate_session()
    recorder = MagicMock()
    mgr = HotkeyManager(
        recorder=recorder,
        state=state,
        config=cfg,
        on_stop=on_stop,
        on_exit=on_exit,
        on_record_start=on_record_start,
        on_mute_toggle=on_mute_toggle,
        on_share_toggle=on_share_toggle,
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
    assert mgr._match_binding(0x76, frozenset()) == "text"
    assert mgr._match_binding(0x77, frozenset()) == "audio"
    assert mgr._match_binding(0x77, frozenset({"shift"})) == "mute"
    assert mgr._match_binding(0x77, frozenset({"ctrl"})) is None
    assert mgr._match_binding(0x78, frozenset()) == "video"
    assert mgr._match_binding(0x78, frozenset({"shift"})) == "history"
    assert mgr._match_binding(0x78, frozenset({"ctrl", "shift"})) is None

    mgr_share_on, _rec_share, _state_share = _make_manager(
        tmp_path, enable_share_hotkey=True
    )
    assert mgr_share_on._match_binding(0x78, frozenset({"ctrl", "shift"})) == "share"

    mgr_f12, _rec2, _state2 = _make_manager(
        tmp_path, key_text="f6", key_stop="f12", key_mute="f7", key_history="shift+f7"
    )
    assert mgr_f12._match_binding(0x75, frozenset()) == "text"
    assert mgr_f12._match_binding(0x7B, frozenset()) == "stop"
    assert mgr_f12._match_binding(0x79, frozenset()) == "pause"
    assert mgr_f12._match_binding(0x79, frozenset({"ctrl", "shift"})) == "exit"
    assert mgr_f12._match_binding(0x76, frozenset()) == "mute"
    assert mgr_f12._match_binding(0x76, frozenset({"shift"})) == "history"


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


def test_recording_hotkeys_active_in_session_and_blocked_when_inactive_or_encoding(
    tmp_path: Path,
) -> None:
    mgr, recorder, state = _make_manager(tmp_path, recording_mode="toggle")

    # Orange working state (idle or inside track_working): all hotkeys stay intercepted.
    assert state.visual_status()["mode"] == "working"
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True
    assert mgr.should_intercept_action("pause") is True
    assert mgr.should_intercept_action("stop") is True
    assert mgr.should_intercept_action("exit") is True

    with state.track_working("click"):
        assert mgr.should_intercept_action("audio") is True
        assert mgr.should_intercept_action("video") is True
        mgr._handle_command("toggle", "audio")
        recorder.start.assert_called_once_with("audio")
        assert state.begin_recording("audio") is True
        # Active recording can always be stopped.
        mgr._handle_command("toggle", "audio")
        recorder.stop.assert_called_once_with()

    # During encoding, starting a new recording is blocked.
    state.begin_encoding()
    assert mgr.should_intercept_action("audio") is False
    assert mgr.should_intercept_action("video") is False
    assert mgr.should_intercept_action("pause") is True
    assert mgr.should_intercept_action("stop") is True
    assert mgr.should_intercept_action("exit") is True
    state.finish_recording(None)

    # After Shift+F10 stop -> STOPPED (green), F8/F9 remain active.
    mgr._handle_command("down", "stop")
    assert state.visual_status()["mode"] == "stopped"
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True

    # Steering queued state allows additional F8/F9 recordings.
    state.finish_recording(
        GuidanceClip(
            id="q1",
            kind="audio",
            path=str((tmp_path / "recordings" / "q1.mp3").resolve()),
            duration_sec=1.0,
            created_at="2026-12-26T00:00:00+00:00",
        )
    )
    assert state.visual_status()["mode"] == "steering_queued"
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True

    # Explicit ready state allows F8/F9.
    state.drain_pending()
    state.set_visual_activity("ready")
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True
    assert mgr.should_intercept_action("exit") is True

    # Paused state allows F8/F9 and stays paused after saving the clip.
    state.set_paused(True)
    assert mgr.should_intercept_action("audio") is True
    assert mgr.should_intercept_action("video") is True
    assert mgr.should_intercept_action("exit") is True
    recorder.reset_mock()
    mgr._handle_command("toggle", "audio")
    recorder.start.assert_called_once_with("audio")
    assert state.begin_recording("audio") is True
    state.finish_recording(
        GuidanceClip(
            id="p1",
            kind="audio",
            path=str((tmp_path / "recordings" / "p1.mp3").resolve()),
            duration_sec=1.5,
            created_at="2026-12-26T00:00:01+00:00",
        )
    )
    assert state.paused is True
    assert state.pending_count() == 1
    assert state.visual_status()["mode"] == "paused"
    state.set_paused(False)
    assert state.visual_status()["mode"] == "steering_queued"

    # Inactive session blocks F8/F9.
    state.deactivate_session()
    assert mgr.should_intercept_action("audio") is False
    assert mgr.should_intercept_action("video") is False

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


def test_record_start_callback_fires_before_recorder_start_and_not_on_stop(
    tmp_path: Path,
) -> None:
    order: list[str] = []

    def _on_rec_start() -> None:
        order.append("cancel_speech")

    mgr, recorder, state = _make_manager(
        tmp_path, recording_mode="toggle", on_record_start=_on_rec_start
    )
    recorder.start.side_effect = lambda mode: order.append(f"rec_start:{mode}")

    # Toggle F8 start -> cancels speech BEFORE recorder.start
    mgr._handle_command("toggle", "audio")
    assert order == ["cancel_speech", "rec_start:audio"]
    assert state.begin_recording("audio") is True

    # Toggle F8 stop -> must NOT fire on_record_start again
    mgr._handle_command("toggle", "audio")
    assert order == ["cancel_speech", "rec_start:audio"]
    state.finish_recording(None)

    # Toggle F9 start -> cancels speech BEFORE recorder.start
    order.clear()
    mgr._handle_command("toggle", "video")
    assert order == ["cancel_speech", "rec_start:video"]

    # Hold mode down -> cancels speech BEFORE recorder.start
    order.clear()
    mgr_hold, rec_hold, _st_hold = _make_manager(
        tmp_path, recording_mode="hold", on_record_start=_on_rec_start
    )
    rec_hold.start.side_effect = lambda mode: order.append(f"rec_start:{mode}")
    mgr_hold._handle_command("down", "audio")
    assert order == ["cancel_speech", "rec_start:audio"]
    mgr_hold._handle_command("up", "audio")
    assert order == ["cancel_speech", "rec_start:audio"]


def test_mute_and_history_hotkeys_toggle_state_and_callback(tmp_path: Path) -> None:
    mute_calls: list[bool] = []
    mgr, recorder, state = _make_manager(
        tmp_path,
        on_mute_toggle=lambda m: mute_calls.append(m),
    )

    assert mgr.should_intercept_action("mute") is True
    assert mgr.should_intercept_action("history") is True
    assert state.tts_muted is False
    assert state.tts_history_visible is False

    mgr._handle_command("down", "mute")
    assert state.tts_muted is True
    assert mute_calls == [True]
    recorder.start.assert_not_called()

    mgr._handle_command("down", "mute")
    assert state.tts_muted is False
    assert mute_calls == [True, False]

    mgr._handle_command("down", "history")
    assert state.tts_history_visible is True
    mgr._handle_command("down", "history")
    assert state.tts_history_visible is False


def test_share_hotkey_toggles_state_and_callback(tmp_path: Path) -> None:
    disabled_calls: list[bool] = []
    mgr_disabled, rec_disabled, st_disabled = _make_manager(
        tmp_path,
        on_share_toggle=lambda local_only: disabled_calls.append(local_only),
    )

    assert mgr_disabled.should_intercept_action("share") is False
    assert (
        mgr_disabled._handle_hook_key(
            WM_KEYDOWN, 0x78, 0, lambda: frozenset({"ctrl", "shift"})
        )
        is False
    )
    mgr_disabled._handle_command("down", "share")
    assert st_disabled.overlay_exclude_capture is False
    assert disabled_calls == []
    rec_disabled.start.assert_not_called()

    share_calls: list[bool] = []
    mgr, recorder, state = _make_manager(
        tmp_path,
        enable_share_hotkey=True,
        on_share_toggle=lambda local_only: share_calls.append(local_only),
    )

    assert mgr.should_intercept_action("share") is True
    assert state.overlay_exclude_capture is False

    mgr._handle_command("down", "share")
    assert state.overlay_exclude_capture is True
    assert share_calls == [True]
    recorder.start.assert_not_called()

    mgr._handle_command("down", "share")
    assert state.overlay_exclude_capture is False
    assert share_calls == [True, False]
