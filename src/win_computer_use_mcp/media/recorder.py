"""Audio (.mp3) and screen+audio (.mp4) recorder with live mic level telemetry and silence detection."""

from __future__ import annotations

from datetime import datetime
import logging
import math
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Literal
import uuid
import wave

import mss
import numpy as np
from PIL import Image, ImageDraw
import sounddevice as sd

from ..config import ComputerUseConfig
from ..state import GuidanceClip, SessionState, utc_now_iso
from ..win32 import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    is_mouse_button_down,
    resolve_monitor,
)
from .beeps import play_beep
from .ffmpeg import (
    compute_even_dimensions,
    encode_wav_to_mp3,
    mux_video_and_audio,
    prune_recordings,
)
from .screenshot import draw_cursor_overlay

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def rms_to_meter_level(rms: float, min_db: float = -56.0, max_db: float = -4.0) -> float:
    """Map 16-bit PCM RMS (0..32768) to a sensitive OBS-style 0.0..1.0 logarithmic dB meter level."""
    if rms <= 0.0:
        return 0.0
    db = 20.0 * math.log10(rms / 32768.0)
    if db <= min_db:
        return 0.0
    if db >= max_db:
        return 1.0
    return max(0.0, min(1.0, (db - min_db) / (max_db - min_db)))


def compute_audio_stats(
    peak_abs: int,
    sum_sq: float,
    sample_count: int,
    silence_threshold_db: float = -50.0,
) -> tuple[float, float, bool]:
    """Return `(peak_db, rms_db, is_silent)` in dBFS for 16-bit signed PCM audio."""
    if sample_count <= 0:
        return -96.0, -96.0, True
    peak_db = (
        round(20.0 * math.log10(max(1, int(peak_abs)) / 32768.0), 1)
        if peak_abs > 0
        else -96.0
    )
    rms = math.sqrt(max(0.0, float(sum_sq)) / float(sample_count))
    rms_db = round(20.0 * math.log10(rms / 32768.0), 1) if rms > 0.0 else -96.0
    is_silent = peak_db < float(silence_threshold_db)
    return peak_db, rms_db, is_silent


def get_default_input_device_info(device: str | int | None = None) -> dict[str, Any]:
    """Return metadata for the active audio input device (never raises)."""
    try:
        info = sd.query_devices(device, "input")
        return {
            "ok": True,
            "name": str(info.get("name", "unknown")),
            "default_samplerate": int(round(float(info.get("default_samplerate", 44100)))),
            "max_input_channels": int(info.get("max_input_channels", 0)),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class _ActiveSession:
    def __init__(
        self,
        mode: Literal["audio", "video"],
        clip_id: str,
        start_time: float,
        temp_wav: Path,
        temp_video: Path | None,
        final_path: Path,
        monitor: dict[str, Any] | None,
        cancel_gen: int = 0,
    ) -> None:
        self.mode = mode
        self.clip_id = clip_id
        self.start_time = start_time
        self.temp_wav = temp_wav
        self.temp_video = temp_video
        self.final_path = final_path
        self.monitor = monitor
        self.cancel_gen = cancel_gen
        self.stop_event = threading.Event()
        self.audio_lock = threading.Lock()
        self.audio_stream: sd.InputStream | None = None
        self.wav_writer: wave.Wave_write | None = None
        self.audio_frames = 0
        self.peak_abs = 0
        self.sum_sq = 0.0
        self.smoothed_level = 0.0
        self.peak_level = 0.0
        self.peak_hold_until = 0.0
        self.last_audio_time = start_time
        self.had_signal = False
        self.last_metric_push = 0.0
        self.audio_error: str | None = None
        self.video_proc: subprocess.Popen[bytes] | None = None
        self.video_thread: threading.Thread | None = None
        self.stderr_thread: threading.Thread | None = None
        self.video_stderr: list[bytes] = []
        self.video_error: str | None = None


class MediaRecorder:
    """Manages toggle/push-to-talk audio and screen+audio capture sessions."""

    def __init__(self, config: ComputerUseConfig, state: SessionState) -> None:
        self.config = config
        self.state = state
        self._lock = threading.Lock()
        self._active: _ActiveSession | None = None
        self._encoding: _ActiveSession | None = None
        self._cancel_gen: int = 0

    def active_paths(self) -> list[str]:
        paths: list[str] = []
        with self._lock:
            for session in (self._active, self._encoding):
                if session is None:
                    continue
                for p in (session.temp_wav, session.temp_video, session.final_path):
                    if p is not None:
                        paths.append(str(p))
        return paths

    def _safe_unlink(self, path: Path | None) -> None:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def start(self, mode: Literal["audio", "video"]) -> bool:
        with self._lock:
            if self._active is not None or not self.state.begin_recording(mode):
                return False

            self.config.recordings_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            clip_id = f"{ts}_{mode}_{uuid.uuid4().hex[:6]}"
            temp_wav = self.config.recordings_dir / f"_tmp_{clip_id}.wav"
            temp_video = self.config.recordings_dir / f"_tmp_{clip_id}.mp4" if mode == "video" else None
            ext = "mp3" if mode == "audio" else "mp4"
            final_path = self.config.recordings_dir / f"{clip_id}.{ext}"

            monitor: dict[str, Any] | None = None
            if mode == "video":
                try:
                    monitor = resolve_monitor(self.config.monitor_mode)
                except Exception as exc:
                    logger.warning("Monitor resolve fallback to primary: %s", exc)
                    monitor = resolve_monitor("primary")

            session = _ActiveSession(
                mode, clip_id, time.monotonic(), temp_wav, temp_video, final_path, monitor,
                cancel_gen=self._cancel_gen,
            )
            self._start_audio(session)
            if mode == "audio" and session.audio_stream is None:
                self._cleanup_audio(session)
                self._safe_unlink(temp_wav)
                err = session.audio_error or "Could not open microphone"
                logger.error("Audio start failed: %s", err)
                self.state.finish_recording(None, error=err)
                play_beep("error", self.config.beeps_enabled)
                return False

            if mode == "video" and monitor is not None and temp_video is not None:
                try:
                    self._start_video(session, monitor, temp_video)
                except Exception as exc:
                    logger.error("Video start failed: %s", exc)
                    session.stop_event.set()
                    self._cleanup_audio(session)
                    self._safe_unlink(temp_wav)
                    self._safe_unlink(temp_video)
                    self.state.finish_recording(None, error=str(exc))
                    play_beep("error", self.config.beeps_enabled)
                    return False

            self._active = session
            play_beep("start_audio" if mode == "audio" else "start_video", self.config.beeps_enabled)
            logger.info("Started %s recording (%s)", mode, clip_id)
            return True

    def _start_audio(self, session: _ActiveSession) -> None:
        info = get_default_input_device_info(self.config.audio_device)
        if not info.get("ok"):
            session.audio_error = f"Audio input unavailable: {info.get('error')}"
            return
        samplerate = int(info["default_samplerate"])
        threshold_db = float(self.config.silence_threshold_db)
        try:
            wf = wave.open(str(session.temp_wav), "wb")
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(samplerate)
            session.wav_writer = wf

            def _cb(indata: Any, frames: int, _t: Any, status: Any) -> None:
                if status:
                    logger.debug("Audio stream status: %s", status)
                if session.stop_event.is_set():
                    return
                arr = np.asarray(indata, dtype=np.int16).reshape(-1)
                raw = arr.tobytes()
                chunk_peak = int(np.max(np.abs(arr))) if arr.size else 0
                arr_f = arr.astype(np.float64)
                chunk_sum_sq = float(np.dot(arr_f, arr_f)) if arr_f.size else 0.0
                chunk_rms = math.sqrt(chunk_sum_sq / float(arr.size)) if arr.size else 0.0
                chunk_level = rms_to_meter_level(chunk_rms)
                chunk_peak_db = (
                    20.0 * math.log10(chunk_peak / 32768.0) if chunk_peak > 0 else -96.0
                )
                now = time.monotonic()
                push_metrics = False
                with session.audio_lock:
                    if session.wav_writer is not None:
                        session.wav_writer.writeframes(raw)
                        session.audio_frames += frames
                        if chunk_peak > session.peak_abs:
                            session.peak_abs = chunk_peak
                        session.sum_sq += chunk_sum_sq
                        if chunk_peak_db >= threshold_db:
                            session.had_signal = True
                        dt = min(0.25, max(0.0, now - session.last_audio_time))
                        session.last_audio_time = now
                        session.smoothed_level = max(
                            chunk_level, max(0.0, session.smoothed_level - dt * 1.8)
                        )
                        if chunk_level >= session.peak_level:
                            session.peak_level = chunk_level
                            session.peak_hold_until = now + 0.65
                        elif now > session.peak_hold_until:
                            session.peak_level = max(
                                session.smoothed_level, session.peak_level - dt * 1.2
                            )
                        if (now - session.last_metric_push) >= 0.045:
                            session.last_metric_push = now
                            push_metrics = True
                            cur_level = session.smoothed_level
                            cur_peak = session.peak_level
                            cur_sig = session.had_signal
                if push_metrics:
                    self.state.update_recording_metrics(cur_level, cur_sig, peak=cur_peak)

            stream = sd.InputStream(
                device=self.config.audio_device, samplerate=samplerate,
                channels=1, dtype="int16", callback=_cb,
            )
            stream.start()
            session.audio_stream = stream
        except Exception as exc:
            session.audio_error = str(exc)
            logger.warning("Failed starting microphone: %s", exc)
            self._cleanup_audio(session)

    def _cleanup_audio(self, session: _ActiveSession) -> None:
        if session.audio_stream is not None:
            for fn in (session.audio_stream.stop, session.audio_stream.close):
                try:
                    fn()
                except Exception:
                    pass
            session.audio_stream = None
        with session.audio_lock:
            if session.wav_writer is not None:
                try:
                    session.wav_writer.close()
                except Exception:
                    pass
                session.wav_writer = None

    def _start_video(self, session: _ActiveSession, monitor: dict[str, Any], temp_video: Path) -> None:
        fps = max(1, int(self.config.video_fps))
        out_w, out_h = compute_even_dimensions(monitor["width"], monitor["height"], self.config.video_max_width)
        cmd = [
            self.config.ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p", "-an",
            str(temp_video),
        ]
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, creationflags=_CREATE_NO_WINDOW,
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

        session.stderr_thread = threading.Thread(target=_drain, daemon=True, name="wcu-ffmpeg-stderr")
        session.stderr_thread.start()

        def _capture() -> None:
            interval = 1.0 / float(fps)
            frames_written = 0
            next_tick = session.start_time
            sx, sy = out_w / float(monitor["width"]), out_h / float(monitor["height"])
            region = {"left": monitor["left"], "top": monitor["top"], "width": monitor["width"], "height": monitor["height"]}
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
                                ImageDraw.Draw(img), rx, ry, scale=1.0,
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

        session.video_thread = threading.Thread(target=_capture, daemon=True, name="wcu-video-capture")
        session.video_thread.start()

    def stop(self) -> GuidanceClip | None:
        with self._lock:
            session = self._active
            self._active = None
            if session is not None:
                self._encoding = session
        if session is None:
            return None

        duration = max(0.0, time.monotonic() - session.start_time)
        session.stop_event.set()
        self.state.begin_encoding()
        try:
            self._cleanup_audio(session)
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

            if duration < self.config.min_hold_sec:
                self._safe_unlink(session.temp_wav)
                self._safe_unlink(session.temp_video)
                self.state.finish_recording(None)
                play_beep("discarded", self.config.beeps_enabled)
                return None

            peak_db, rms_db, audio_silent = compute_audio_stats(
                peak_abs=session.peak_abs,
                sum_sq=session.sum_sq,
                sample_count=session.audio_frames,
                silence_threshold_db=self.config.silence_threshold_db,
            )

            notes: list[str] = []
            if session.mode == "audio":
                if session.audio_frames <= 0:
                    raise RuntimeError("No audio samples captured")
                encode_wav_to_mp3(self.config.ffmpeg_path, session.temp_wav, session.final_path)
            else:
                if session.video_proc is None or session.video_proc.returncode != 0:
                    err_txt = b"".join(session.video_stderr).decode("utf-8", errors="replace").strip()
                    raise RuntimeError(session.video_error or f"FFmpeg video capture failed: {err_txt}")
                if session.temp_video is None or not session.temp_video.exists():
                    raise RuntimeError("Temporary video file was not created")
                wav_for_mux = session.temp_wav if session.audio_frames > 0 else None
                if wav_for_mux is None:
                    notes.append(session.audio_error or "Recorded without audio")
                mux_video_and_audio(self.config.ffmpeg_path, session.temp_video, wav_for_mux, session.final_path)

            if audio_silent:
                notes.append("Silent or very quiet microphone audio detected")

            self._safe_unlink(session.temp_wav)
            self._safe_unlink(session.temp_video)
            with self._lock:
                cancelled = self._cancel_gen != session.cancel_gen
            if cancelled:
                self._safe_unlink(session.final_path)
                self.state.finish_recording(None)
                logger.info("Discarded %s clip due to cancel (%s)", session.mode, session.clip_id)
                return None
            prune_recordings(self.config.recordings_dir, self.config.max_clips)

            clip = GuidanceClip(
                id=session.clip_id,
                kind=session.mode,
                path=str(session.final_path.resolve()),
                duration_sec=round(duration, 2),
                created_at=utc_now_iso(),
                monitor=session.monitor,
                note="; ".join(notes),
                audio_peak_db=peak_db,
                audio_rms_db=rms_db,
                audio_silent=audio_silent,
            )
            self.state.finish_recording(clip)
            play_beep("silent_warning" if audio_silent else "saved", self.config.beeps_enabled)
            logger.info(
                "Saved %s clip: %s (%.2fs, peak=%.1f dBFS, silent=%s)",
                session.mode,
                clip.path,
                duration,
                peak_db,
                audio_silent,
            )
            return clip
        except Exception as exc:
            logger.error("Failed finalizing %s clip: %s", session.mode, exc)
            self._safe_unlink(session.temp_wav)
            self._safe_unlink(session.temp_video)
            self.state.finish_recording(None, error=str(exc))
            play_beep("error", self.config.beeps_enabled)
            return None
        finally:
            with self._lock:
                if self._encoding is session:
                    self._encoding = None

    def abort(self) -> None:
        with self._lock:
            self._cancel_gen += 1
            session = self._active
            self._active = None
        if session is None:
            return
        session.stop_event.set()
        self._cleanup_audio(session)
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
        self._safe_unlink(session.temp_wav)
        self._safe_unlink(session.temp_video)
        self.state.finish_recording(None)
