"""Offline TTS manager using Kokoro ONNX with automatic Windows SAPI fallback."""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import ComputerUseConfig
from ..win32._ps_worker import PersistentPowerShellWorker
from .tts_kokoro import (
    DEFAULT_KOKORO_VOICE,
    KokoroSynthesizer,
    abort_stream,
    play_audio,
    play_audio_chunks,
    rate_to_speed,
    resolve_tts_routing,
    split_sentences,
    to_traditional_tw,
)
from .tts_kokoro_zh import DEFAULT_KOKORO_V11_ZH_VOICE, KokoroV11ZhSynthesizer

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
    lang: str | None
    started_notified: bool


class WindowsTTS:
    """Thread-safe, non-blocking offline TTS (Kokoro ONNX primary, Windows SAPI fallback)."""

    def __init__(
        self,
        config: ComputerUseConfig | None = None,
        on_speech_start: Callable[[int, str], None] | None = None,
        on_speech_end: Callable[[int, bool], None] | None = None,
        on_speech_muted: Callable[[int, str], None] | None = None,
    ) -> None:
        self._config = config
        self._configured_backend = (
            config.tts_backend if config is not None else "auto"
        )
        self._voice = (
            config.tts_voice if config is not None else DEFAULT_KOKORO_VOICE
        )
        self._zh_voice = (
            config.tts_zh_voice if config is not None else DEFAULT_KOKORO_V11_ZH_VOICE
        )
        self._lang = config.tts_lang if config is not None else "en-us"
        model_dir = config.tts_model_dir if config is not None else None
        zh_model_dir = config.tts_zh_model_dir if config is not None else None
        self._kokoro = KokoroSynthesizer(
            model_dir=model_dir,
            default_voice=self._voice,
            default_lang=self._lang,
        )
        self._kokoro_zh = KokoroV11ZhSynthesizer(
            model_dir=zh_model_dir,
            default_zh_voice=self._zh_voice,
        )
        self._sapi = PersistentPowerShellWorker(
            _PS_TTS_LOOP, "Windows TTS", capture_stdout=False
        )
        self._sapi_started = False
        self._on_speech_start = on_speech_start
        self._on_speech_end = on_speech_end
        self._on_speech_muted = on_speech_muted

        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stream_holder: list[Any] = [None]
        self._queue: queue.Queue[_SpeechJob | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._req_seq = 0
        self._gen = 0
        self._active_req_id: int | None = None
        self._muted = False
        self._closed = False
        self._active_backend = self._initial_backend()
        self._last_error: str | None = None

    def _has_kokoro(self) -> bool:
        return self._kokoro.is_available() or self._kokoro_zh.is_available()

    def _initial_backend(self) -> str:
        if self._configured_backend == "sapi":
            return "sapi"
        return "kokoro" if self._has_kokoro() else "sapi"

    def _resolved_en_backend(self) -> str:
        if self._configured_backend == "sapi":
            return "sapi"
        if self._kokoro.is_available():
            return "kokoro_v1"
        if self._kokoro_zh.is_available():
            return "kokoro_v1_1_zh"
        return "sapi"

    def _resolved_zh_backend(self) -> str:
        if self._configured_backend == "sapi":
            return "sapi"
        if self._kokoro_zh.is_available():
            return "kokoro_v1_1_zh"
        return "sapi"

    @property
    def active_backend(self) -> str:
        return self._active_backend

    @property
    def muted(self) -> bool:
        with self._lock:
            return self._muted

    def set_muted(self, muted: bool) -> bool:
        """Enable or disable TTS audio muting; muting stops active audio while letting subtitles linger."""
        new_val = bool(muted)
        active_id: int | None = None
        cancel_sapi = False
        with self._lock:
            self._muted = new_val
            if new_val:
                self._gen += 1
                self._drain_queue_locked()
                active_id = self._active_req_id
                self._active_req_id = None
                cancel_sapi = self._sapi_started
        if new_val:
            abort_stream(self._stream_holder, self._stream_lock)
            if cancel_sapi:
                self._cancel_sapi_if_running()
            if active_id is not None:
                self._notify_end(active_id, False)
        return new_val

    def status(self) -> dict[str, Any]:
        """Return diagnostic information about the TTS backend and model availability."""
        model_ready = self._kokoro.is_available()
        model_path = self._kokoro.model_path
        zh_model_ready = self._kokoro_zh.is_available()
        zh_model_path = self._kokoro_zh.model_path
        return {
            "configured_backend": self._configured_backend,
            "active_backend": self._active_backend,
            "en_backend": self._resolved_en_backend(),
            "zh_backend": self._resolved_zh_backend(),
            "voice": self._voice,
            "zh_voice": self._zh_voice,
            "lang": self._lang,
            "muted": self.muted,
            "model_ready": model_ready,
            "model_path": model_path.name if model_path is not None else None,
            "zh_model_ready": zh_model_ready,
            "zh_model_path": zh_model_path.name if zh_model_path is not None else None,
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

    def _notify_muted(self, req_id: int, text: str) -> None:
        if self._on_speech_muted is not None:
            try:
                self._on_speech_muted(req_id, text)
            except Exception:
                logger.debug("TTS on_speech_muted callback failed", exc_info=True)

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
            with contextlib.suppress(Exception):
                self._sapi.send({"interrupt": True, "text": ""})

    def prepare_display_text(
        self,
        text: str,
        *,
        voice: str | None = None,
        lang: str | None = None,
    ) -> str:
        """Normalize text for subtitles/speech (converts Chinese to Taiwan Traditional `s2twp`)."""
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        _voice, _lang, is_zh = resolve_tts_routing(
            cleaned,
            voice=voice,
            lang=lang,
            default_voice=self._voice,
            default_zh_voice=self._zh_voice,
            default_lang=self._lang,
        )
        return to_traditional_tw(cleaned) if is_zh else cleaned

    def speak(
        self,
        text: str,
        rate: int = 1,
        interrupt: bool = True,
        voice: str | None = None,
        lang: str | None = None,
    ) -> bool:
        """Queue text to be spoken aloud (non-blocking)."""
        cleaned_voice = (voice or "").strip() or None
        cleaned_lang = (lang or "").strip().lower() or None
        cleaned = self.prepare_display_text(text, voice=cleaned_voice, lang=cleaned_lang)
        if not cleaned:
            return False
        clamped_rate = max(-10, min(10, int(rate)))
        cancel_sapi = False
        notify_immediately = False

        with self._lock:
            if self._closed:
                return False
            if self._muted:
                self._req_seq += 1
                muted_req_id = self._req_seq
            else:
                muted_req_id = None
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
                    lang=cleaned_lang,
                    started_notified=notify_immediately,
                )
                self._ensure_worker_locked()
                self._queue.put_nowait(job)

        if muted_req_id is not None:
            self._notify_muted(muted_req_id, cleaned)
            return True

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

    def _synthesize_segment(
        self,
        text: str,
        *,
        voice: str | None,
        speed: float,
        lang: str | None,
        is_zh: bool,
    ) -> tuple[Any, int]:
        if is_zh:
            if self._kokoro_zh.is_available():
                return self._kokoro_zh.synthesize(
                    text,
                    voice=voice,
                    speed=speed,
                    is_zh=True,
                )
            raise FileNotFoundError("Kokoro v1.1-zh Mandarin model not available")

        if self._kokoro.is_available():
            return self._kokoro.synthesize(
                text,
                voice=voice,
                speed=speed,
                lang=lang,
            )
        if self._kokoro_zh.is_available():
            return self._kokoro_zh.synthesize(
                text,
                voice=voice,
                speed=speed,
                is_zh=False,
            )
        raise FileNotFoundError("No English Kokoro ONNX model available")

    def _run_kokoro_job(self, job: _SpeechJob) -> bool:
        """Synthesize and play via Kokoro ONNX, pipelining multi-sentence utterances continuously."""
        speed = rate_to_speed(job.rate)
        is_cancelled = lambda: self._is_stale(job.gen)  # noqa: E731
        if is_cancelled():
            return False
        _target_voice, target_lang, is_zh = resolve_tts_routing(
            job.text,
            voice=job.voice,
            lang=job.lang,
            default_voice=self._voice,
            default_zh_voice=self._zh_voice,
            default_lang=self._lang,
        )
        sentences = split_sentences(job.text)
        if len(sentences) <= 1:
            samples, sample_rate = self._synthesize_segment(
                job.text,
                voice=job.voice,
                speed=speed,
                lang=target_lang,
                is_zh=is_zh,
            )
            if is_cancelled():
                return False
            return play_audio(
                samples,
                sample_rate,
                is_cancelled,
                self._stream_holder,
                self._stream_lock,
            )

        # Sentence-pipelined playback: synthesize sentence N+1 while sentence N plays.
        chunk_q: queue.Queue[tuple[Any, int] | None] = queue.Queue(maxsize=2)
        producer_error: list[BaseException] = []
        sentinel = None

        def _put_if_alive(item: tuple[Any, int] | None) -> bool:
            while not is_cancelled():
                try:
                    chunk_q.put(item, timeout=0.05)
                    return True
                except queue.Full:
                    continue
            return False

        def _producer() -> None:
            try:
                for sent in sentences:
                    if is_cancelled():
                        return
                    wav, sr = self._synthesize_segment(
                        sent,
                        voice=job.voice,
                        speed=speed,
                        lang=target_lang,
                        is_zh=is_zh,
                    )
                    if is_cancelled():
                        return
                    if not _put_if_alive((wav, sr)):
                        return
            except BaseException as exc:
                producer_error.append(exc)
            finally:
                _put_if_alive(sentinel)

        producer = threading.Thread(
            target=_producer,
            daemon=True,
            name="wcu-tts-prefetch",
        )
        producer.start()

        def _iter_chunks():
            while not is_cancelled():
                try:
                    item = chunk_q.get(timeout=0.05)
                except queue.Empty:
                    if not producer.is_alive() and chunk_q.empty():
                        break
                    continue
                if item is sentinel:
                    break
                yield item

        try:
            completed = play_audio_chunks(
                _iter_chunks(),
                is_cancelled,
                self._stream_holder,
                self._stream_lock,
            )
        finally:
            producer.join(timeout=0.5)

        if producer_error and not is_cancelled():
            raise producer_error[0]
        return completed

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
            _target_voice, _target_lang, is_zh = resolve_tts_routing(
                job.text,
                voice=job.voice,
                lang=job.lang,
                default_voice=self._voice,
                default_zh_voice=self._zh_voice,
                default_lang=self._lang,
            )
            can_use_kokoro = (
                self._configured_backend in ("auto", "kokoro")
                and (self._kokoro_zh.is_available() if is_zh else self._has_kokoro())
            )
            if can_use_kokoro:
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
        self._kokoro_zh.close()
