"""Tests for FFmpeg encoding, muxing (no audio truncation), audio dBFS stats, and clip cleanup."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

from win_computer_use_mcp.media.ffmpeg import (
    compute_even_dimensions,
    delete_recording_files,
    encode_wav_to_mp3,
    mux_video_and_audio,
    prune_recordings,
    sweep_recordings_dir,
)
from win_computer_use_mcp.media.recorder import compute_audio_stats, rms_to_meter_level

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"


def _make_wav(path: Path, samplerate: int = 16000, duration_sec: float = 0.5) -> None:
    t = np.linspace(0, duration_sec, int(samplerate * duration_sec), endpoint=False)
    samples = (np.sin(2 * np.pi * 440.0 * t) * 10000).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(samplerate)
        wf.writeframes(samples.tobytes())


def test_compute_audio_stats_silence_and_signal() -> None:
    peak_db, rms_db, silent = compute_audio_stats(0, 0.0, 0, silence_threshold_db=-50.0)
    assert peak_db == -96.0 and rms_db == -96.0 and silent is True

    peak_q, _rms_q, silent_q = compute_audio_stats(10, 100.0 * 1000, 1000, silence_threshold_db=-50.0)
    assert peak_q < -50.0 and silent_q is True

    # Amplitude 10000 / 32768 ~= -10.3 dBFS
    samples = np.full(1000, 10000, dtype=np.float64)
    peak_s, rms_s, silent_s = compute_audio_stats(
        10000, float(np.dot(samples, samples)), 1000, silence_threshold_db=-50.0
    )
    assert -11.0 <= peak_s <= -9.5
    assert -11.0 <= rms_s <= -9.5
    assert silent_s is False

    # Near full-scale sample rounds to 0.0 dBFS without returning -0.0
    peak_fs, rms_fs, silent_fs = compute_audio_stats(
        32767, float(32767 * 32767 * 100), 100, silence_threshold_db=-50.0
    )
    assert peak_fs == 0.0 and math.copysign(1.0, peak_fs) > 0
    assert rms_fs == 0.0 and math.copysign(1.0, rms_fs) > 0
    assert silent_fs is False


def test_rms_to_meter_level_logarithmic_sensitivity() -> None:
    assert rms_to_meter_level(0.0) == 0.0
    assert rms_to_meter_level(-10.0) == 0.0
    # -60 dBFS ~= 32.77 -> below -56 dBFS floor
    assert rms_to_meter_level(32768.0 * (10.0 ** (-60.0 / 20.0))) == 0.0
    # -34 dBFS -> ~0.42 (much more responsive than old linear /6000)
    lv_34 = rms_to_meter_level(32768.0 * (10.0 ** (-34.0 / 20.0)))
    assert 0.38 <= lv_34 <= 0.46
    # -20 dBFS -> ~0.69 (yellow zone)
    lv_20 = rms_to_meter_level(32768.0 * (10.0 ** (-20.0 / 20.0)))
    assert 0.65 <= lv_20 <= 0.75
    # -4 dBFS -> 1.0 ceiling
    assert rms_to_meter_level(32768.0 * (10.0 ** (-4.0 / 20.0))) == 1.0
    assert rms_to_meter_level(25000.0) == 1.0
    # Monotonic across typical speech range
    assert 0.0 < lv_34 < lv_20 < 1.0


def test_compute_even_dimensions() -> None:
    w, h = compute_even_dimensions(1920, 1080, 1280)
    assert (w, h) == (1280, 720)
    assert w % 2 == 0 and h % 2 == 0

    w2, h2 = compute_even_dimensions(1365, 767, 1280)
    assert w2 % 2 == 0 and h2 % 2 == 0
    assert w2 <= 1280

    w3, h3 = compute_even_dimensions(801, 603, 1280)
    assert (w3, h3) == (800, 602)


def test_encode_wav_to_mp3_and_mux_mp4_preserves_full_audio(tmp_path: Path) -> None:
    wav = tmp_path / "sample.wav"
    mp3 = tmp_path / "sample.mp3"
    raw_mp4 = tmp_path / "raw.mp4"
    final_mp4 = tmp_path / "final.mp4"
    silent_mp4 = tmp_path / "silent.mp4"

    # Audio (1.5s) is intentionally longer than raw video (0.6s) to verify no -shortest truncation
    _make_wav(wav, duration_sec=1.5)
    encode_wav_to_mp3(FFMPEG, wav, mp3)
    assert mp3.exists() and mp3.stat().st_size > 1000

    width, height = 320, 180
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :, 0] = 200
    res = subprocess.run(
        [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", "5", "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an",
            str(raw_mp4),
        ],
        input=frame.tobytes() * 3,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", errors="replace")

    mux_video_and_audio(FFMPEG, raw_mp4, wav, final_mp4)
    assert final_mp4.exists() and final_mp4.stat().st_size > 1000

    probe = subprocess.run(
        [
            FFPROBE, "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,sample_rate,duration",
            "-of", "json", str(final_mp4),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream["codec_name"] == "aac"
    assert int(stream["sample_rate"]) == 44100
    assert float(stream["duration"]) >= 1.35

    mux_video_and_audio(FFMPEG, raw_mp4, None, silent_mp4)
    assert silent_mp4.exists() and silent_mp4.stat().st_size > 500


def test_prune_recordings_keeps_latest(tmp_path: Path) -> None:
    files: list[Path] = []
    base = time.time() - 100
    for i in range(5):
        p = tmp_path / f"clip_{i}.mp3"
        p.write_bytes(b"data")
        os.utime(p, (base + i * 10, base + i * 10))
        files.append(p)
    tmp_file = tmp_path / "_tmp_ignore.wav"
    tmp_file.write_bytes(b"tmp")

    removed = prune_recordings(tmp_path, max_clips=3)
    assert removed == 2
    assert not files[0].exists()
    assert not files[1].exists()
    assert all(p.exists() for p in files[2:])
    assert tmp_file.exists()


def test_delete_recording_files_safe_scope(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    mp3 = rec_dir / "a.mp3"
    mp4 = rec_dir / "b.mp4"
    txt = rec_dir / "notes.txt"
    outside = tmp_path / "outside.mp3"
    for f in (mp3, mp4, txt, outside):
        f.write_bytes(b"data")

    deleted = delete_recording_files([str(mp3), str(mp4), str(txt), str(outside)], rec_dir)
    assert len(deleted) == 2
    assert not mp3.exists() and not mp4.exists()
    assert txt.exists() and outside.exists()


def test_sweep_recordings_dir_respects_keep_paths_and_temp_flag(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    keep_mp3 = rec_dir / "keep.mp3"
    orphan_mp3 = rec_dir / "orphan.mp3"
    orphan_mp4 = rec_dir / "orphan.mp4"
    tmp_wav = rec_dir / "_tmp_stale.wav"
    tmp_mp4 = rec_dir / "_tmp_stale.mp4"
    note_txt = rec_dir / "notes.txt"
    subdir = rec_dir / "nested"
    subdir.mkdir()
    for f in (keep_mp3, orphan_mp3, orphan_mp4, tmp_wav, tmp_mp4, note_txt):
        f.write_bytes(b"data")

    swept = sweep_recordings_dir(rec_dir, keep_paths=[str(keep_mp3)], include_temp=False)
    assert len(swept) == 2
    assert keep_mp3.exists()
    assert not orphan_mp3.exists()
    assert not orphan_mp4.exists()
    assert tmp_wav.exists() and tmp_mp4.exists()
    assert note_txt.exists() and subdir.exists()

    swept_temp = sweep_recordings_dir(rec_dir, keep_paths=[str(keep_mp3)], include_temp=True)
    assert len(swept_temp) == 2
    assert not tmp_wav.exists() and not tmp_mp4.exists()
    assert keep_mp3.exists() and note_txt.exists() and subdir.exists()


def test_recorder_auto_saves_at_max_duration_cap_and_cancels_stale_timers(
    tmp_path: Path, monkeypatch
) -> None:
    from win_computer_use_mcp.config import ComputerUseConfig
    from win_computer_use_mcp.media import recorder as rec_mod
    from win_computer_use_mcp.state import SessionState

    def _fake_start_audio(session, _config, _state) -> None:
        session.audio_stream = object()
        session.audio_frames = 1600
        session.peak_abs = 5000
        session.sum_sq = float(5000 * 5000 * 1600)
        session.temp_wav.write_bytes(b"RIFFfake")

    def _fake_cleanup_audio(session) -> None:
        session.audio_stream = None

    def _fake_encode(_ffmpeg: str, _wav: Path, mp3: Path) -> None:
        mp3.write_bytes(b"ID3fake")

    monkeypatch.setattr(rec_mod, "start_audio_capture", _fake_start_audio)
    monkeypatch.setattr(rec_mod, "cleanup_audio_capture", _fake_cleanup_audio)
    monkeypatch.setattr(rec_mod, "encode_wav_to_mp3", _fake_encode)

    cfg = ComputerUseConfig(
        recordings_dir=tmp_path / "recordings",
        ffmpeg_path="ffmpeg",
        beeps_enabled=False,
        min_hold_sec=0.0,
        max_audio_sec=0.15,
        max_video_sec=0.15,
    )
    state = SessionState()
    state.activate_session()
    recorder = rec_mod.MediaRecorder(config=cfg, state=state)

    # 1. Manual stop cancels the timer and doesn't affect a later recording.
    assert recorder.start("audio") is True
    manual_clip = recorder.stop()
    assert manual_clip is not None
    assert "Reached max audio recording duration" not in manual_clip.note
    state.drain_pending()

    # 2. Abort cancels the timer and doesn't affect a later recording.
    assert recorder.start("audio") is True
    recorder.abort()
    time.sleep(0.22)
    assert state.pending_count() == 0

    # 3. Letting a recording hit max_audio_sec auto-stops and saves cleanly.
    assert recorder.start("audio") is True
    deadline = time.monotonic() + 2.0
    while state.pending_count() == 0 and time.monotonic() < deadline:
        time.sleep(0.02)

    assert state.recording_mode is None
    assert state.encoding_in_progress is False
    clips = state.drain_pending()
    assert len(clips) == 1
    assert "Reached max audio recording duration" in clips[0]["note"]
    assert Path(clips[0]["path"]).exists()


def test_recorder_video_acquires_and_releases_capture_shield(tmp_path: Path, monkeypatch) -> None:
    from unittest.mock import MagicMock

    from win_computer_use_mcp.config import ComputerUseConfig
    from win_computer_use_mcp.media import recorder as rec_mod
    from win_computer_use_mcp.state import SessionState

    events: list[str] = []

    class _FakeShield:
        def __init__(self) -> None:
            self.released = 0

        def release(self) -> None:
            self.released += 1
            events.append("shield_release")

    shields: list[_FakeShield] = []

    def _fake_acquire() -> _FakeShield:
        events.append("shield_acquire")
        sh = _FakeShield()
        shields.append(sh)
        return sh

    def _fake_start_audio(session, _config, _state) -> None:
        session.audio_stream = object()
        session.audio_frames = 0

    def _fake_cleanup_audio(session) -> None:
        session.audio_stream = None

    def _fake_start_video(session, _monitor, temp_video: Path, _config) -> None:
        events.append("video_start")
        temp_video.write_bytes(b"mp4")
        proc = MagicMock()
        proc.returncode = 0
        session.video_proc = proc

    def _fake_stop_video(_session, *, abort: bool = False) -> None:
        events.append(f"video_stop:{abort}")

    def _fake_mux(_ffmpeg: str, _vid: Path, _wav: Path | None, out: Path) -> None:
        events.append("mux")
        out.write_bytes(b"final")

    monkeypatch.setattr(rec_mod, "acquire_capture_shield_handle", _fake_acquire)
    monkeypatch.setattr(rec_mod, "start_audio_capture", _fake_start_audio)
    monkeypatch.setattr(rec_mod, "cleanup_audio_capture", _fake_cleanup_audio)
    monkeypatch.setattr(rec_mod, "start_video_capture", _fake_start_video)
    monkeypatch.setattr(rec_mod, "stop_video_capture", _fake_stop_video)
    monkeypatch.setattr(rec_mod, "mux_video_and_audio", _fake_mux)
    monkeypatch.setattr(rec_mod, "resolve_monitor", lambda _m: {"left": 0, "top": 0, "width": 1280, "height": 720})

    cfg = ComputerUseConfig(
        recordings_dir=tmp_path / "recordings",
        ffmpeg_path="ffmpeg",
        beeps_enabled=False,
        min_hold_sec=0.0,
        max_video_sec=0.0,
    )
    state = SessionState()
    state.activate_session()
    recorder = rec_mod.MediaRecorder(config=cfg, state=state)

    # 1. Normal stop releases shield AFTER video_stop and BEFORE muxing.
    assert recorder.start("video") is True
    assert events == ["shield_acquire", "video_start"]
    clip = recorder.stop()
    assert clip is not None
    assert events == ["shield_acquire", "video_start", "video_stop:False", "shield_release", "mux"]
    assert shields[-1].released == 1

    # 2. Abort releases shield cleanly.
    events.clear()
    assert recorder.start("video") is True
    recorder.abort()
    assert events == ["shield_acquire", "video_start", "video_stop:True", "shield_release"]
    assert shields[-1].released == 1

    # 3. Error in start_video_capture releases shield immediately.
    events.clear()

    def _boom_video(_session, _monitor, _temp_video: Path, _config) -> None:
        events.append("video_boom")
        raise RuntimeError("boom")

    monkeypatch.setattr(rec_mod, "start_video_capture", _boom_video)
    assert recorder.start("video") is False
    assert events == ["shield_acquire", "video_boom", "shield_release"]
    assert shields[-1].released == 1
