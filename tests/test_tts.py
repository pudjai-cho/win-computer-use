"""Tests for Kokoro ONNX helpers, WindowsTTS subtitle callbacks, cancellation, and fallback."""

from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media import tts as tts_mod
from win_computer_use_mcp.media.tts import WindowsTTS
from win_computer_use_mcp.media.tts_kokoro import (
    _TAIL_SILENCE_SEC,
    contains_cjk,
    play_audio_chunks,
    rate_to_speed,
    resolve_kokoro_model_files,
    resolve_tts_routing,
    split_sentences,
    to_simplified_for_g2p,
    to_traditional_tw,
)
from win_computer_use_mcp.media.tts_kokoro_zh import (
    TAIWAN_ZH_LEXICON_OVERRIDES,
    apply_mandarin_tone_sandhi,
    prepare_zh_text_for_v11,
    resolve_kokoro_v11_dir,
    resolve_v11_speaker_id,
)


def _make_cfg(tmp_path: Path, **overrides) -> ComputerUseConfig:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    return ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
        tts_model_dir=tmp_path / "models",
        **overrides,
    )


def test_rate_to_speed_and_split_sentences() -> None:
    assert rate_to_speed(0) == 1.0
    assert rate_to_speed(1) == 1.05
    assert rate_to_speed(-10) == 0.6
    assert rate_to_speed(10) == 1.5
    assert rate_to_speed(99) == 1.5

    assert split_sentences("") == []
    assert split_sentences("   hello   world  ") == ["hello world"]
    assert split_sentences("First sentence. Second one! Third? Done.") == [
        "First sentence.",
        "Second one!",
        "Third?",
        "Done.",
    ]


def test_resolve_kokoro_model_files(tmp_path: Path) -> None:
    assert resolve_kokoro_model_files(None) is None
    missing = tmp_path / "missing"
    assert resolve_kokoro_model_files(missing) is None

    model_dir = tmp_path / "kokoro"
    model_dir.mkdir()
    assert resolve_kokoro_model_files(model_dir) is None

    voices = model_dir / "voices-v1.0.bin"
    voices.write_bytes(b"voices")
    assert resolve_kokoro_model_files(model_dir) is None

    fp32 = model_dir / "kokoro-v1.0.onnx"
    fp32.write_bytes(b"fp32")
    assert resolve_kokoro_model_files(model_dir) == (fp32, voices)

    int8 = model_dir / "kokoro-v1.0.int8.onnx"
    int8.write_bytes(b"int8")
    assert resolve_kokoro_model_files(model_dir) == (int8, voices)


def test_windows_tts_callbacks_and_interrupt_with_mock_kokoro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, int, object]] = []
    ev_lock = threading.Lock()
    done_ev = threading.Event()
    playing_first = threading.Event()
    release_first = threading.Event()

    def _on_start(req_id: int, text: str) -> None:
        with ev_lock:
            events.append(("start", req_id, text))

    def _on_end(req_id: int, cancelled: bool) -> None:
        with ev_lock:
            events.append(("end", req_id, cancelled))
        if req_id == 2:
            done_ev.set()

    def _fake_play(samples, sample_rate, is_cancelled, stream_holder, lock) -> bool:
        del samples, sample_rate, stream_holder, lock
        if not playing_first.is_set():
            playing_first.set()
            deadline = time.monotonic() + 2.0
            while not release_first.is_set() and time.monotonic() < deadline:
                if is_cancelled():
                    return False
                time.sleep(0.01)
        return not is_cancelled()

    monkeypatch.setattr(tts_mod, "play_audio", _fake_play)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    tts = WindowsTTS(config=cfg, on_speech_start=_on_start, on_speech_end=_on_end)
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
    monkeypatch.setattr(
        tts._kokoro,
        "synthesize",
        lambda text, **kw: (np.zeros(240, dtype=np.float32), 24000),
    )

    try:
        assert tts.speak("") is False
        assert tts.speak("First message.") is True
        # on_speech_start fires synchronously before returning
        with ev_lock:
            assert events[0] == ("start", 1, "First message.")
        assert playing_first.wait(timeout=2.0)

        # Interrupting with a second utterance must cancel #1 and not let #1 clear #2's subtitle.
        assert tts.speak("Second message.", interrupt=True) is True
        assert done_ev.wait(timeout=2.0)

        # Give worker a moment to verify stale #1 does not emit end after #2.
        time.sleep(0.05)
        with ev_lock:
            assert ("start", 2, "Second message.") in events
            assert ("end", 2, False) in events
            assert ("end", 1, False) not in events
            assert ("end", 1, True) not in events
    finally:
        release_first.set()
        tts.close()


def test_windows_tts_stop_cancels_active_and_fires_end_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, int, object]] = []
    playing = threading.Event()
    end_ev = threading.Event()

    def _on_start(req_id: int, text: str) -> None:
        events.append(("start", req_id, text))

    def _on_end(req_id: int, cancelled: bool) -> None:
        events.append(("end", req_id, cancelled))
        end_ev.set()

    def _fake_play(samples, sample_rate, is_cancelled, stream_holder, lock) -> bool:
        del samples, sample_rate, stream_holder, lock
        playing.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if is_cancelled():
                return False
            time.sleep(0.01)
        return True

    monkeypatch.setattr(tts_mod, "play_audio", _fake_play)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    tts = WindowsTTS(config=cfg, on_speech_start=_on_start, on_speech_end=_on_end)
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
    monkeypatch.setattr(
        tts._kokoro,
        "synthesize",
        lambda text, **kw: (np.zeros(240, dtype=np.float32), 24000),
    )

    try:
        assert tts.speak("Long running update.") is True
        assert playing.wait(timeout=2.0)
        tts.stop()
        assert end_ev.wait(timeout=1.0)
        assert ("start", 1, "Long running update.") in events
        assert ("end", 1, True) in events
        assert events.count(("end", 1, True)) == 1
    finally:
        tts.close()


def test_windows_tts_sapi_fallback_when_configured_or_missing_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = threading.Event()
    ended: list[tuple[int, bool]] = []

    cfg_missing = _make_cfg(tmp_path, tts_backend="auto")
    tts = WindowsTTS(
        config=cfg_missing,
        on_speech_end=lambda rid, c: (ended.append((rid, c)), done.set()),
    )
    assert tts.active_backend == "sapi"
    status = tts.status()
    assert status["model_ready"] is False
    assert status["active_backend"] == "sapi"
    assert status["configured_backend"] == "auto"

    sapi_mock = MagicMock(return_value=True)
    monkeypatch.setattr(tts._sapi, "send", sapi_mock)
    monkeypatch.setattr(tts_mod.time, "sleep", lambda _s: None)
    try:
        assert tts.speak("Fallback check.", rate=10) is True
        deadline = time.monotonic() + 2.0
        while not sapi_mock.called and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sapi_mock.call_count >= 1
        tts.stop()
        assert done.wait(timeout=1.0)
        assert ended == [(1, True)]
    finally:
        tts.close()

    # Kokoro runtime failure falls back to SAPI seamlessly
    cfg_kokoro = _make_cfg(tmp_path, tts_backend="kokoro")
    tts2 = WindowsTTS(config=cfg_kokoro)
    monkeypatch.setattr(tts2._kokoro, "is_available", lambda: True)

    def _boom(*_a, **_kw):
        raise RuntimeError("onnx boom")

    monkeypatch.setattr(tts2._kokoro, "synthesize", _boom)
    sapi_mock2 = MagicMock(return_value=True)
    monkeypatch.setattr(tts2._sapi, "send", sapi_mock2)
    try:
        assert tts2.speak("Recover via SAPI.") is True
        deadline = time.monotonic() + 2.0
        while not sapi_mock2.called and time.monotonic() < deadline:
            time.sleep(0.02)
        assert sapi_mock2.called
        assert tts2.active_backend == "sapi"
        assert "onnx boom" in (tts2.status()["last_error"] or "")
    finally:
        tts2.close()


def test_split_sentences_cjk_and_english() -> None:
    assert split_sentences("第一句。第二句！第三句？完成；最後一句") == [
        "第一句。",
        "第二句！",
        "第三句？",
        "完成；",
        "最後一句",
    ]
    assert split_sentences("First sentence. 第二句。 Done!") == [
        "First sentence.",
        "第二句。",
        "Done!",
    ]


def test_opencc_taiwan_traditional_and_g2p_simplified() -> None:
    src = "我用鼠标点击了软件"
    trad = to_traditional_tw(src)
    assert trad == "我用滑鼠點選了軟體"
    assert to_traditional_tw(trad) == trad
    assert to_simplified_for_g2p(trad) == "我用滑鼠点选了软体"

    eng = "Opening Chrome settings now."
    assert contains_cjk(eng) is False
    assert contains_cjk(trad) is True
    assert to_traditional_tw(eng) == eng
    assert to_simplified_for_g2p(eng) == eng


def test_resolve_tts_routing() -> None:
    assert resolve_tts_routing("Hello world.") == ("am_santa", "en-us", False)
    assert resolve_tts_routing("打開設定。") == ("zf_072", "zh", True)
    assert resolve_tts_routing("Hello", lang="zh-tw") == ("zf_072", "zh", True)
    assert resolve_tts_routing("你好", lang="en-us") == ("am_santa", "en-us", False)
    assert resolve_tts_routing("Hello", voice="zm_010") == ("zm_010", "zh", True)
    assert resolve_tts_routing("你好", voice="bm_george") == ("bm_george", "en-gb", False)
    assert resolve_tts_routing("Hello", voice="am_fenrir") == ("am_fenrir", "en-us", False)


def test_windows_tts_pipelines_sentences_and_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth_calls: list[str] = []
    chunk_lens: list[int] = []
    done = threading.Event()

    def _fake_play_chunks(chunks, is_cancelled, stream_holder, lock) -> bool:
        del stream_holder, lock
        for samples, _sr in chunks:
            if is_cancelled():
                return False
            chunk_lens.append(len(samples))
        return not is_cancelled()

    monkeypatch.setattr(tts_mod, "play_audio_chunks", _fake_play_chunks)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    assert cfg.tts_voice == "am_santa"
    assert cfg.tts_zh_voice == "zf_072"
    tts = WindowsTTS(config=cfg, on_speech_end=lambda _rid, _c: done.set())
    assert tts.status()["voice"] == "am_santa"
    assert tts.status()["zh_voice"] == "zf_072"
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
    monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: False)

    def _fake_synth(text, **kw):
        synth_calls.append(text)
        return np.zeros(480, dtype=np.float32), 24000

    monkeypatch.setattr(tts._kokoro, "synthesize", _fake_synth)
    try:
        full_text = "First sentence. Second sentence. Third sentence."
        assert tts.speak(full_text) is True
        assert done.wait(timeout=2.0)
        assert synth_calls == ["First sentence.", "Second sentence.", "Third sentence."]
        assert chunk_lens == [480, 480, 480]
    finally:
        tts.close()


def test_windows_tts_pipeline_stop_cancels_mid_utterance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_playing = threading.Event()
    ended: list[tuple[int, bool]] = []
    end_ev = threading.Event()

    def _fake_play_chunks(chunks, is_cancelled, stream_holder, lock) -> bool:
        del stream_holder, lock
        for idx, (_samples, _sr) in enumerate(chunks):
            if idx == 0:
                first_playing.set()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if is_cancelled():
                        return False
                    time.sleep(0.01)
            if is_cancelled():
                return False
        return not is_cancelled()

    monkeypatch.setattr(tts_mod, "play_audio_chunks", _fake_play_chunks)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    tts = WindowsTTS(
        config=cfg,
        on_speech_end=lambda rid, cancelled: (ended.append((rid, cancelled)), end_ev.set()),
    )
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
    monkeypatch.setattr(
        tts._kokoro,
        "synthesize",
        lambda text, **kw: (np.zeros(240, dtype=np.float32), 24000),
    )
    try:
        assert tts.speak("One. Two. Three.") is True
        assert first_playing.wait(timeout=2.0)
        tts.stop()
        assert end_ev.wait(timeout=1.0)
        assert ended == [(1, True)]
    finally:
        tts.close()


def test_windows_tts_dual_onnx_routing_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tts_mod, "play_audio", lambda *_a, **_kw: True)
    cfg = _make_cfg(tmp_path, tts_backend="auto")
    tts = WindowsTTS(config=cfg)
    calls: list[tuple[str, str, bool | None]] = []

    def _fake_v1(text, *, voice=None, speed=1.0, lang=None):
        del voice, speed, lang
        calls.append(("v1", text, None))
        return np.zeros(120, dtype=np.float32), 24000

    def _fake_v11(text, *, voice=None, speed=1.0, is_zh=True):
        del voice, speed
        calls.append(("v11", text, is_zh))
        return np.zeros(120, dtype=np.float32), 24000

    monkeypatch.setattr(tts._kokoro, "synthesize", _fake_v1)
    monkeypatch.setattr(tts._kokoro_zh, "synthesize", _fake_v11)

    try:
        # Both available: EN -> v1, ZH -> v1.1-zh
        monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
        monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: True)
        st = tts.status()
        assert st["en_backend"] == "kokoro_v1"
        assert st["zh_backend"] == "kokoro_v1_1_zh"
        tts._synthesize_segment("Hello.", voice=None, speed=1.0, lang="en-us", is_zh=False)
        tts._synthesize_segment("你好。", voice=None, speed=1.0, lang="zh", is_zh=True)
        assert calls[-2:] == [("v1", "Hello.", None), ("v11", "你好。", True)]

        # v1.1-zh unavailable for Mandarin -> zh_backend reports sapi (no v1.0 Mandarin fallback)
        monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: False)
        assert tts.status()["zh_backend"] == "sapi"
        with pytest.raises(FileNotFoundError):
            tts._synthesize_segment("測試。", voice=None, speed=1.0, lang="zh", is_zh=True)

        # v1 missing, v1.1-zh available: EN falls back to v1.1-zh (is_zh=False)
        monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: True)
        monkeypatch.setattr(tts._kokoro, "is_available", lambda: False)
        assert tts.status()["en_backend"] == "kokoro_v1_1_zh"
        tts._synthesize_segment("Fallback EN.", voice=None, speed=1.0, lang="en-us", is_zh=False)
        assert calls[-1] == ("v11", "Fallback EN.", False)
    finally:
        tts.close()


def test_resolve_kokoro_v11_dir_and_speakers(tmp_path: Path) -> None:
    assert resolve_kokoro_v11_dir(None) is None
    assert resolve_kokoro_v11_dir(tmp_path / "missing") is None

    nested = tmp_path / "models" / "kokoro-int8-multi-lang-v1_1"
    nested.mkdir(parents=True)
    assert resolve_kokoro_v11_dir(tmp_path / "models") is None

    for fn in ("model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-zh.txt"):
        (nested / fn).write_bytes(b"ok")
    assert resolve_kokoro_v11_dir(nested) == nested
    assert resolve_kokoro_v11_dir(tmp_path / "models") == nested

    voices = ("af_maple", "af_sol", "bf_vale", "zf_072", "zf_002", "zm_009", "zm_010")
    assert resolve_v11_speaker_id("zf_002", is_zh=True, voices=voices) == (4, "zf_002")
    assert resolve_v11_speaker_id("5", is_zh=True, voices=voices) == (5, "zm_009")
    assert resolve_v11_speaker_id("zf_xiaobei", is_zh=True, voices=voices) == (3, "zf_072")
    assert resolve_v11_speaker_id("unknown_voice", is_zh=True, voices=voices) == (3, "zf_072")
    assert resolve_v11_speaker_id(None, is_zh=False, voices=voices) == (0, "af_maple")


def test_prepare_zh_text_tone_sandhi_and_taiwan_overrides() -> None:
    prepared = prepare_zh_text_for_v11("我用鼠标点击了软件，2026年12月27日。")
    assert "滑鼠" in prepared
    assert "点选" in prepared
    assert "软体" in prepared
    assert "二零二六年十二月二十七日" in prepared

    # 3rd-tone sandhi: 3 + 3 -> 2 + 3
    assert apply_mandarin_tone_sandhi([("很", ["ㄏ", "ㄣ", "3"]), ("好", ["ㄏ", "ㄠ", "3"])]) == [
        "ㄏ", "ㄣ", "2", "ㄏ", "ㄠ", "3"
    ]
    # 不 + 4th tone -> 2nd tone
    assert apply_mandarin_tone_sandhi([("不", ["ㄅ", "ㄨ", "4"]), ("对", ["ㄉ", "ㄨ", "4"])]) == [
        "ㄅ", "ㄨ", "2", "ㄉ", "ㄨ", "4"
    ]
    # 一 + 4th tone -> 2nd tone; 一 + 1st/2nd/3rd -> 4th tone; 第一 stays 1st
    assert apply_mandarin_tone_sandhi([("一", ["ㄧ", "1"]), ("个", ["ㄍ", "ㄜ", "4"])]) == [
        "ㄧ", "2", "ㄍ", "ㄜ", "4"
    ]
    assert apply_mandarin_tone_sandhi([("一", ["ㄧ", "1"]), ("起", ["ㄑ", "ㄧ", "3"])]) == [
        "ㄧ", "4", "ㄑ", "ㄧ", "3"
    ]
    assert apply_mandarin_tone_sandhi([
        ("第", ["ㄉ", "ㄧ", "4"]),
        ("一", ["ㄧ", "1"]),
        ("个", ["ㄍ", "ㄜ", "4"]),
    ]) == ["ㄉ", "ㄧ", "4", "ㄧ", "1", "ㄍ", "ㄜ", "4"]

    for key in ("垃圾", "星期", "研究", "企业", "法国", "危险", "品质"):
        assert key in TAIWAN_ZH_LEXICON_OVERRIDES


def test_windows_tts_chinese_subtitles_converted_to_traditional_tw_and_routed_to_v11(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[int, str]] = []
    synth_calls: list[tuple[str, str | None, bool]] = []
    done = threading.Event()

    monkeypatch.setattr(tts_mod, "play_audio", lambda *_a, **_kw: True)
    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    tts = WindowsTTS(
        config=cfg,
        on_speech_start=lambda rid, text: started.append((rid, text)),
        on_speech_end=lambda _rid, _c: done.set(),
    )
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: False)
    monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: True)

    def _fake_synth(text, *, voice=None, speed=1.0, is_zh=True):
        del speed
        synth_calls.append((text, voice, is_zh))
        return np.zeros(240, dtype=np.float32), 24000

    monkeypatch.setattr(tts._kokoro_zh, "synthesize", _fake_synth)
    try:
        assert tts.prepare_display_text("我用鼠标点击了软件") == "我用滑鼠點選了軟體"
        assert tts.speak("我用鼠标点击了软件", lang="zh") is True
        assert done.wait(timeout=2.0)
        assert started == [(1, "我用滑鼠點選了軟體")]
        assert synth_calls == [("我用滑鼠點選了軟體", None, True)]
    finally:
        tts.close()


def test_real_kokoro_synthesis_if_model_installed() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    model_dir = repo_root / "models" / "kokoro"
    if resolve_kokoro_model_files(model_dir) is None:
        pytest.skip("Kokoro model files not installed locally")

    from win_computer_use_mcp.media.tts_kokoro import KokoroSynthesizer

    synth = KokoroSynthesizer(model_dir=model_dir, default_voice="am_santa", default_lang="en-us")
    try:
        assert synth.is_available() is True
        samples, sample_rate = synth.synthesize(
            "Subtitle test ready. Full utterance synthesized together.",
            speed=1.05,
        )
        assert sample_rate == 24000
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        assert samples.size > sample_rate // 2
    finally:
        synth.close()


def test_real_kokoro_v11_zh_mandarin_synthesis_if_model_installed() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    model_dir = repo_root / "models" / "kokoro-int8-multi-lang-v1_1"
    if resolve_kokoro_v11_dir(model_dir) is None:
        pytest.skip("Kokoro v1.1-zh model files not installed locally")

    from win_computer_use_mcp.media.tts_kokoro_zh import KokoroV11ZhSynthesizer

    synth = KokoroV11ZhSynthesizer(model_dir=model_dir, default_zh_voice="zf_001")
    try:
        assert synth.is_available() is True
        voices = synth.list_voices()
        assert len(voices) == 103
        assert "zf_001" in voices

        # Warm up session + jieba before timing warm CPU RTF.
        _ = synth.synthesize("你好。", is_zh=True)

        t0 = time.perf_counter()
        samples, sample_rate = synth.synthesize(
            "我用滑鼠點選了軟體，正在開啟 Chrome 設定視窗。",
            voice="zf_001",
            speed=1.0,
            is_zh=True,
        )
        gen_sec = time.perf_counter() - t0
        assert sample_rate == 24000
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        dur_sec = samples.size / sample_rate
        assert dur_sec > 1.0
        rms = float(np.sqrt(np.mean(samples**2)))
        assert rms > 0.01
        rtf = gen_sec / dur_sec
        assert rtf < 1.0, f"Expected CPU RTF < 1.0, got {rtf:.3f} ({gen_sec:.3f}s / {dur_sec:.3f}s)"
    finally:
        synth.close()


def _make_fake_sounddevice(
    events: list[tuple[str, object]],
    stream_holder: list[object],
    *,
    on_write=None,
    on_stop=None,
):
    class _FakeOutputStream:
        def __init__(self, samplerate: int, channels: int, dtype: str) -> None:
            self.samplerate = samplerate
            self.channels = channels
            self.dtype = dtype

        def start(self) -> None:
            events.append(("start", self.samplerate))

        def write(self, block: np.ndarray) -> None:
            arr = np.asarray(block, dtype=np.float32).copy()
            events.append(("write", arr))
            if on_write is not None:
                on_write(arr)

        def stop(self) -> None:
            events.append(("stop", stream_holder[0] is self))
            if on_stop is not None:
                on_stop()

        def abort(self) -> None:
            events.append(("abort", stream_holder[0] is self))

        def close(self) -> None:
            events.append(("close", stream_holder[0] is None))

    mod = types.ModuleType("sounddevice")
    mod.OutputStream = _FakeOutputStream  # type: ignore[attr-defined]
    return mod


def test_play_audio_chunks_pads_tail_and_drains_with_stop_before_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, object]] = []
    stream_holder: list[object] = [None]
    lock = threading.Lock()
    monkeypatch.setitem(sys.modules, "sounddevice", _make_fake_sounddevice(events, stream_holder))

    samples = np.linspace(-0.5, 0.5, 512, dtype=np.float32)
    completed = play_audio_chunks(((samples, 24000),), lambda: False, stream_holder, lock)

    assert completed is True
    assert stream_holder[0] is None
    assert [name for name, _ in events] == ["start", "write", "write", "write", "stop", "close"]
    np.testing.assert_allclose(events[1][1].reshape(-1), samples)  # type: ignore[union-attr]
    expected_tail = int(round(24000 * _TAIL_SILENCE_SEC))
    tail_chunks = [np.asarray(data).reshape(-1) for name, data in events[2:-2] if name == "write"]
    tail = np.concatenate(tail_chunks)
    assert tail.size == expected_tail
    assert np.all(tail == 0.0)
    assert events[-2] == ("stop", True)
    assert events[-1] == ("close", True)


def test_play_audio_chunks_cancel_aborts_without_draining_or_tail_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, object]] = []
    stream_holder: list[object] = [None]
    lock = threading.Lock()
    cancelled = False

    def _on_write(_arr: np.ndarray) -> None:
        nonlocal cancelled
        cancelled = True

    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        _make_fake_sounddevice(events, stream_holder, on_write=_on_write),
    )

    samples = np.ones(4096, dtype=np.float32)
    completed = play_audio_chunks(((samples, 24000),), lambda: cancelled, stream_holder, lock)

    assert completed is False
    assert stream_holder[0] is None
    assert [name for name, _ in events] == ["start", "write", "abort", "close"]
    assert events[-1] == ("close", True)


def test_play_audio_chunks_cancel_during_stop_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, object]] = []
    stream_holder: list[object] = [None]
    lock = threading.Lock()
    cancelled = False

    def _on_stop() -> None:
        nonlocal cancelled
        cancelled = True

    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        _make_fake_sounddevice(events, stream_holder, on_stop=_on_stop),
    )

    samples = np.full(256, 0.25, dtype=np.float32)
    completed = play_audio_chunks(((samples, 24000),), lambda: cancelled, stream_holder, lock)

    assert completed is False
    assert stream_holder[0] is None
    assert [name for name, _ in events] == ["start", "write", "write", "write", "stop", "close"]
    assert events[-2] == ("stop", True)
    assert events[-1] == ("close", True)


def test_windows_tts_mute_skips_audio_and_emits_muted_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[int, str]] = []
    ended: list[tuple[int, bool]] = []
    muted_events: list[tuple[int, str]] = []
    synth_calls: list[str] = []
    playing = threading.Event()
    end_ev = threading.Event()

    def _fake_play(samples, sample_rate, is_cancelled, stream_holder, lock) -> bool:
        del samples, sample_rate, stream_holder, lock
        playing.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if is_cancelled():
                return False
            time.sleep(0.01)
        return True

    monkeypatch.setattr(tts_mod, "play_audio", _fake_play)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    tts = WindowsTTS(
        config=cfg,
        on_speech_start=lambda rid, text: started.append((rid, text)),
        on_speech_end=lambda rid, cancelled: (ended.append((rid, cancelled)), end_ev.set()),
        on_speech_muted=lambda rid, text: muted_events.append((rid, text)),
    )
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)
    monkeypatch.setattr(tts._kokoro_zh, "is_available", lambda: False)

    def _fake_synth(text, **kw):
        del kw
        synth_calls.append(text)
        return np.zeros(240, dtype=np.float32), 24000

    monkeypatch.setattr(tts._kokoro, "synthesize", _fake_synth)
    try:
        assert tts.muted is False
        assert tts.status()["muted"] is False

        # Start speaking, then mute mid-speech -> stops audio, emits end(cancelled=False) so subtitle lingers.
        assert tts.speak("Now playing.") is True
        assert playing.wait(timeout=2.0)
        assert tts.set_muted(True) is True
        assert tts.muted is True
        assert tts.status()["muted"] is True
        assert end_ev.wait(timeout=1.0)
        assert ended == [(1, False)]

        # Speaking while muted skips synthesis/playback and fires on_speech_muted with normalized text.
        synth_calls.clear()
        assert tts.speak("我用鼠标点击了软件", lang="zh") is True
        assert tts.speak("Silent update.") is True
        assert muted_events == [(2, "我用滑鼠點選了軟體"), (3, "Silent update.")]
        assert synth_calls == []

        # Unmuting resumes synthesis/playback.
        end_ev.clear()
        assert tts.set_muted(False) is False
        assert tts.status()["muted"] is False
        assert tts.speak("Back online.") is True
        assert ("start", 4, "Back online.") in [("start", r, t) for r, t in started]
    finally:
        tts.close()


def test_tts_history_helpers_normalize_and_estimate_reading_delay() -> None:
    from win_computer_use_mcp.tts_history import (
        TtsHistoryEntry,
        estimate_muted_subtitle_sec,
        normalize_tts_history,
    )

    raw = [
        {"seq": 1, "text": "  First   line  ", "timestamp": "12:00:01", "created_at": "t1", "muted": False},
        {"seq": 2, "text": "   ", "timestamp": "12:00:02", "created_at": "t2", "muted": False},
        TtsHistoryEntry(seq=3, text="Second line", timestamp="12:00:03", created_at="t3", muted=True),
        {"seq": 4, "text": "Third line", "timestamp": "12:00:04", "created_at": "t4", "muted": False},
    ]
    norm = normalize_tts_history(raw, max_items=2)
    assert [e.seq for e in norm] == [3, 4]
    assert norm[0].muted is True
    assert norm[1].text == "Third line"
    assert norm[0].to_dict()["seq"] == 3

    # Short English text uses minimum reading delay + linger
    assert estimate_muted_subtitle_sec("Hi.", linger_sec=2.0) == pytest.approx(4.5)
    # Very long text caps reading delay at 12.0s + linger
    assert estimate_muted_subtitle_sec("x" * 500, linger_sec=1.5) == pytest.approx(13.5)
    # CJK characters are weighted heavier than ASCII
    cjk_dur = estimate_muted_subtitle_sec("我用滑鼠點選了軟體設定視窗。" * 3, linger_sec=0.0)
    ascii_dur = estimate_muted_subtitle_sec("a" * len("我用滑鼠點選了軟體設定視窗。" * 3), linger_sec=0.0)
    assert cjk_dur > ascii_dur
