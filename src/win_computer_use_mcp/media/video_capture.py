"""Screen capture thread piping raw RGB frames + cursor overlay to FFmpeg."""

from __future__ import annotations

import logging
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import mss
from PIL import Image, ImageDraw

from ..config import ComputerUseConfig
from ..win32 import VK_LBUTTON, VK_RBUTTON, get_cursor_pos, is_mouse_button_down
from .ffmpeg import compute_even_dimensions
from .screenshot import draw_cursor_overlay

if TYPE_CHECKING:
    from .recorder import _ActiveSession

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def start_video_capture(
    session: _ActiveSession,
    monitor: dict[str, Any],
    temp_video: Path,
    config: ComputerUseConfig,
) -> None:
    """Spawn FFmpeg rawvideo encoder and start the screen capture thread."""
    fps = max(1, int(config.video_fps))
    out_w, out_h = compute_even_dimensions(
        monitor["width"], monitor["height"], config.video_max_width
    )
    cmd = [
        config.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p", "-an",
        str(temp_video),
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
    )
    session.video_proc = proc

    def _drain() -> None:
        if proc.stderr is not None:
            try:
                data = proc.stderr.read()
                if data:
                    session.video_stderr.append(data)
            except Exception:
                pass

    session.stderr_thread = threading.Thread(
        target=_drain, daemon=True, name="wcu-ffmpeg-stderr"
    )
    session.stderr_thread.start()

    def _capture() -> None:
        interval = 1.0 / float(fps)
        frames_written = 0
        sx, sy = out_w / float(monitor["width"]), out_h / float(monitor["height"])
        region = {
            "left": monitor["left"],
            "top": monitor["top"],
            "width": monitor["width"],
            "height": monitor["height"],
        }
        try:
            mss_cls = getattr(mss, "MSS", mss.mss)
            with mss_cls() as sct:
                while not session.stop_event.is_set():
                    shot = sct.grab(region)
                    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    if img.size != (out_w, out_h):
                        img = img.resize((out_w, out_h), Image.Resampling.BILINEAR)
                    cx, cy = get_cursor_pos()
                    rx, ry = int((cx - monitor["left"]) * sx), int((cy - monitor["top"]) * sy)
                    if 0 <= rx < out_w and 0 <= ry < out_h:
                        draw_cursor_overlay(
                            ImageDraw.Draw(img),
                            rx,
                            ry,
                            scale=1.0,
                            left_down=is_mouse_button_down(VK_LBUTTON),
                            right_down=is_mouse_button_down(VK_RBUTTON),
                        )
                    raw_bytes = img.tobytes()
                    now = time.monotonic()
                    target_frames = max(
                        frames_written + 1,
                        int((now - session.start_time) * fps) + 1,
                    )
                    dup_count = min(3, target_frames - frames_written)
                    if proc.stdin is not None:
                        try:
                            for _ in range(dup_count):
                                proc.stdin.write(raw_bytes)
                                frames_written += 1
                        except BrokenPipeError:
                            session.video_error = "FFmpeg stdin closed unexpectedly"
                            break
                    next_tick = session.start_time + (frames_written * interval)
                    sleep_for = next_tick - time.monotonic()
                    if sleep_for > 0:
                        session.stop_event.wait(timeout=sleep_for)
        except Exception as exc:
            session.video_error = str(exc)
            logger.error("Video capture error: %s", exc)
        finally:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

    session.video_thread = threading.Thread(
        target=_capture, daemon=True, name="wcu-video-capture"
    )
    session.video_thread.start()


def stop_video_capture(session: _ActiveSession, *, abort: bool = False) -> None:
    """Stop or kill the FFmpeg video process and join capture/stderr threads."""
    if abort:
        if session.video_proc is not None:
            try:
                session.video_proc.kill()
            except Exception:
                pass
            try:
                session.video_proc.wait(timeout=2.0)
            except Exception:
                pass
        if session.video_thread is not None:
            try:
                session.video_thread.join(timeout=2.0)
            except Exception:
                pass
        return

    if session.video_thread is not None:
        session.video_thread.join(timeout=10.0)
    if session.video_proc is not None:
        if session.video_proc.stdin is not None and not session.video_proc.stdin.closed:
            try:
                session.video_proc.stdin.close()
            except Exception:
                pass
        session.video_proc.wait(timeout=15.0)
    if session.stderr_thread is not None:
        session.stderr_thread.join(timeout=2.0)
