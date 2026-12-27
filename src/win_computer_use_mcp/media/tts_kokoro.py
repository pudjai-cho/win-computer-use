"""Offline Kokoro v1.0 ONNX English synthesizer, text helpers, and interruptible audio playback."""

from __future__ import annotations

import contextlib
import importlib.util
import logging
import re
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_KOKORO_VOICE = "am_santa"
MODEL_CANDIDATES: tuple[str, ...] = (
    "kokoro-v1.0.int8.onnx",
    "kokoro-v1.0.fp16.onnx",
    "kokoro-v1.0.onnx",
)
VOICES_FILENAME = "voices-v1.0.bin"
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？；])\s*")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_ZH_LANG_CODES = frozenset({"z", "zh", "cmn"})
_ZH_LANG_PREFIXES = ("zh-", "zh_", "cmn-", "cmn_")
_ZH_VOICE_PREFIXES = ("zf_", "zm_")
_EN_GB_VOICE_PREFIXES = ("bf_", "bm_")
_EN_US_VOICE_PREFIXES = ("af_", "am_")
_CHUNK_FRAMES = 2048
_TAIL_SILENCE_SEC = 0.12

_OPENCC_LOCK = threading.Lock()
_OPENCC_S2TWP: Any = None
_OPENCC_T2S: Any = None
_OPENCC_UNAVAILABLE = False


def contains_cjk(text: str) -> bool:
    """Return True if `text` contains any CJK Unified Ideograph."""
    return bool(text and _CJK_RE.search(text))


def is_chinese_lang(lang: str | None) -> bool:
    """Return True if `lang` identifies Mandarin Chinese."""
    norm = (lang or "").strip().lower()
    if not norm:
        return False
    return norm in _ZH_LANG_CODES or norm.startswith(_ZH_LANG_PREFIXES)


def is_chinese_voice(voice: str | None) -> bool:
    """Return True if `voice` uses a Kokoro Mandarin voice prefix (`zf_` / `zm_`)."""
    norm = (voice or "").strip().lower()
    return norm.startswith(_ZH_VOICE_PREFIXES)


def _get_opencc_converter(profile: str) -> Any:
    global _OPENCC_S2TWP, _OPENCC_T2S, _OPENCC_UNAVAILABLE
    if _OPENCC_UNAVAILABLE:
        return None
    with _OPENCC_LOCK:
        if _OPENCC_UNAVAILABLE:
            return None
        if profile == "s2twp" and _OPENCC_S2TWP is not None:
            return _OPENCC_S2TWP
        if profile == "t2s" and _OPENCC_T2S is not None:
            return _OPENCC_T2S
        try:
            from opencc import OpenCC

            conv = OpenCC(profile)
        except Exception as exc:
            _OPENCC_UNAVAILABLE = True
            logger.warning("OpenCC unavailable (%s); leaving Chinese text unconverted", exc)
            return None
        if profile == "s2twp":
            _OPENCC_S2TWP = conv
        elif profile == "t2s":
            _OPENCC_T2S = conv
        return conv


def to_traditional_tw(text: str) -> str:
    """Convert Simplified Chinese text to Taiwan Traditional Chinese with regional terms (`s2twp`)."""
    if not text or not contains_cjk(text):
        return text
    conv = _get_opencc_converter("s2twp")
    if conv is None:
        return text
    return str(conv.convert(text))


def to_simplified_for_g2p(text: str) -> str:
    """Convert Taiwan Traditional Chinese text back to Simplified character forms (`t2s`) for G2P."""
    if not text or not contains_cjk(text):
        return text
    conv = _get_opencc_converter("t2s")
    if conv is None:
        return text
    return str(conv.convert(text))


def resolve_tts_routing(
    text: str,
    *,
    voice: str | None = None,
    lang: str | None = None,
    default_voice: str = DEFAULT_KOKORO_VOICE,
    default_zh_voice: str = "zf_072",
    default_lang: str = "en-us",
) -> tuple[str, str, bool]:
    """Resolve `(voice, lang, is_zh)` from explicit args, voice prefix, or text script."""
    req_voice = (voice or "").strip() or None
    req_lang = (lang or "").strip().lower() or None

    if req_lang is not None:
        is_zh = is_chinese_lang(req_lang)
        resolved_lang = "zh" if is_zh else req_lang
    elif req_voice is not None:
        low_voice = req_voice.lower()
        if is_chinese_voice(low_voice):
            is_zh = True
            resolved_lang = "zh"
        elif low_voice.startswith(_EN_GB_VOICE_PREFIXES):
            is_zh = False
            resolved_lang = "en-gb"
        elif low_voice.startswith(_EN_US_VOICE_PREFIXES):
            is_zh = False
            resolved_lang = "en-us"
        else:
            is_zh = contains_cjk(text)
            resolved_lang = "zh" if is_zh else default_lang
    else:
        is_zh = contains_cjk(text)
        resolved_lang = "zh" if is_zh else default_lang

    if req_voice is not None:
        resolved_voice = req_voice
    elif is_zh:
        resolved_voice = default_zh_voice
    else:
        resolved_voice = default_voice
    return resolved_voice, resolved_lang, is_zh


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
        with contextlib.suppress(Exception):
            stream.abort()


def play_audio_chunks(
    chunks: Iterable[tuple[np.ndarray, int]],
    is_cancelled: Callable[[], bool],
    stream_holder: list[Any],
    lock: threading.Lock,
) -> bool:
    """Play a sequence of mono float32 `(samples, sample_rate)` chunks over one continuous OutputStream."""
    import sounddevice as sd

    stream: Any = None
    active_sr: int | None = None

    def _close_stream(*, drain: bool = False) -> None:
        nonlocal stream, active_sr
        if stream is None:
            return
        cur = stream
        stream = None
        active_sr = None
        if drain and not is_cancelled():
            with contextlib.suppress(Exception):
                cur.stop()
        with lock:
            if stream_holder[0] is cur:
                stream_holder[0] = None
        with contextlib.suppress(Exception):
            cur.close()

    def _write_array(cur_stream: Any, arr: np.ndarray) -> bool:
        for start in range(0, arr.size, _CHUNK_FRAMES):
            if is_cancelled():
                with contextlib.suppress(Exception):
                    cur_stream.abort()
                return False
            block = arr[start : start + _CHUNK_FRAMES].reshape(-1, 1)
            cur_stream.write(block)
        return True

    def _open_stream(sr: int) -> bool:
        nonlocal stream, active_sr
        new_stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32")
        with lock:
            if is_cancelled():
                with contextlib.suppress(Exception):
                    new_stream.close()
                return False
            stream_holder[0] = new_stream
        new_stream.start()
        stream = new_stream
        active_sr = sr
        return True

    try:
        for samples, sample_rate in chunks:
            if is_cancelled():
                if stream is not None:
                    with contextlib.suppress(Exception):
                        stream.abort()
                return False
            arr = np.asarray(samples, dtype=np.float32).reshape(-1)
            if arr.size == 0:
                continue
            sr = int(sample_rate)
            if stream is None or active_sr != sr:
                _close_stream(drain=True)
                if is_cancelled():
                    return False
                if not _open_stream(sr):
                    return False
            if not _write_array(stream, arr):
                return False
        if stream is not None and not is_cancelled():
            tail_frames = int(round((active_sr or 24000) * _TAIL_SILENCE_SEC))
            if tail_frames > 0 and not _write_array(
                stream, np.zeros(tail_frames, dtype=np.float32)
            ):
                return False
            _close_stream(drain=True)
        return not is_cancelled()
    except Exception:
        if is_cancelled():
            return False
        raise
    finally:
        _close_stream(drain=False)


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
    return play_audio_chunks(((arr, sample_rate),), is_cancelled, stream_holder, lock)


class KokoroSynthesizer:
    """Lazy-loaded offline Kokoro v1.0 ONNX English voice synthesizer."""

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
        if self._default_voice in self._voices:
            logger.warning(
                "Kokoro voice %r not found; falling back to %r",
                candidate,
                self._default_voice,
            )
            return self._default_voice
        if DEFAULT_KOKORO_VOICE in self._voices:
            logger.warning(
                "Kokoro voice %r not found; falling back to %r",
                candidate,
                DEFAULT_KOKORO_VOICE,
            )
            return DEFAULT_KOKORO_VOICE
        first = self._voices[0]
        logger.warning("Kokoro voice %r not found; falling back to %r", candidate, first)
        return first

    def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float = 1.0,
        lang: str | None = None,
    ) -> tuple[np.ndarray, int]:
        """Synthesize English text into `(mono_float32_samples, sample_rate)`."""
        target_voice, target_lang, _is_zh = resolve_tts_routing(
            text,
            voice=voice,
            lang=lang,
            default_voice=self._default_voice,
            default_lang=self._default_lang,
        )
        with self._lock:
            engine = self._ensure_loaded_locked()
            chosen_voice = self._resolve_voice(target_voice)
        samples, sample_rate = engine.create(
            text,
            voice=chosen_voice,
            speed=float(speed),
            lang=target_lang,
        )
        return np.asarray(samples, dtype=np.float32), int(sample_rate)

    def close(self) -> None:
        with self._lock:
            self._engine = None
            self._voices = ()
            self._loaded_model_path = None
