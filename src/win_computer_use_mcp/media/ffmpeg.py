"""FFmpeg encoding, muxing, even-dimension math, and rolling recording cleanup."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import subprocess
import sys

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def compute_even_dimensions(src_w: int, src_h: int, max_width: int) -> tuple[int, int]:
    """Compute even (width, height) <= max_width required by libx264 yuv420p."""
    if src_w > max_width and max_width > 0:
        ratio = max_width / float(src_w)
        w = max_width
        h = max(2, int(round(src_h * ratio)))
    else:
        w = max(2, src_w)
        h = max(2, src_h)
    return max(2, w & ~1), max(2, h & ~1)


def encode_wav_to_mp3(ffmpeg_path: str, wav_path: Path, mp3_path: Path) -> None:
    """Encode a WAV file to compact mono 16kHz 64kbps MP3."""
    cmd = [
        ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(wav_path),
        "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k",
        str(mp3_path),
    ]
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
        check=False,
    )
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg MP3 encode failed ({res.returncode}): {err}")


def mux_video_and_audio(
    ffmpeg_path: str,
    video_path: Path,
    wav_path: Path | None,
    mp4_path: Path,
) -> None:
    """Mux raw H.264 MP4 with optional WAV audio (44.1kHz mono AAC, no -shortest truncation)."""
    if wav_path is not None and wav_path.exists() and wav_path.stat().st_size > 44:
        cmd = [
            ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path), "-i", str(wav_path),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", "-ac", "1", "-ar", "44100",
            "-movflags", "+faststart",
            str(mp4_path),
        ]
    else:
        cmd = [
            ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-c:v", "copy", "-movflags", "+faststart",
            str(mp4_path),
        ]
    res = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
        check=False,
    )
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg MP4 mux failed ({res.returncode}): {err}")


def prune_recordings(recordings_dir: Path, max_clips: int) -> int:
    """Delete oldest .mp3/.mp4 recordings beyond max_clips."""
    if max_clips < 1 or not recordings_dir.exists():
        return 0
    clips = sorted(
        (
            p
            for p in recordings_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in {".mp3", ".mp4"}
            and not p.name.startswith("_tmp_")
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for old in clips[max_clips:]:
        try:
            old.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def delete_recording_files(paths: Sequence[str], recordings_dir: Path) -> list[str]:
    """Delete specified .mp3/.mp4 files strictly within `recordings_dir`."""
    if not paths:
        return []
    root = recordings_dir.resolve()
    deleted: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        try:
            candidate = Path(raw).resolve()
        except OSError:
            continue
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.parent != root:
            continue
        if candidate.suffix.lower() not in {".mp3", ".mp4"}:
            continue
        try:
            if candidate.exists():
                candidate.unlink(missing_ok=True)
                deleted.append(str(candidate))
        except OSError:
            pass
    return deleted


def sweep_recordings_dir(
    recordings_dir: Path,
    keep_paths: Sequence[str] = (),
    include_temp: bool = False,
) -> list[str]:
    """Delete untracked .mp3/.mp4 recordings (and optionally stale _tmp_ files) in recordings_dir."""
    if not recordings_dir.exists():
        return []
    keep_norm: set[str] = set()
    for raw in keep_paths:
        if not raw:
            continue
        try:
            keep_norm.add(str(Path(raw).resolve()).lower())
        except OSError:
            keep_norm.add(raw.lower())

    deleted: list[str] = []
    for p in recordings_dir.iterdir():
        if not p.is_file():
            continue
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if str(resolved).lower() in keep_norm:
            continue
        suffix = p.suffix.lower()
        is_clip = suffix in {".mp3", ".mp4"} and not p.name.startswith("_tmp_")
        is_temp = include_temp and p.name.startswith("_tmp_") and suffix in {".wav", ".mp4"}
        if not (is_clip or is_temp):
            continue
        try:
            p.unlink(missing_ok=True)
            deleted.append(str(resolved))
        except OSError:
            pass
    return deleted
