"""Offline Kokoro ONNX neural TTS synthesizer and interruptible audio playback."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import importlib.util
import inspect
import logging
from pathlib import Path
import re
import threading
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_KOKORO_VOICE = "am_santa"
DEFAULT_KOKORO_ZH_VOICE = "zf_xiaobei"
MODEL_CANDIDATES: tuple[str, ...] = (
    "kokoro-v1.0.int8.onnx",
    "kokoro-v1.0.fp16.onnx",
    "kokoro-v1.0.onnx",
)
VOICES_FILENAME = "voices-v1.0.bin"
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？；])\s*")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_EN_INLINE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+.-]*")
_ZH_LANG_CODES = frozenset({"z", "zh", "cmn"})
_ZH_LANG_PREFIXES = ("zh-", "zh_", "cmn-", "cmn_")
_ZH_VOICE_PREFIXES = ("zf_", "zm_")
_EN_GB_VOICE_PREFIXES = ("bf_", "bm_")
_EN_US_VOICE_PREFIXES = ("af_", "am_")
_CJK_PUNCT_TRANSLATE = str.maketrans(
    {
        "，": ",",
        "。": ".",
        "！": "!",
        "？": "?",
        "；": ";",
        "：": ":",
        "、": ",",
        "（": "(",
        "）": ")",
        "「": "“",
        "」": "”",
        "『": "“",
        "』": "”",
    }
)
_CHUNK_FRAMES = 2048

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
    default_zh_voice: str = DEFAULT_KOKORO_ZH_VOICE,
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
        try:
            stream.abort()
        except Exception:
            pass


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

    def _close_stream() -> None:
        nonlocal stream, active_sr
        if stream is None:
            return
        cur = stream
        stream = None
        active_sr = None
        with lock:
            if stream_holder[0] is cur:
                stream_holder[0] = None
        try:
            cur.close()
        except Exception:
            pass

    def _open_stream(sr: int) -> bool:
        nonlocal stream, active_sr
        new_stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32")
        with lock:
            if is_cancelled():
                try:
                    new_stream.close()
                except Exception:
                    pass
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
                    try:
                        stream.abort()
                    except Exception:
                        pass
                return False
            arr = np.asarray(samples, dtype=np.float32).reshape(-1)
            if arr.size == 0:
                continue
            sr = int(sample_rate)
            if stream is None or active_sr != sr:
                _close_stream()
                if not _open_stream(sr):
                    return False
            for start in range(0, arr.size, _CHUNK_FRAMES):
                if is_cancelled():
                    try:
                        stream.abort()
                    except Exception:
                        pass
                    return False
                block = arr[start : start + _CHUNK_FRAMES].reshape(-1, 1)
                stream.write(block)
        return not is_cancelled()
    except Exception:
        if is_cancelled():
            return False
        raise
    finally:
        _close_stream()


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
        default_zh_voice: str = DEFAULT_KOKORO_ZH_VOICE,
        default_lang: str = "en-us",
    ) -> None:
        self._model_dir = Path(model_dir) if model_dir is not None else None
        self._default_voice = (default_voice or DEFAULT_KOKORO_VOICE).strip() or DEFAULT_KOKORO_VOICE
        self._default_zh_voice = (
            (default_zh_voice or DEFAULT_KOKORO_ZH_VOICE).strip() or DEFAULT_KOKORO_ZH_VOICE
        )
        self._default_lang = (default_lang or "en-us").strip().lower() or "en-us"
        self._lock = threading.Lock()
        self._engine: Any = None
        self._zh_g2p: Any = None
        self._zh_g2p_accepts_en: bool = False
        self._voices: tuple[str, ...] = ()
        self._loaded_model_path: Path | None = None

    @property
    def default_voice(self) -> str:
        return self._default_voice

    @property
    def default_zh_voice(self) -> str:
        return self._default_zh_voice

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

    def _ensure_zh_g2p_locked(self, engine: Any) -> Any:
        if self._zh_g2p is not None:
            return self._zh_g2p
        from misaki import zh

        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(zh.ZHG2P.__init__).parameters
        except (TypeError, ValueError):
            params = {}
        if "version" in params:
            kwargs["version"] = "1.0"
        if "en_callable" in params:
            kwargs["en_callable"] = lambda en_text: engine.tokenizer.phonemize(en_text, "en-us")
            self._zh_g2p_accepts_en = True
        else:
            self._zh_g2p_accepts_en = False
        g2p = zh.ZHG2P(**kwargs)
        self._zh_g2p = g2p
        return g2p

    def _phonemize_zh(self, engine: Any, text: str) -> str:
        """Convert Chinese (with optional inline English) into Kokoro v1.0 tonal IPA phonemes."""
        with self._lock:
            zh_g2p = self._ensure_zh_g2p_locked(engine)
            accepts_en = self._zh_g2p_accepts_en

        trad_text = to_traditional_tw(text)
        g2p_text = to_simplified_for_g2p(trad_text).translate(_CJK_PUNCT_TRANSLATE)
        g2p_text = g2p_text.replace("……", "…")
        if not g2p_text.strip():
            return ""

        def _call_zh_g2p(segment: str) -> str:
            out = zh_g2p(segment)
            if isinstance(out, tuple):
                return str(out[0])
            return str(out)

        if accepts_en:
            raw_phonemes = _call_zh_g2p(g2p_text)
        else:
            parts: list[str] = []
            pos = 0
            for match in _EN_INLINE_RE.finditer(g2p_text):
                if match.start() > pos:
                    zh_part = g2p_text[pos : match.start()]
                    if zh_part.strip():
                        parts.append(_call_zh_g2p(zh_part).strip())
                en_part = match.group(0)
                if en_part.strip():
                    en_ph = engine.tokenizer.phonemize(en_part, "en-us").strip()
                    if en_ph:
                        parts.append(en_ph)
                pos = match.end()
            if pos < len(g2p_text):
                tail = g2p_text[pos:]
                if tail.strip():
                    parts.append(_call_zh_g2p(tail).strip())
            raw_phonemes = " ".join(p for p in parts if p)

        raw_phonemes = " ".join(raw_phonemes.split())
        vocab = getattr(getattr(engine, "tokenizer", None), "vocab", None)
        if vocab:
            unknown = sorted({ch for ch in raw_phonemes if ch not in vocab})
            if unknown:
                logger.debug("Filtering non-vocab Mandarin phoneme symbols: %s", unknown)
                raw_phonemes = "".join(ch for ch in raw_phonemes if ch in vocab)
                raw_phonemes = " ".join(raw_phonemes.split())
        return raw_phonemes.strip()

    def _resolve_voice(
        self,
        requested: str | None,
        *,
        fallback_default: str | None = None,
    ) -> str:
        fallback = (fallback_default or self._default_voice).strip() or self._default_voice
        candidate = (requested or fallback).strip() or fallback
        if not self._voices or candidate in self._voices:
            return candidate
        if fallback in self._voices:
            logger.warning(
                "Kokoro voice %r not found; falling back to %r",
                candidate,
                fallback,
            )
            return fallback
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
        """Synthesize text into `(mono_float32_samples, sample_rate)`."""
        target_voice, target_lang, is_zh = resolve_tts_routing(
            text,
            voice=voice,
            lang=lang,
            default_voice=self._default_voice,
            default_zh_voice=self._default_zh_voice,
            default_lang=self._default_lang,
        )
        with self._lock:
            engine = self._ensure_loaded_locked()
            chosen_voice = self._resolve_voice(
                target_voice,
                fallback_default=self._default_zh_voice if is_zh else self._default_voice,
            )
        if is_zh:
            try:
                phonemes = self._phonemize_zh(engine, text)
            except Exception as exc:
                logger.warning("misaki[zh] G2P failed (%s); falling back to cmn", exc)
                phonemes = ""
            if phonemes:
                samples, sample_rate = engine.create(
                    phonemes,
                    voice=chosen_voice,
                    speed=float(speed),
                    is_phonemes=True,
                )
            else:
                logger.warning("misaki[zh] produced empty phonemes; falling back to cmn")
                fallback_text = to_simplified_for_g2p(to_traditional_tw(text))
                samples, sample_rate = engine.create(
                    fallback_text,
                    voice=chosen_voice,
                    speed=float(speed),
                    lang="cmn",
                )
        else:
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
            self._zh_g2p = None
            self._zh_g2p_accepts_en = False
            self._voices = ()
            self._loaded_model_path = None
