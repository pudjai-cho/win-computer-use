"""Environment-driven configuration for win-computer-use."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

# Flip to True to re-enable the Ctrl+Shift+F9 screen-share overlay toggle
# hotkey and its status pill hint.
SHARE_HOTKEY_ENABLED_DEFAULT: bool = False


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return max(minimum, int(value.strip()))
    except ValueError:
        return default


def _parse_float(value: str | None, default: float, minimum: float = 0.0) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return max(minimum, float(value.strip()))
    except ValueError:
        return default


def _parse_signed_float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _default_recordings_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").exists():
        return (repo_root / "recordings").resolve()
    return (Path.cwd() / "recordings").resolve()


def _default_tts_model_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").exists():
        return (repo_root / "models" / "kokoro").resolve()
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return (base / "win-computer-use" / "models" / "kokoro").resolve()


def _default_tts_zh_model_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").exists():
        return (repo_root / "models" / "kokoro-int8-multi-lang-v1_1").resolve()
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return (base / "win-computer-use" / "models" / "kokoro-int8-multi-lang-v1_1").resolve()


@dataclass(frozen=True)
class ComputerUseConfig:
    recordings_dir: Path
    ffmpeg_path: str
    monitor_mode: str = "cursor"
    video_fps: int = 5
    video_max_width: int = 1280
    screenshot_max_width: int = 1280
    max_clips: int = 30
    min_hold_sec: float = 0.25
    max_audio_sec: float = 1800.0
    max_video_sec: float = 600.0
    swallow_hotkeys: bool = True
    disable_hotkeys: bool = False
    audio_device: str | int | None = None
    beeps_enabled: bool = True
    key_text: str = "f7"
    key_audio: str = "f8"
    key_video: str = "f9"
    key_pause: str = "f10"
    key_stop: str = "shift+f10"
    key_exit: str = "ctrl+shift+f10"
    key_mute: str = "shift+f8"
    key_history: str = "shift+f9"
    key_share: str = "ctrl+shift+f9"
    enable_share_hotkey: bool = SHARE_HOTKEY_ENABLED_DEFAULT
    recording_mode: str = "toggle"
    auto_delete_after_read: bool = True
    auto_delete_grace_sec: float = 10.0
    auto_delete_delivered_ttl_sec: float = 45.0
    border_enabled: bool = True
    border_exclude_capture: bool = False
    subtitles_enabled: bool = True
    subtitle_linger_sec: float = 2.0
    click_feedback: bool = True
    tts_backend: str = "auto"
    tts_voice: str = "am_santa"
    tts_zh_voice: str = "zf_072"
    tts_lang: str = "en-us"
    tts_model_dir: Path | None = None
    tts_zh_model_dir: Path | None = None
    silence_threshold_db: float = -50.0
    working_hold_sec: float = 1.5
    auto_start_on_boot: bool = False
    session_idle_timeout_sec: float = 90.0
    session_working_idle_timeout_sec: float = 1800.0
    # Defaults False on direct construction so tests don't spawn PowerShell workers;
    # `from_env()` enables it by default (`WIN_COMPUTER_USE_PREWARM_WORKERS=1`).
    prewarm_workers: bool = False

    @classmethod
    def from_env(cls) -> ComputerUseConfig:
        raw_dir = os.environ.get("WIN_COMPUTER_USE_RECORDINGS_DIR")
        recordings_dir = (
            Path(raw_dir).expanduser().resolve()
            if raw_dir
            else _default_recordings_dir()
        )
        ffmpeg_path = (
            os.environ.get("WIN_COMPUTER_USE_FFMPEG_PATH")
            or shutil.which("ffmpeg")
            or "ffmpeg"
        )
        raw_audio = os.environ.get("WIN_COMPUTER_USE_AUDIO_DEVICE")
        audio_device: str | int | None = None
        if raw_audio is not None and raw_audio.strip() != "":
            stripped = raw_audio.strip()
            audio_device = int(stripped) if stripped.isdigit() else stripped

        raw_rec_mode = (os.environ.get("WIN_COMPUTER_USE_RECORDING_MODE") or "toggle").strip().lower()
        recording_mode = raw_rec_mode if raw_rec_mode in {"toggle", "hold"} else "toggle"

        raw_tts_backend = (os.environ.get("WIN_COMPUTER_USE_TTS_BACKEND") or "auto").strip().lower()
        tts_backend = raw_tts_backend if raw_tts_backend in {"auto", "kokoro", "sapi"} else "auto"

        raw_tts_model_dir = os.environ.get("WIN_COMPUTER_USE_TTS_MODEL_DIR")
        tts_model_dir = (
            Path(raw_tts_model_dir).expanduser().resolve()
            if raw_tts_model_dir and raw_tts_model_dir.strip()
            else _default_tts_model_dir()
        )

        raw_tts_zh_model_dir = os.environ.get("WIN_COMPUTER_USE_TTS_ZH_MODEL_DIR")
        tts_zh_model_dir = (
            Path(raw_tts_zh_model_dir).expanduser().resolve()
            if raw_tts_zh_model_dir and raw_tts_zh_model_dir.strip()
            else _default_tts_zh_model_dir()
        )

        return cls(
            recordings_dir=recordings_dir,
            ffmpeg_path=ffmpeg_path,
            monitor_mode=(os.environ.get("WIN_COMPUTER_USE_MONITOR") or "cursor").strip().lower(),
            video_fps=_parse_int(os.environ.get("WIN_COMPUTER_USE_VIDEO_FPS"), 5, minimum=1),
            video_max_width=_parse_int(os.environ.get("WIN_COMPUTER_USE_VIDEO_MAX_WIDTH"), 1280, minimum=320),
            screenshot_max_width=_parse_int(os.environ.get("WIN_COMPUTER_USE_SCREENSHOT_MAX_WIDTH"), 1280, minimum=320),
            max_clips=_parse_int(os.environ.get("WIN_COMPUTER_USE_MAX_CLIPS"), 30, minimum=1),
            min_hold_sec=_parse_float(os.environ.get("WIN_COMPUTER_USE_MIN_HOLD_SEC"), 0.25, minimum=0.0),
            max_audio_sec=_parse_float(os.environ.get("WIN_COMPUTER_USE_MAX_AUDIO_SEC"), 1800.0, minimum=0.0),
            max_video_sec=_parse_float(os.environ.get("WIN_COMPUTER_USE_MAX_VIDEO_SEC"), 600.0, minimum=0.0),
            swallow_hotkeys=_parse_bool(os.environ.get("WIN_COMPUTER_USE_SWALLOW_HOTKEYS"), True),
            disable_hotkeys=_parse_bool(os.environ.get("WIN_COMPUTER_USE_DISABLE_HOTKEYS"), False),
            audio_device=audio_device,
            beeps_enabled=_parse_bool(os.environ.get("WIN_COMPUTER_USE_BEEPS"), True),
            key_text=(os.environ.get("WIN_COMPUTER_USE_KEY_TEXT") or "f7").strip().lower(),
            key_audio=(os.environ.get("WIN_COMPUTER_USE_KEY_AUDIO") or "f8").strip().lower(),
            key_video=(os.environ.get("WIN_COMPUTER_USE_KEY_VIDEO") or "f9").strip().lower(),
            key_pause=(os.environ.get("WIN_COMPUTER_USE_KEY_PAUSE") or "f10").strip().lower(),
            key_stop=(os.environ.get("WIN_COMPUTER_USE_KEY_STOP") or "shift+f10").strip().lower(),
            key_exit=(os.environ.get("WIN_COMPUTER_USE_KEY_EXIT") or "ctrl+shift+f10").strip().lower(),
            key_mute=(os.environ.get("WIN_COMPUTER_USE_KEY_MUTE") or "shift+f8").strip().lower(),
            key_history=(os.environ.get("WIN_COMPUTER_USE_KEY_HISTORY") or "shift+f9").strip().lower(),
            key_share=(os.environ.get("WIN_COMPUTER_USE_KEY_SHARE") or "ctrl+shift+f9").strip().lower(),
            enable_share_hotkey=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_ENABLE_SHARE_HOTKEY"),
                SHARE_HOTKEY_ENABLED_DEFAULT,
            ),
            recording_mode=recording_mode,
            auto_delete_after_read=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_AUTO_DELETE_AFTER_READ"), True
            ),
            auto_delete_grace_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_AUTO_DELETE_GRACE_SEC"), 10.0, minimum=0.0
            ),
            auto_delete_delivered_ttl_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_AUTO_DELETE_DELIVERED_TTL_SEC"), 45.0, minimum=0.0
            ),
            border_enabled=_parse_bool(os.environ.get("WIN_COMPUTER_USE_BORDER_OVERLAY"), True),
            border_exclude_capture=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_BORDER_EXCLUDE_CAPTURE"), False
            ),
            subtitles_enabled=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_SUBTITLES"), True
            ),
            subtitle_linger_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_SUBTITLE_LINGER_SEC"), 2.0, minimum=0.0
            ),
            click_feedback=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_CLICK_FEEDBACK"), True
            ),
            tts_backend=tts_backend,
            tts_voice=(os.environ.get("WIN_COMPUTER_USE_TTS_VOICE") or "am_santa").strip() or "am_santa",
            tts_zh_voice=(os.environ.get("WIN_COMPUTER_USE_TTS_ZH_VOICE") or "zf_072").strip() or "zf_072",
            tts_lang=(os.environ.get("WIN_COMPUTER_USE_TTS_LANG") or "en-us").strip().lower() or "en-us",
            tts_model_dir=tts_model_dir,
            tts_zh_model_dir=tts_zh_model_dir,
            silence_threshold_db=_parse_signed_float(
                os.environ.get("WIN_COMPUTER_USE_SILENCE_THRESHOLD_DB"), -50.0
            ),
            working_hold_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_WORKING_HOLD_SEC"), 1.5, minimum=0.0
            ),
            auto_start_on_boot=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_AUTO_START_ON_BOOT"), False
            ),
            session_idle_timeout_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_SESSION_IDLE_TIMEOUT_SEC"), 90.0, minimum=0.0
            ),
            session_working_idle_timeout_sec=_parse_float(
                os.environ.get("WIN_COMPUTER_USE_SESSION_WORKING_IDLE_TIMEOUT_SEC"),
                1800.0,
                minimum=0.0,
            ),
            prewarm_workers=_parse_bool(
                os.environ.get("WIN_COMPUTER_USE_PREWARM_WORKERS"), True
            ),
        )
