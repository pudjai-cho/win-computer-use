"""Direct onnxruntime CPU-only Kokoro v1.1-zh Mandarin TTS with tone sandhi and Taiwan overrides."""

from __future__ import annotations

import importlib.util
import logging
import os
import re
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from .tts_kokoro import contains_cjk, to_simplified_for_g2p, to_traditional_tw

logger = logging.getLogger(__name__)

DEFAULT_KOKORO_V11_ZH_VOICE = "zf_001"
DEFAULT_KOKORO_V11_EN_VOICE = "af_maple"
V11_SAMPLE_RATE = 24000
V11_MAX_PHONEME_TOKENS = 500
V11_STYLE_SLOTS = 510
V11_STYLE_DIM = 256
V11_MODEL_CANDIDATES: tuple[str, ...] = ("model.int8.onnx", "model.onnx")
V11_SUBDIR_CANDIDATES: tuple[str, ...] = (
    "kokoro-int8-multi-lang-v1_1",
    "kokoro-multi-lang-v1_1",
)

# Verified against kokoro-int8-multi-lang-v1_1/tokens.txt and lexicon-zh.txt.
TAIWAN_ZH_LEXICON_OVERRIDES: dict[str, tuple[str, ...]] = {
    "垃圾": ("ㄌ", "ㄜ", "4", "ㄙ", "ㄜ", "4"),  # TW lè sè (CN lā jī)
    "星期": ("ㄒ", "应", "1", "ㄑ", "ㄧ", "2"),  # TW xīng qí (CN xīng qī)
    "研究": ("言", "2", "ㄐ", "又", "4"),  # TW yán jiù (CN yán jiū)
    "企业": ("ㄑ", "ㄧ", "4", "ㄝ", "4"),  # TW qì yè (CN qǐ yè)
    "法国": ("ㄈ", "ㄚ", "4", "ㄍ", "我", "2"),  # TW fà guó (CN fǎ guó)
    "危险": ("为", "2", "ㄒ", "言", "3"),  # TW wéi xiǎn (CN wēi xiǎn)
    "品质": ("ㄆ", "阴", "3", "ㄓ", "十", "2"),  # TW pǐn zhí (CN pǐn zhì)
    "微软": ("为", "2", "ㄖ", "万", "3"),  # TW wéi ruǎn (CN wēi ruǎn)
}

LEGACY_V10_VOICE_ALIASES: dict[str, str] = {
    "zf_xiaobei": "zf_001",
    "zf_xiaoni": "zf_002",
    "zf_xiaoxiao": "zf_003",
    "zf_xiaoyi": "zf_004",
    "zm_yunjian": "zm_009",
    "zm_yunxi": "zm_010",
    "zm_yunxia": "zm_011",
    "zm_yunyang": "zm_012",
}

_PUNCT_MAP: dict[str, str] = {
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
    "…": "…",
    ",": ",",
    ".": ".",
    "!": "!",
    "?": "?",
    ";": ";",
    ":": ":",
    "(": "(",
    ")": ")",
    '"': '"',
    "“": "“",
    "”": "”",
    "—": "—",
    "/": "/",
}
_CLAUSE_PUNCT_TOKENS: frozenset[str] = frozenset({";", ":", ",", ".", "!", "?", "…", "—"})
_TONE_DIGITS: frozenset[str] = frozenset({"1", "2", "3", "4", "5"})
_CN_DIGIT_CHARS: frozenset[str] = frozenset("零〇一二两三四五六七八九十百千万亿")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|\d+")


def _is_valid_v11_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    has_model = any(
        (path / name).is_file() and (path / name).stat().st_size > 0
        for name in V11_MODEL_CANDIDATES
    )
    if not has_model:
        return False
    for required in ("voices.bin", "tokens.txt", "lexicon-zh.txt"):
        target = path / required
        if not target.is_file() or target.stat().st_size <= 0:
            return False
    return True


def resolve_kokoro_v11_dir(model_dir: Path | None) -> Path | None:
    """Resolve a Kokoro v1.1-zh model folder (accepts folder directly or parent directory)."""
    if model_dir is None:
        return None
    base = Path(model_dir)
    if _is_valid_v11_dir(base):
        return base
    for sub in V11_SUBDIR_CANDIDATES:
        candidate = base / sub
        if _is_valid_v11_dir(candidate):
            return candidate
    return None


def _resolve_v11_model_file(resolved_dir: Path) -> Path:
    for name in V11_MODEL_CANDIDATES:
        candidate = resolved_dir / name
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    raise FileNotFoundError(f"No Kokoro v1.1 ONNX model found in {resolved_dir!r}")


def _convert_arabic_numbers(text: str) -> str:
    try:
        import cn2an
    except Exception:
        return text

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            if raw.endswith("%"):
                return f"百分之{cn2an.an2cn(raw[:-1], 'low')}"
            if match.end() < len(text) and text[match.end()] == "年" and len(raw) == 4 and raw.isdigit():
                digit_map = str.maketrans("0123456789", "零一二三四五六七八九")
                return raw.translate(digit_map)
            return str(cn2an.an2cn(raw, "low"))
        except Exception:
            return raw

    return _NUM_RE.sub(_replace, text)


def prepare_zh_text_for_v11(text: str) -> str:
    """Keep Taiwan wording via OpenCC `s2twp -> t2s`, convert Arabic numerals, and tidy punctuation."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    trad = to_traditional_tw(cleaned)
    simp = to_simplified_for_g2p(trad)
    simp = simp.replace("……", "…")
    simp = _convert_arabic_numbers(simp)
    return " ".join(simp.split())


def apply_mandarin_tone_sandhi(syllables: list[tuple[str, list[str]]]) -> list[str]:
    """Apply common Mandarin tone sandhi (`不`, `一`, and 3rd-tone `3+3 -> 2+3`) over a syllable run."""
    if not syllables:
        return []
    out_syllables = [(ch, list(toks)) for ch, toks in syllables]
    n = len(out_syllables)

    def _tone_of(idx: int) -> str | None:
        toks = out_syllables[idx][1]
        if toks and toks[-1] in _TONE_DIGITS:
            return toks[-1]
        return None

    def _set_tone(idx: int, tone: str) -> None:
        toks = out_syllables[idx][1]
        if toks and toks[-1] in _TONE_DIGITS:
            toks[-1] = tone

    # 1. `不` and `一` sandhi based on following syllable tone.
    for i in range(n - 1):
        ch = out_syllables[i][0]
        cur_tone = _tone_of(i)
        next_tone = _tone_of(i + 1)
        if cur_tone is None or next_tone is None:
            continue
        if ch == "不" and next_tone == "4":
            _set_tone(i, "2")
        elif ch == "一":
            prev_ch = out_syllables[i - 1][0] if i > 0 else ""
            if prev_ch == "第" or prev_ch in _CN_DIGIT_CHARS:
                continue
            if next_tone == "4":
                _set_tone(i, "2")
            elif next_tone in {"1", "2", "3"}:
                _set_tone(i, "4")

    # 2. 3rd-tone sandhi (`3 + 3 -> 2 + 3`, converting all but the last in a contiguous run).
    i = 0
    while i < n:
        if _tone_of(i) == "3":
            j = i
            while j < n and _tone_of(j) == "3":
                j += 1
            for k in range(i, j - 1):
                _set_tone(k, "2")
            i = j
        else:
            i += 1

    flat: list[str] = []
    for _ch, toks in out_syllables:
        flat.extend(toks)
    return flat


def resolve_v11_speaker_id(
    requested: str | None,
    *,
    is_zh: bool,
    voices: Sequence[str],
    default_zh_voice: str = DEFAULT_KOKORO_V11_ZH_VOICE,
    default_en_voice: str = DEFAULT_KOKORO_V11_EN_VOICE,
) -> tuple[int, str]:
    """Resolve a voice name, legacy v1.0 alias, or numeric sid string to `(sid, voice_name)`."""
    count = len(voices)
    if count <= 0:
        return 0, default_zh_voice if is_zh else default_en_voice
    name_to_sid = {name.lower(): idx for idx, name in enumerate(voices)}

    def _lookup(raw: str | None) -> tuple[int, str] | None:
        token = (raw or "").strip().lower()
        if not token:
            return None
        if token.isdigit():
            sid = max(0, min(count - 1, int(token)))
            return sid, voices[sid]
        if token in name_to_sid:
            sid = name_to_sid[token]
            return sid, voices[sid]
        aliased = LEGACY_V10_VOICE_ALIASES.get(token)
        if aliased and aliased.lower() in name_to_sid:
            sid = name_to_sid[aliased.lower()]
            return sid, voices[sid]
        return None

    fallback_name = default_zh_voice if is_zh else default_en_voice
    default_name = DEFAULT_KOKORO_V11_ZH_VOICE if is_zh else DEFAULT_KOKORO_V11_EN_VOICE
    for candidate in (requested, fallback_name, default_name):
        hit = _lookup(candidate)
        if hit is not None:
            return hit
    return 0, voices[0]


def _default_num_threads() -> int:
    cpus = os.cpu_count() or 4
    return min(6, max(2, cpus // 2))


def _load_tokens(path: Path) -> dict[str, int]:
    tok2id: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        if " " not in line:
            continue
        sym, idx_str = line.rsplit(" ", 1)
        if not sym:
            sym = " "
        try:
            tok2id[sym] = int(idx_str)
        except ValueError:
            continue
    return tok2id


def _load_lexicon(path: Path, *, lowercase_keys: bool = False) -> dict[str, tuple[str, ...]]:
    lex: dict[str, tuple[str, ...]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        key = parts[0].lower() if lowercase_keys else parts[0]
        lex.setdefault(key, tuple(parts[1:]))
    return lex


def _chunk_token_ids(
    ids: list[int], clause_break_ids: frozenset[int], space_id: int | None
) -> list[list[int]]:
    if len(ids) <= V11_MAX_PHONEME_TOKENS:
        return [ids] if ids else []
    chunks: list[list[int]] = []
    start = 0
    total = len(ids)
    while start < total:
        end = min(total, start + V11_MAX_PHONEME_TOKENS)
        if end < total:
            split_at = -1
            for idx in range(end - 1, start, -1):
                if ids[idx] in clause_break_ids:
                    split_at = idx + 1
                    break
            if split_at == -1 and space_id is not None:
                for idx in range(end - 1, start, -1):
                    if ids[idx] == space_id:
                        split_at = idx + 1
                        break
            if split_at > start:
                end = split_at
        chunk = ids[start:end]
        if chunk:
            chunks.append(chunk)
        start = end
    return chunks


class KokoroV11ZhSynthesizer:
    """Lazy-loaded pure-onnxruntime CPU Kokoro v1.1-zh synthesizer (103 voices)."""

    def __init__(
        self,
        model_dir: Path | None = None,
        *,
        default_zh_voice: str = DEFAULT_KOKORO_V11_ZH_VOICE,
        default_en_voice: str = DEFAULT_KOKORO_V11_EN_VOICE,
        num_threads: int | None = None,
    ) -> None:
        self._model_dir = Path(model_dir) if model_dir is not None else None
        self._default_zh_voice = (
            (default_zh_voice or DEFAULT_KOKORO_V11_ZH_VOICE).strip() or DEFAULT_KOKORO_V11_ZH_VOICE
        )
        self._default_en_voice = (
            (default_en_voice or DEFAULT_KOKORO_V11_EN_VOICE).strip() or DEFAULT_KOKORO_V11_EN_VOICE
        )
        self._num_threads = (
            max(1, int(num_threads)) if num_threads is not None else _default_num_threads()
        )
        self._lock = threading.Lock()
        self._session: Any = None
        self._voices_arr: np.ndarray | None = None
        self._voice_names: tuple[str, ...] = ()
        self._tok2id: dict[str, int] = {}
        self._zh_lex: dict[str, tuple[str, ...]] = {}
        self._en_lex: dict[str, tuple[str, ...]] = {}
        self._jieba: Any = None
        self._loaded_model_path: Path | None = None

    @property
    def default_zh_voice(self) -> str:
        return self._default_zh_voice

    @property
    def default_en_voice(self) -> str:
        return self._default_en_voice

    @property
    def model_path(self) -> Path | None:
        if self._loaded_model_path is not None:
            return self._loaded_model_path
        resolved_dir = resolve_kokoro_v11_dir(self._model_dir)
        if resolved_dir is None:
            return None
        try:
            return _resolve_v11_model_file(resolved_dir)
        except FileNotFoundError:
            return None

    def is_available(self) -> bool:
        """Check whether `onnxruntime` and v1.1-zh model files exist without importing ONNX Runtime."""
        if resolve_kokoro_v11_dir(self._model_dir) is None:
            return False
        return importlib.util.find_spec("onnxruntime") is not None

    def _ensure_loaded_locked(self) -> None:
        if self._session is not None:
            return
        resolved_dir = resolve_kokoro_v11_dir(self._model_dir)
        if resolved_dir is None:
            raise FileNotFoundError(
                f"Kokoro v1.1-zh model files not found in {self._model_dir!r}"
            )
        model_file = _resolve_v11_model_file(resolved_dir)
        import onnxruntime as ort

        logger.info("Loading Kokoro v1.1-zh ONNX model %s (threads=%d)", model_file.name, self._num_threads)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = self._num_threads
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(model_file), opts, providers=["CPUExecutionProvider"])

        raw_voices = np.fromfile(str(resolved_dir / "voices.bin"), dtype=np.float32)
        slot_stride = V11_STYLE_SLOTS * V11_STYLE_DIM
        if raw_voices.size == 0 or raw_voices.size % slot_stride != 0:
            raise ValueError(f"Unexpected voices.bin size: {raw_voices.size} floats")
        num_speakers = raw_voices.size // slot_stride
        voices_arr = raw_voices.reshape(num_speakers, V11_STYLE_SLOTS, V11_STYLE_DIM)

        meta = session.get_modelmeta().custom_metadata_map or {}
        raw_names = meta.get("speaker_names", "")
        parsed_names = [n.strip() for n in raw_names.split(",") if n.strip()]
        if len(parsed_names) == num_speakers:
            voice_names = tuple(parsed_names)
        else:
            voice_names = tuple(f"speaker_{i}" for i in range(num_speakers))

        tok2id = _load_tokens(resolved_dir / "tokens.txt")
        zh_lex = _load_lexicon(resolved_dir / "lexicon-zh.txt")
        zh_lex.update(TAIWAN_ZH_LEXICON_OVERRIDES)

        en_lex: dict[str, tuple[str, ...]] = {}
        en_lex_path = resolved_dir / "lexicon-us-en.txt"
        if en_lex_path.is_file():
            en_lex = _load_lexicon(en_lex_path, lowercase_keys=True)

        jieba_mod: Any = None
        if importlib.util.find_spec("jieba") is not None:
            import jieba

            jieba.setLogLevel(logging.WARNING)
            jieba_mod = jieba

        self._session = session
        self._voices_arr = voices_arr
        self._voice_names = voice_names
        self._tok2id = tok2id
        self._zh_lex = zh_lex
        self._en_lex = en_lex
        self._jieba = jieba_mod
        self._loaded_model_path = model_file

    def list_voices(self) -> tuple[str, ...]:
        with self._lock:
            self._ensure_loaded_locked()
            return self._voice_names

    def _lookup_en_word(self, word: str) -> list[str]:
        low = word.lower()
        hit = self._en_lex.get(low)
        if hit is not None:
            return list(hit)
        parts = [p.lower() for p in _CAMEL_SPLIT_RE.findall(word)]
        if len(parts) > 1:
            out: list[str] = []
            for p in parts:
                p_hit = self._en_lex.get(p)
                if p_hit is not None:
                    if out:
                        out.append(" ")
                    out.extend(p_hit)
            if out:
                return out
        # Last resort: spell individual letters that appear in the English lexicon.
        spelled: list[str] = []
        for ch in low:
            c_hit = self._en_lex.get(ch)
            if c_hit is not None:
                if spelled:
                    spelled.append(" ")
                spelled.extend(c_hit)
        return spelled

    def _text_to_token_ids(self, text: str, *, is_zh: bool) -> list[int]:
        prepared = prepare_zh_text_for_v11(text) if is_zh else " ".join((text or "").split())
        if not prepared:
            return []

        segments = self._jieba.lcut(prepared) if (is_zh and self._jieba is not None) else prepared.split()
        if not is_zh:
            # Re-attach punctuation tokens cleanly for pure English fallback.
            expanded: list[str] = []
            for word in segments:
                expanded.extend(re.findall(r"[A-Za-z0-9'-]+|[^A-Za-z0-9'-]", word))
            segments = expanded

        syms: list[str] = []
        sandhi_run: list[tuple[str, list[str]]] = []

        def _flush_sandhi() -> None:
            if sandhi_run:
                syms.extend(apply_mandarin_tone_sandhi(sandhi_run))
                sandhi_run.clear()

        def _append_en(word: str) -> None:
            en_syms = self._lookup_en_word(word)
            if not en_syms:
                return
            _flush_sandhi()
            if syms and syms[-1] != " ":
                syms.append(" ")
            syms.extend(en_syms)
            syms.append(" ")

        for seg in segments:
            seg = seg.strip()
            if not seg:
                continue
            if seg in TAIWAN_ZH_LEXICON_OVERRIDES:
                _flush_sandhi()
                syms.extend(TAIWAN_ZH_LEXICON_OVERRIDES[seg])
                continue
            if len(seg) > 1 and seg in self._zh_lex:
                _flush_sandhi()
                syms.extend(self._zh_lex[seg])
                continue
            if _EN_WORD_RE.fullmatch(seg):
                _append_en(seg)
                continue
            pos = 0
            while pos < len(seg):
                ch = seg[pos]
                if ch in _PUNCT_MAP:
                    _flush_sandhi()
                    syms.append(_PUNCT_MAP[ch])
                    pos += 1
                    continue
                if contains_cjk(ch):
                    ch_hit = self._zh_lex.get(ch)
                    if ch_hit is not None:
                        sandhi_run.append((ch, list(ch_hit)))
                    pos += 1
                    continue
                en_match = _EN_WORD_RE.match(seg, pos)
                if en_match:
                    _append_en(en_match.group(0))
                    pos = en_match.end()
                    continue
                pos += 1
        _flush_sandhi()

        ids: list[int] = []
        for sym in syms:
            tid = self._tok2id.get(sym)
            if tid is not None:
                ids.append(tid)
        return ids

    def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float = 1.0,
        is_zh: bool = True,
    ) -> tuple[np.ndarray, int]:
        """Synthesize text into `(mono_float32_samples, 24000)` on CPU."""
        with self._lock:
            self._ensure_loaded_locked()
            session = self._session
            voices_arr = self._voices_arr
            voice_names = self._voice_names
            tok2id = self._tok2id
            if session is None or voices_arr is None:
                raise RuntimeError("Kokoro v1.1-zh session failed to initialize")
            sid, _chosen_name = resolve_v11_speaker_id(
                voice,
                is_zh=is_zh,
                voices=voice_names,
                default_zh_voice=self._default_zh_voice,
                default_en_voice=self._default_en_voice,
            )
            token_ids = self._text_to_token_ids(text, is_zh=is_zh)

        if not token_ids:
            return np.zeros(0, dtype=np.float32), V11_SAMPLE_RATE

        clause_break_ids = frozenset(
            tok2id[p] for p in _CLAUSE_PUNCT_TOKENS if p in tok2id
        )
        space_id = tok2id.get(" ")
        chunks = _chunk_token_ids(token_ids, clause_break_ids, space_id)
        speed_arr = np.array([max(0.5, min(2.0, float(speed)))], dtype=np.float32)

        wave_parts: list[np.ndarray] = []
        for chunk in chunks:
            padded = [0, *chunk, 0]
            style_idx = min(max(0, len(padded) - 2), V11_STYLE_SLOTS - 1)
            style = voices_arr[sid, style_idx : style_idx + 1, :]
            tokens_arr = np.array([padded], dtype=np.int64)
            out = session.run(
                None,
                {"tokens": tokens_arr, "style": style, "speed": speed_arr},
            )[0]
            arr = np.asarray(out, dtype=np.float32).reshape(-1)
            if arr.size:
                wave_parts.append(arr)

        if not wave_parts:
            return np.zeros(0, dtype=np.float32), V11_SAMPLE_RATE
        combined = wave_parts[0] if len(wave_parts) == 1 else np.concatenate(wave_parts)
        return np.asarray(combined, dtype=np.float32), V11_SAMPLE_RATE

    def close(self) -> None:
        with self._lock:
            self._session = None
            self._voices_arr = None
            self._voice_names = ()
            self._tok2id = {}
            self._zh_lex = {}
            self._en_lex = {}
            self._jieba = None
            self._loaded_model_path = None
