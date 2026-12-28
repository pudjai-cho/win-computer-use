"""Audio (.mp3) and screen+audio (.mp4) recorder coordinator."""

from __future__ import annotations

import contextlib
import logging
import subprocess
import threading
import time
import uuid
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import sounddevice as sd

from ..config import ComputerUseConfig
from ..state import GuidanceClip, SessionState, utc_now_iso
from ..win32 import resolve_monitor
from ..win32.overlay_capture import CaptureShieldHandle, acquire_capture_shield_handle
from .audio import (
    cleanup_audio_capture,
    compute_audio_stats,
    get_default_input_device_info,
    rms_to_meter_level,
    start_audio_capture,
)
from .beeps import play_beep
from .ffmpeg import encode_wav_to_mp3, mux_video_and_audio, prune_recordings
from .video_capture import start_video_capture, stop_video_capture

logger = logging.getLogger(__name__)

__all__ = [
    "MediaRecorder",
    "_ActiveSession",
    "compute_audio_stats",
    "get_default_input_device_info",
    "rms_to_meter_level",
]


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
        self.max_timer: threading.Timer | None = None
        self.auto_stopped_reason: str | None = None
        self.capture_shield: CaptureShieldHandle | None = None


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

    def _max_duration_for(self, mode: Literal["audio", "video"]) -> float:
        return float(self.config.max_audio_sec if mode == "audio" else self.config.max_video_sec)

    @staticmethod
    def _cancel_session_timer(session: _ActiveSession) -> None:
        timer = session.max_timer
        session.max_timer = None
        if timer is not None:
            timer.cancel()

    def _on_max_duration(self, session: _ActiveSession, max_sec: float) -> None:
        with self._lock:
            if self._active is not session:
                return
            session.auto_stopped_reason = (
                f"Reached max {session.mode} recording duration "
                f"({int(round(max_sec))}s); saved automatically"
            )
        logger.info(
            "Auto-stopping %s recording %s at %.1fs cap",
            session.mode,
            session.clip_id,
            max_sec,
        )
        self.stop(expected_session=session)

    def _safe_unlink(self, path: Path | None) -> None:
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    @staticmethod
    def _release_capture_shield(session: _ActiveSession) -> None:
        shield = session.capture_shield
        session.capture_shield = None
        if shield is not None:
            with contextlib.suppress(Exception):
                shield.release()

    def start(self, mode: Literal["audio", "video"]) -> bool:
        with self._lock:
            if self._active is not None or not self.state.begin_recording(mode):
                return False

            self.config.recordings_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            clip_id = f"{ts}_{mode}_{uuid.uuid4().hex[:6]}"
            temp_wav = self.config.recordings_dir / f"_tmp_{clip_id}.wav"
            temp_video = (
                self.config.recordings_dir / f"_tmp_{clip_id}.mp4" if mode == "video" else None
            )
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
            start_audio_capture(session, self.config, self.state)
            if mode == "audio" and session.audio_stream is None:
                cleanup_audio_capture(session)
                self._safe_unlink(temp_wav)
                err = session.audio_error or "Could not open microphone"
                logger.error("Audio start failed: %s", err)
                self.state.finish_recording(None, error=err)
                play_beep("error", self.config.beeps_enabled)
                return False

            if mode == "video" and monitor is not None and temp_video is not None:
                try:
                    session.capture_shield = acquire_capture_shield_handle()
                    start_video_capture(session, monitor, temp_video, self.config)
                except Exception as exc:
                    logger.error("Video start failed: %s", exc)
                    session.stop_event.set()
                    self._release_capture_shield(session)
                    cleanup_audio_capture(session)
                    self._safe_unlink(temp_wav)
                    self._safe_unlink(temp_video)
                    self.state.finish_recording(None, error=str(exc))
                    play_beep("error", self.config.beeps_enabled)
                    return False

            self._active = session
            max_sec = self._max_duration_for(mode)
            if max_sec > 0.0:
                timer = threading.Timer(max_sec, self._on_max_duration, args=(session, max_sec))
                timer.daemon = True
                session.max_timer = timer
                timer.start()
            play_beep("start_audio" if mode == "audio" else "start_video", self.config.beeps_enabled)
            logger.info("Started %s recording (%s)", mode, clip_id)
            return True

    def _finalize_clip(self, session: _ActiveSession, duration: float) -> GuidanceClip | None:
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

        if session.auto_stopped_reason:
            notes.append(session.auto_stopped_reason)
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
            session.mode, clip.path, duration, peak_db, audio_silent,
        )
        return clip

    def stop(self, *, expected_session: _ActiveSession | None = None) -> GuidanceClip | None:
        with self._lock:
            if expected_session is not None and self._active is not expected_session:
                return None
            session = self._active
            self._active = None
            if session is not None:
                self._cancel_session_timer(session)
                self._encoding = session
        if session is None:
            return None

        duration = max(0.0, time.monotonic() - session.start_time)
        session.stop_event.set()
        self.state.begin_encoding()
        try:
            cleanup_audio_capture(session)
            stop_video_capture(session, abort=False)
            self._release_capture_shield(session)

            if duration < self.config.min_hold_sec:
                self._safe_unlink(session.temp_wav)
                self._safe_unlink(session.temp_video)
                self.state.finish_recording(None)
                play_beep("discarded", self.config.beeps_enabled)
                return None

            return self._finalize_clip(session, duration)
        except Exception as exc:
            logger.error("Failed finalizing %s clip: %s", session.mode, exc)
            self._safe_unlink(session.temp_wav)
            self._safe_unlink(session.temp_video)
            self.state.finish_recording(None, error=str(exc))
            play_beep("error", self.config.beeps_enabled)
            return None
        finally:
            self._release_capture_shield(session)
            with self._lock:
                if self._encoding is session:
                    self._encoding = None

    def abort(self) -> None:
        with self._lock:
            self._cancel_gen += 1
            session = self._active
            self._active = None
            if session is not None:
                self._cancel_session_timer(session)
        if session is None:
            return
        session.stop_event.set()
        try:
            cleanup_audio_capture(session)
            stop_video_capture(session, abort=True)
        finally:
            self._release_capture_shield(session)
        self._safe_unlink(session.temp_wav)
        self._safe_unlink(session.temp_video)
        self.state.finish_recording(None)
