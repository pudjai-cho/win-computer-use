"""Media capture, FFmpeg encoding, global hotkeys, audio cues, and offline TTS."""

from .beeps import play_beep
from .ffmpeg import (
    compute_even_dimensions,
    delete_recording_files,
    encode_wav_to_mp3,
    mux_video_and_audio,
    prune_recordings,
    sweep_recordings_dir,
)
from .hotkeys import HotkeyManager
from .recorder import (
    MediaRecorder,
    compute_audio_stats,
    get_default_input_device_info,
    rms_to_meter_level,
)
from .screenshot import (
    capture_screenshot,
    draw_coordinate_grid,
    draw_cursor_overlay,
    grab_thumbnail,
    resolve_capture_rect,
    thumbnail_diff,
)
from .tts import WindowsTTS
from .tts_kokoro import (
    KokoroSynthesizer,
    play_audio_chunks,
    rate_to_speed,
    resolve_kokoro_model_files,
    split_sentences,
)
from .tts_kokoro_zh import (
    KokoroV11ZhSynthesizer,
    resolve_kokoro_v11_dir,
)

__all__ = [
    "HotkeyManager",
    "KokoroSynthesizer",
    "KokoroV11ZhSynthesizer",
    "MediaRecorder",
    "WindowsTTS",
    "capture_screenshot",
    "compute_audio_stats",
    "compute_even_dimensions",
    "delete_recording_files",
    "draw_coordinate_grid",
    "draw_cursor_overlay",
    "encode_wav_to_mp3",
    "get_default_input_device_info",
    "grab_thumbnail",
    "mux_video_and_audio",
    "play_audio_chunks",
    "play_beep",
    "prune_recordings",
    "rate_to_speed",
    "resolve_capture_rect",
    "resolve_kokoro_model_files",
    "resolve_kokoro_v11_dir",
    "rms_to_meter_level",
    "split_sentences",
    "sweep_recordings_dir",
    "thumbnail_diff",
]
