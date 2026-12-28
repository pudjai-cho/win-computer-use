"""Microphone audio capture, OBS-style RMS/peak metering, and silence detection."""

from __future__ import annotations

import contextlib
import logging
import math
import time
import wave
from typing import TYPE_CHECKING, Any

import numpy as np
import sounddevice as sd

from ..config import ComputerUseConfig
from ..state import SessionState

if TYPE_CHECKING:
    from .recorder import _ActiveSession

logger = logging.getLogger(__name__)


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
    if peak_db == 0.0:
        peak_db = 0.0
    rms = math.sqrt(max(0.0, float(sum_sq)) / float(sample_count))
    rms_db = round(20.0 * math.log10(rms / 32768.0), 1) if rms > 0.0 else -96.0
    if rms_db == 0.0:
        rms_db = 0.0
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


def start_audio_capture(
    session: _ActiveSession,
    config: ComputerUseConfig,
    state: SessionState,
) -> None:
    """Open microphone InputStream and WAV writer with live peak-hold meter updates."""
    info = get_default_input_device_info(config.audio_device)
    if not info.get("ok"):
        session.audio_error = f"Audio input unavailable: {info.get('error')}"
        return
    samplerate = int(info["default_samplerate"])
    threshold_db = float(config.silence_threshold_db)
    try:
        wf = wave.open(str(session.temp_wav), "wb")  # noqa: SIM115 - closed on recording stop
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
                state.update_recording_metrics(cur_level, cur_sig, peak=cur_peak)

        stream = sd.InputStream(
            device=config.audio_device,
            samplerate=samplerate,
            channels=1,
            dtype="int16",
            callback=_cb,
        )
        stream.start()
        session.audio_stream = stream
    except Exception as exc:
        session.audio_error = str(exc)
        logger.warning("Failed starting microphone: %s", exc)
        cleanup_audio_capture(session)


def cleanup_audio_capture(session: _ActiveSession) -> None:
    """Stop and close the audio input stream and WAV writer safely."""
    if session.audio_stream is not None:
        for fn in (session.audio_stream.stop, session.audio_stream.close):
            with contextlib.suppress(Exception):
                fn()
        session.audio_stream = None
    with session.audio_lock:
        if session.wav_writer is not None:
            with contextlib.suppress(Exception):
                session.wav_writer.close()
            session.wav_writer = None
