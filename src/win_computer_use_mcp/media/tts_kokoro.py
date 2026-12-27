"""Offline Kokoro ONNX neural TTS synthesizer and interruptible audio playback."""

from __future__ import annotations

from collections.abc import Callable
import importlib.util
import logging
from pathlib import Path
import re
import threading
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_KOKORO_VOICE = "am_michael"
MODEL_CANDIDATES: tuple[str, ...] = (
    "kokoro-v1.0.int8.onnx",
    "kokoro-v1.0.fp16.onnx",
    "kokoro-v1.0.onnx",
)
VOICES_FILENAME = "voices-v1.0.bin"
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_CHUNK_FRAMES = 2048


def resolve_kokoro_model_files(model_dir: Path | None) -> tuple[Path, Path] | None:
    """Return `(model_path, voices_path)` if Kokoro ONNX files exist in `model_dir`."""
    if model_dir is None:
        return None
    base = Path(model_dir)
    if not base.is_dir():
        return None
    voices_path = base / VOICES_FILENAME
    if not voices_path.is_file() or voices_path.stat().st_size <= 0:
        return None
    for name in MODEL_CANDIDATES:
        candidate = base / name
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate, voices_path
    return None


def rate_to_speed(rate: int) -> float:
    """Map SAPI-style rate (-10..10) to Kokoro playback speed (0.6..1.8)."""
    clamped = max(-10, min(10, int(rate)))
    return round(max(0.6, min(1.8, 1.0 + clamped * 0.05)), 2)


def split_sentences(text: str) -> list[str]:
    """Split text into sentence chunks for faster first audio and crisp cancellation."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(cleaned) if p.strip()]
    return parts if parts else [cleaned]


def abort_stream(stream_holder: list[Any], lock: threading.Lock) -> None:
    """Abort the active dedicated OutputStream without calling global sounddevice.stop()."""
    with lock:
        stream = stream_holder[0] if stream_holder else None
    if stream is not None:
        try:
            stream.abort()
        except Exception:
            pass


def play_audio(
    samples: np.ndarray,
    sample_rate: int,
    is_cancelled: Callable[[], bool],
    stream_holder: list[Any],
    lock: threading.Lock,
) -> bool:
    """Play mono float32 audio through a dedicated OutputStream; return False if cancelled."""
    if is_cancelled():
        return False
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return True

    import sounddevice as sd

    stream = sd.OutputStream(samplerate=int(sample_rate), channels=1, dtype="float32")
    with lock:
        if is_cancelled():
            try:
                stream.close()
            except Exception:
                pass
            return False
        stream_holder[0] = stream

    try:
        stream.start()
        for start in range(0, arr.size, _CHUNK_FRAMES):
            if is_cancelled():
                try:
                    stream.abort()
                except Exception:
                    pass
                return False
            chunk = arr[start : start + _CHUNK_FRAMES].reshape(-1, 1)
            stream.write(chunk)
        return not is_cancelled()
    except Exception:
        if is_cancelled():
            return False
        raise
    finally:
        with lock:
            if stream_holder[0] is stream:
                stream_holder[0] = None
        try:
            stream.close()
        except Exception:
            pass


class KokoroSynthesizer:
    """Lazy-loaded offline Kokoro ONNX voice synthesizer."""

    def __init__(
        self,
        model_dir: Path | None = None,
        *,
        default_voice: str = DEFAULT_KOKORO_VOICE,
        default_lang: str = "en-us",
    ) -> None:
        self._model_dir = Path(model_dir) if model_dir is not None else None
        self._default_voice = (default_voice or DEFAULT_KOKORO_VOICE).strip() or DEFAULT_KOKORO_VOICE
        self._default_lang = (default_lang or "en-us").strip().lower() or "en-us"
        self._lock = threading.Lock()
        self._engine: Any = None
        self._voices: tuple[str, ...] = ()
        self._loaded_model_path: Path | None = None

    @property
    def default_voice(self) -> str:
        return self._default_voice

    @property
    def default_lang(self) -> str:
        return self._default_lang

    @property
    def model_path(self) -> Path | None:
        if self._loaded_model_path is not None:
            return self._loaded_model_path
        resolved = resolve_kokoro_model_files(self._model_dir)
        return resolved[0] if resolved is not None else None

    def is_available(self) -> bool:
        """Check whether `kokoro_onnx` and local model files exist without importing ONNX Runtime."""
        if resolve_kokoro_model_files(self._model_dir) is None:
            return False
        return importlib.util.find_spec("kokoro_onnx") is not None

    def _ensure_loaded_locked(self) -> Any:
        if self._engine is not None:
            return self._engine
        resolved = resolve_kokoro_model_files(self._model_dir)
        if resolved is None:
            raise FileNotFoundError(
                f"Kokoro ONNX model files not found in {self._model_dir!r}"
            )
        model_path, voices_path = resolved
        from kokoro_onnx import Kokoro

        logger.info("Loading Kokoro ONNX model %s", model_path.name)
        engine = Kokoro(str(model_path), str(voices_path))
        try:
            voices = tuple(sorted(str(v) for v in engine.get_voices()))
        except Exception:
            voices = ()
        self._engine = engine
        self._voices = voices
        self._loaded_model_path = model_path
        return engine

    def _resolve_voice(self, requested: str | None) -> str:
        candidate = (requested or self._default_voice).strip() or self._default_voice
        if not self._voices or candidate in self._voices:
            return candidate
        if DEFAULT_KOKORO_VOICE in self._voices:
            logger.warning(
                "Kokoro voice %r not found; falling back to %r",
                candidate,
                DEFAULT_KOKORO_VOICE,
            )
            return DEFAULT_KOKORO_VOICE
        fallback = self._voices[0]
        logger.warning("Kokoro voice %r not found; falling back to %r", candidate, fallback)
        return fallback

    def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float = 1.0,
        lang: str | None = None,
    ) -> tuple[np.ndarray, int]:
        """Synthesize text into `(mono_float32_samples, sample_rate)`."""
        with self._lock:
            engine = self._ensure_loaded_locked()
            chosen_voice = self._resolve_voice(voice)
        chosen_lang = (lang or self._default_lang).strip().lower() or self._default_lang
        samples, sample_rate = engine.create(
            text,
            voice=chosen_voice,
            speed=float(speed),
            lang=chosen_lang,
        )
        return np.asarray(samples, dtype=np.float32), int(sample_rate)

    def close(self) -> None:
        with self._lock:
            self._engine = None
            self._voices = ()
            self._loaded_model_path = None
