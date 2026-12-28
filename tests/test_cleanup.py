"""Tests for orphan sweeping, session lifecycle cleanup, and background TTL watchdog."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock

from win_computer_use_mcp.app import (
    AppContext,
    cleanup_read_clips,
    ensure_session_active,
    stop_session,
    sweep_orphaned_recordings,
)
from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media import HotkeyManager, MediaRecorder, WindowsTTS
from win_computer_use_mcp.media.recorder import _ActiveSession
from win_computer_use_mcp.state import GuidanceClip, SessionState
from win_computer_use_mcp.win32 import HighlightManager, WindowsOCR, WindowsUIA


def _make_app(
    recordings_dir: Path,
    *,
    auto_delete_after_read: bool = True,
    auto_delete_delivered_ttl_sec: float = 45.0,
    session_idle_timeout_sec: float = 300.0,
    watchdog_poll_sec: float = 0.05,
) -> AppContext:
    recordings_dir.mkdir(parents=True, exist_ok=True)
    config = ComputerUseConfig(
        recordings_dir=recordings_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
        auto_delete_after_read=auto_delete_after_read,
        auto_delete_delivered_ttl_sec=auto_delete_delivered_ttl_sec,
        session_idle_timeout_sec=session_idle_timeout_sec,
    )
    state = SessionState()
    recorder = MediaRecorder(config=config, state=state)
    hotkeys = HotkeyManager(recorder=recorder, state=state, config=config)
    return AppContext(
        config=config,
        state=state,
        recorder=recorder,
        hotkeys=hotkeys,
        tts=WindowsTTS(),
        uia=WindowsUIA(),
        ocr=WindowsOCR(),
        highlights=HighlightManager(),
        border=None,
        _watchdog_poll_sec=watchdog_poll_sec,
    )


def _clip(path: Path, clip_id: str, kind: str = "audio") -> GuidanceClip:
    return GuidanceClip(
        id=clip_id,
        kind=kind,  # type: ignore[arg-type]
        path=str(path.resolve()),
        duration_sec=1.0,
        created_at="2026-12-25T12:00:00+00:00",
    )


def test_sweep_orphaned_recordings_preserves_tracked_and_active(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir)
    pending_file = rec_dir / "pending.mp3"
    delivered_file = rec_dir / "delivered.mp4"
    active_wav = rec_dir / "_tmp_active.wav"
    active_mp4 = rec_dir / "active.mp4"
    orphan_mp3 = rec_dir / "orphan.mp3"
    stale_tmp = rec_dir / "_tmp_stale.wav"
    for f in (pending_file, delivered_file, active_wav, active_mp4, orphan_mp3, stale_tmp):
        f.write_bytes(b"data")

    app.state.finish_recording(_clip(delivered_file, "d1", "video"))
    app.state.drain_pending()
    app.state.finish_recording(_clip(pending_file, "p1", "audio"))

    session = _ActiveSession(
        mode="video",
        clip_id="enc",
        start_time=time.monotonic(),
        temp_wav=active_wav,
        temp_video=None,
        final_path=active_mp4,
        monitor=None,
    )
    app.recorder._encoding = session

    swept = sweep_orphaned_recordings(app, include_temp=True)
    assert [Path(p).name for p in swept] == ["orphan.mp3"]
    assert pending_file.exists()
    assert delivered_file.exists()
    assert active_wav.exists()
    assert active_mp4.exists()
    assert stale_tmp.exists()

    app.recorder._encoding = None
    swept2 = sweep_orphaned_recordings(app, include_temp=True)
    assert {Path(p).name for p in swept2} == {"active.mp4", "_tmp_active.wav", "_tmp_stale.wav"}
    assert not stale_tmp.exists()
    assert not active_wav.exists()
    assert not active_mp4.exists()
    assert pending_file.exists() and delivered_file.exists()


def test_sweep_orphaned_recordings_respects_auto_delete_flag(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir, auto_delete_after_read=False)
    orphan = rec_dir / "keep_me.mp3"
    orphan.write_bytes(b"data")

    assert sweep_orphaned_recordings(app, include_temp=True) == []
    assert orphan.exists()


def test_session_start_and_stop_sweep_orphaned_clips(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir)
    old_orphan = rec_dir / "old_orphan.mp3"
    old_orphan.write_bytes(b"data")

    try:
        assert ensure_session_active(app) is True
        assert not old_orphan.exists()

        stray_clip = rec_dir / "stray_clip.mp4"
        stray_tmp = rec_dir / "_tmp_stray.mp4"
        stray_clip.write_bytes(b"data")
        stray_tmp.write_bytes(b"data")

        res = stop_session(app, cleanup_clips=True)
        assert res["session_active"] is False
        assert not stray_clip.exists()
        assert not stray_tmp.exists()
        deleted_names = {Path(p).name for p in res["deleted"]}
        assert {"stray_clip.mp4", "_tmp_stray.mp4"} <= deleted_names
    finally:
        stop_session(app, cleanup_clips=True)
        app.ocr.close()
        app.tts.close()
        app.uia.close()


def test_background_watchdog_cleans_expired_delivered_clips(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(
        rec_dir,
        auto_delete_delivered_ttl_sec=0.1,
        session_idle_timeout_sec=300.0,
        watchdog_poll_sec=0.04,
    )
    delivered = rec_dir / "delivered_bg.mp3"

    try:
        ensure_session_active(app)
        delivered.write_bytes(b"data")
        app.state.finish_recording(_clip(delivered, "bg1", "audio"))
        app.state.drain_pending()
        assert delivered.exists()

        deadline = time.monotonic() + 2.0
        while delivered.exists() and time.monotonic() < deadline:
            time.sleep(0.03)

        assert not delivered.exists()
        assert app.state.snapshot()["delivered_count"] == 0
    finally:
        stop_session(app, cleanup_clips=True)
        app.ocr.close()
        app.tts.close()
        app.uia.close()


def test_stop_session_isolates_component_failures(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir)
    mock_border = MagicMock()
    app.border = mock_border
    app.recorder.abort = MagicMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    app.hotkeys.stop = MagicMock()  # type: ignore[method-assign]
    app.highlights.clear = MagicMock()  # type: ignore[method-assign]

    try:
        app.state.activate_session()
        res = stop_session(app, cleanup_clips=False)
        assert res["session_active"] is False
        assert app.state.session_active is False
        app.hotkeys.stop.assert_called_once_with()
        app.highlights.clear.assert_called_once_with()
        mock_border.stop.assert_called_once_with()
    finally:
        app.ocr.close()
        app.tts.close()
        app.uia.close()


def test_cleanup_read_clips_scales_ttl_by_duration(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir, auto_delete_delivered_ttl_sec=0.05)
    short_file = rec_dir / "short.mp3"
    long_file = rec_dir / "long.mp4"
    short_file.write_bytes(b"short")
    long_file.write_bytes(b"long")

    try:
        app.state.finish_recording(
            GuidanceClip(
                id="short1",
                kind="audio",
                path=str(short_file.resolve()),
                duration_sec=5.0,
                created_at="2026-12-25T12:00:00+00:00",
            )
        )
        app.state.finish_recording(
            GuidanceClip(
                id="long1",
                kind="video",
                path=str(long_file.resolve()),
                duration_sec=120.0,
                created_at="2026-12-25T12:00:00+00:00",
            )
        )
        app.state.drain_pending()
        time.sleep(0.08)

        deleted = cleanup_read_clips(app, min_age_sec=0.05)
        assert [Path(p).name for p in deleted] == ["short.mp3"]
        assert not short_file.exists()
        assert long_file.exists()

        forced = cleanup_read_clips(app, min_age_sec=0.0, force=True)
        assert [Path(p).name for p in forced] == ["long.mp4"]
        assert not long_file.exists()
    finally:
        app.ocr.close()
        app.tts.close()
        app.uia.close()


def test_watchdog_keeps_active_tasks_paused_and_pending_alive(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(
        rec_dir,
        auto_delete_after_read=False,
        session_idle_timeout_sec=0.08,
        watchdog_poll_sec=0.03,
    )
    try:
        ensure_session_active(app)
        app.state.set_tasks([{"title": "Long step", "status": "in_progress"}])
        time.sleep(0.18)
        assert app.state.session_active is True
        assert app.state.tasks() == [{"title": "Long step", "status": "in_progress"}]

        app.state.set_tasks([{"title": "Long step", "status": "done"}])
        app.state.set_paused(True)
        time.sleep(0.18)
        assert app.state.session_active is True

        app.state.set_paused(False)
        app.state.finish_recording(_clip(rec_dir / "q.mp3", "q1", "audio"))
        time.sleep(0.18)
        assert app.state.session_active is True

        app.state.drain_pending()
        # After a new clip arrives and clears the previous done list, working uses the long cap.
        time.sleep(0.15)
        assert app.state.session_active is True

        app.state.set_visual_activity("ready")
        deadline = time.monotonic() + 1.5
        while app.state.session_active and time.monotonic() < deadline:
            time.sleep(0.03)
        assert app.state.session_active is False
    finally:
        stop_session(app, cleanup_clips=True)
        app.ocr.close()
        app.tts.close()
        app.uia.close()


def test_ensure_session_active_retries_stopped_border(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    app = _make_app(rec_dir, session_idle_timeout_sec=300.0)
    app.config = ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=True,
        beeps_enabled=False,
        session_idle_timeout_sec=300.0,
    )
    mock_border = MagicMock()
    mock_border.is_running = False
    mock_border.start.return_value = True
    mock_border.startup_error = None
    app.border = mock_border
    try:
        assert ensure_session_active(app) is True
        assert mock_border.start.call_count == 1
        assert ensure_session_active(app) is False
        assert mock_border.start.call_count == 2

        mock_border.is_running = True
        assert ensure_session_active(app) is False
        assert mock_border.start.call_count == 2
    finally:
        stop_session(app, cleanup_clips=True)
        app.ocr.close()
        app.tts.close()
        app.uia.close()
