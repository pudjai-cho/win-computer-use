"""Offline TTS manager using Kokoro ONNX with automatic Windows SAPI fallback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import queue
import threading
import time
from typing import Any

from ..config import ComputerUseConfig
from ..win32._ps_worker import PersistentPowerShellWorker
from .tts_kokoro import (
    DEFAULT_KOKORO_VOICE,
    KokoroSynthesizer,
    abort_stream,
    play_audio,
    rate_to_speed,
    split_sentences,
)

logger = logging.getLogger(__name__)

_PS_TTS_LOOP = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $msg = $line | ConvertFrom-Json
        if ($msg.cmd -eq "quit") { break }
        if ($msg.interrupt) { $synth.SpeakAsyncCancelAll() }
        if ($null -ne $msg.rate) {
            $r = [Math]::Max(-10, [Math]::Min(10, [int]$msg.rate))
            $synth.Rate = $r
        }
        if (-not [string]::IsNullOrEmpty($msg.text)) {
            [void]$synth.SpeakAsync([string]$msg.text)
        }
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
    }
}
$synth.SpeakAsyncCancelAll()
$synth.Dispose()
"""


@dataclass(frozen=True)
class _SpeechJob:
    req_id: int
    gen: int
    text: str
    rate: int
    interrupt: bool
    voice: str | None
    started_notified: bool


class WindowsTTS:
    """Thread-safe, non-blocking offline TTS (Kokoro ONNX primary, Windows SAPI fallback)."""

    def __init__(
        self,
        config: ComputerUseConfig | None = None,
        on_speech_start: Callable[[int, str], None] | None = None,
        on_speech_end: Callable[[int, bool], None] | None = None,
    ) -> None:
        self._config = config
        self._configured_backend = (
            config.tts_backend if config is not None else "auto"
        )
        self._voice = (
            config.tts_voice if config is not None else DEFAULT_KOKORO_VOICE
        )
        self._lang = config.tts_lang if config is not None else "en-us"
        model_dir = config.tts_model_dir if config is not None else None
        self._kokoro = KokoroSynthesizer(
            model_dir=model_dir,
            default_voice=self._voice,
            default_lang=self._lang,
        )
        self._sapi = PersistentPowerShellWorker(
            _PS_TTS_LOOP, "Windows TTS", capture_stdout=False
        )
        self._sapi_started = False
        self._on_speech_start = on_speech_start
        self._on_speech_end = on_speech_end

        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stream_holder: list[Any] = [None]
        self._queue: queue.Queue[_SpeechJob | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._req_seq = 0
        self._gen = 0
        self._active_req_id: int | None = None
        self._closed = False
        self._active_backend = self._initial_backend()
        self._last_error: str | None = None

    def _initial_backend(self) -> str:
        if self._configured_backend == "sapi":
            return "sapi"
        return "kokoro" if self._kokoro.is_available() else "sapi"

    @property
    def active_backend(self) -> str:
        return self._active_backend

    def status(self) -> dict[str, Any]:
        """Return diagnostic information about the TTS backend and model availability."""
        model_ready = self._kokoro.is_available()
        model_path = self._kokoro.model_path
        return {
            "configured_backend": self._configured_backend,
            "active_backend": self._active_backend,
            "voice": self._voice,
            "lang": self._lang,
            "model_ready": model_ready,
            "model_path": model_path.name if model_path is not None else None,
            "last_error": self._last_error,
        }

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="wcu-tts-worker",
        )
        self._worker.start()

    def _drain_queue_locked(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _is_stale(self, gen: int) -> bool:
        with self._lock:
            return self._closed or gen != self._gen

    def _notify_start(self, req_id: int, text: str) -> None:
        if self._on_speech_start is not None:
            try:
                self._on_speech_start(req_id, text)
            except Exception:
                logger.debug("TTS on_speech_start callback failed", exc_info=True)

    def _notify_end(self, req_id: int, cancelled: bool) -> None:
        if self._on_speech_end is not None:
            try:
                self._on_speech_end(req_id, cancelled)
            except Exception:
                logger.debug("TTS on_speech_end callback failed", exc_info=True)

    def _finish_active_if_matches(self, req_id: int, cancelled: bool) -> None:
        should_notify = False
        with self._lock:
            if self._active_req_id == req_id:
                self._active_req_id = None
                should_notify = True
        if should_notify:
            self._notify_end(req_id, cancelled)

    def _send_sapi(self, payload: dict[str, Any]) -> bool:
        ok = self._sapi.send(payload)
        if ok:
            self._sapi_started = True
        return ok

    def _cancel_sapi_if_running(self) -> None:
        if self._sapi_started:
            try:
                self._sapi.send({"interrupt": True, "text": ""})
            except Exception:
                pass

    def speak(
        self,
        text: str,
        rate: int = 1,
        interrupt: bool = True,
        voice: str | None = None,
    ) -> bool:
        """Queue text to be spoken aloud (non-blocking)."""
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        clamped_rate = max(-10, min(10, int(rate)))
        cleaned_voice = (voice or "").strip() or None
        cancel_sapi = False
        notify_immediately = False

        with self._lock:
            if self._closed:
                return False
            if interrupt:
                self._gen += 1
                self._drain_queue_locked()
                cancel_sapi = self._sapi_started
            self._req_seq += 1
            req_id = self._req_seq
            gen = self._gen
            if interrupt or self._active_req_id is None:
                self._active_req_id = req_id
                notify_immediately = True
            job = _SpeechJob(
                req_id=req_id,
                gen=gen,
                text=cleaned,
                rate=clamped_rate,
                interrupt=bool(interrupt),
                voice=cleaned_voice,
                started_notified=notify_immediately,
            )
            self._ensure_worker_locked()
            self._queue.put_nowait(job)

        if interrupt:
            abort_stream(self._stream_holder, self._stream_lock)
            if cancel_sapi:
                self._cancel_sapi_if_running()

        if notify_immediately:
            self._notify_start(req_id, cleaned)
        return True

    def stop(self) -> None:
        """Immediately stop any active or queued speech."""
        with self._lock:
            self._gen += 1
            self._drain_queue_locked()
            active_id = self._active_req_id
            self._active_req_id = None
            cancel_sapi = self._sapi_started

        abort_stream(self._stream_holder, self._stream_lock)
        if cancel_sapi:
            self._cancel_sapi_if_running()
        if active_id is not None:
            self._notify_end(active_id, True)

    def _run_kokoro_job(self, job: _SpeechJob) -> bool:
        """Speak `job` via Kokoro ONNX. Returns True if completed, False if cancelled."""
        chunks = split_sentences(job.text)
        speed = rate_to_speed(job.rate)
        is_cancelled = lambda: self._is_stale(job.gen)  # noqa: E731
        for chunk in chunks:
            if is_cancelled():
                return False
            samples, sample_rate = self._kokoro.synthesize(
                chunk,
                voice=job.voice,
                speed=speed,
                lang=self._lang,
            )
            if is_cancelled():
                return False
            completed = play_audio(
                samples,
                sample_rate,
                is_cancelled,
                self._stream_holder,
                self._stream_lock,
            )
            if not completed:
                return False
        return True

    def _run_sapi_job(self, job: _SpeechJob) -> bool:
        """Speak `job` via Windows SAPI fallback and wait interruptibly for estimated playback."""
        self._active_backend = "sapi"
        ok = self._send_sapi(
            {
                "text": job.text,
                "rate": job.rate,
                "interrupt": job.interrupt,
            }
        )
        if not ok:
            return False
        speed_factor = rate_to_speed(job.rate)
        est_sec = max(1.5, min(20.0, (len(job.text) / 14.0) / max(0.6, speed_factor)))
        deadline = time.monotonic() + est_sec
        while time.monotonic() < deadline:
            if self._is_stale(job.gen):
                return False
            remaining = deadline - time.monotonic()
            time.sleep(min(0.05, max(0.0, remaining)))
        return not self._is_stale(job.gen)

    def _worker_loop(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                break
            if self._is_stale(job.gen):
                self._finish_active_if_matches(job.req_id, True)
                continue

            if not job.started_notified:
                with self._lock:
                    if self._closed or job.gen != self._gen:
                        continue
                    self._active_req_id = job.req_id
                self._notify_start(job.req_id, job.text)

            cancelled = False
            use_kokoro = (
                self._configured_backend in ("auto", "kokoro")
                and self._kokoro.is_available()
            )
            if use_kokoro:
                try:
                    self._active_backend = "kokoro"
                    completed = self._run_kokoro_job(job)
                    cancelled = not completed
                except Exception as exc:
                    if self._is_stale(job.gen):
                        cancelled = True
                    else:
                        self._last_error = f"{type(exc).__name__}: {exc}"
                        logger.warning(
                            "Kokoro TTS failed (%s); falling back to Windows SAPI",
                            self._last_error,
                        )
                        completed = self._run_sapi_job(job)
                        cancelled = not completed
            else:
                completed = self._run_sapi_job(job)
                cancelled = not completed

            self._finish_active_if_matches(job.req_id, cancelled)

    def close(self) -> None:
        self.stop()
        with self._lock:
            self._closed = True
            worker = self._worker
            self._worker = None
            if worker is not None:
                self._queue.put_nowait(None)
        if worker is not None and threading.current_thread() is not worker:
            worker.join(timeout=2.0)
        self._sapi.close()
        self._sapi_started = False
        self._kokoro.close()
