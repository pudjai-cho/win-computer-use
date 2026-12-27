"""Tests for Kokoro ONNX helpers, WindowsTTS subtitle callbacks, cancellation, and fallback."""

from __future__ import annotations

from pathlib import Path
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media import tts as tts_mod
from win_computer_use_mcp.media.tts import WindowsTTS
from win_computer_use_mcp.media.tts_kokoro import (
    rate_to_speed,
    resolve_kokoro_model_files,
    split_sentences,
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


def test_windows_tts_synthesizes_full_utterance_and_defaults_to_am_michael(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth_calls: list[str] = []
    play_calls: list[int] = []
    done = threading.Event()

    def _fake_play(samples, sample_rate, is_cancelled, stream_holder, lock) -> bool:
        del sample_rate, is_cancelled, stream_holder, lock
        play_calls.append(len(samples))
        return True

    monkeypatch.setattr(tts_mod, "play_audio", _fake_play)

    cfg = _make_cfg(tmp_path, tts_backend="kokoro")
    assert cfg.tts_voice == "am_michael"
    tts = WindowsTTS(config=cfg, on_speech_end=lambda _rid, _c: done.set())
    assert tts.status()["voice"] == "am_michael"
    monkeypatch.setattr(tts._kokoro, "is_available", lambda: True)

    def _fake_synth(text, **kw):
        synth_calls.append(text)
        return np.zeros(480, dtype=np.float32), 24000

    monkeypatch.setattr(tts._kokoro, "synthesize", _fake_synth)
    try:
        full_text = "First sentence. Second sentence. Third sentence."
        assert tts.speak(full_text) is True
        assert done.wait(timeout=2.0)
        assert synth_calls == [full_text]
        assert play_calls == [480]
    finally:
        tts.close()


def test_real_kokoro_synthesis_if_model_installed() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    model_dir = repo_root / "models" / "kokoro"
    if resolve_kokoro_model_files(model_dir) is None:
        pytest.skip("Kokoro model files not installed locally")

    from win_computer_use_mcp.media.tts_kokoro import KokoroSynthesizer

    synth = KokoroSynthesizer(model_dir=model_dir, default_voice="am_michael", default_lang="en-us")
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
