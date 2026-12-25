"""Tests for FFmpeg encoding, muxing, even dimension rounding, and rolling clip cleanup."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time
import wave

import numpy as np

from skydive_mcp.media.ffmpeg import (
    compute_even_dimensions,
    delete_recording_files,
    encode_wav_to_mp3,
    mux_video_and_audio,
    prune_recordings,
    sweep_recordings_dir,
)

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"


def _make_wav(path: Path, samplerate: int = 16000, duration_sec: float = 0.5) -> None:
    t = np.linspace(0, duration_sec, int(samplerate * duration_sec), endpoint=False)
    samples = (np.sin(2 * np.pi * 440.0 * t) * 10000).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(samplerate)
        wf.writeframes(samples.tobytes())


def test_compute_even_dimensions() -> None:
    w, h = compute_even_dimensions(1920, 1080, 1280)
    assert (w, h) == (1280, 720)
    assert w % 2 == 0 and h % 2 == 0

    w2, h2 = compute_even_dimensions(1365, 767, 1280)
    assert w2 % 2 == 0 and h2 % 2 == 0
    assert w2 <= 1280

    w3, h3 = compute_even_dimensions(801, 603, 1280)
    assert (w3, h3) == (800, 602)


def test_encode_wav_to_mp3_and_mux_mp4(tmp_path: Path) -> None:
    wav = tmp_path / "sample.wav"
    mp3 = tmp_path / "sample.mp3"
    raw_mp4 = tmp_path / "raw.mp4"
    final_mp4 = tmp_path / "final.mp4"
    silent_mp4 = tmp_path / "silent.mp4"

    _make_wav(wav)
    encode_wav_to_mp3(FFMPEG, wav, mp3)
    assert mp3.exists() and mp3.stat().st_size > 1000

    # Generate 5 synthetic 320x180 RGB frames
    width, height = 320, 180
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :, 0] = 200
    res = subprocess.run(
        [
            FFMPEG,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            "5",
            "-i",
            "pipe:0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(raw_mp4),
        ],
        input=frame.tobytes() * 5,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", errors="replace")

    mux_video_and_audio(FFMPEG, raw_mp4, wav, final_mp4)
    assert final_mp4.exists() and final_mp4.stat().st_size > 1000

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

    # include_temp=False leaves _tmp_* untouched while removing untracked clips
    swept = sweep_recordings_dir(rec_dir, keep_paths=[str(keep_mp3)], include_temp=False)
    assert len(swept) == 2
    assert keep_mp3.exists()
    assert not orphan_mp3.exists()
    assert not orphan_mp4.exists()
    assert tmp_wav.exists() and tmp_mp4.exists()
    assert note_txt.exists() and subdir.exists()

    # include_temp=True removes stale temp files while still preserving keep_paths/non-media
    swept_temp = sweep_recordings_dir(rec_dir, keep_paths=[str(keep_mp3)], include_temp=True)
    assert len(swept_temp) == 2
    assert not tmp_wav.exists() and not tmp_mp4.exists()
    assert keep_mp3.exists() and note_txt.exists() and subdir.exists()
