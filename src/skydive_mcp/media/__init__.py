"""Media capture, FFmpeg encoding, push-to-talk hotkeys, beeps, and offline TTS."""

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
from .recorder import MediaRecorder, get_default_input_device_info
from .screenshot import capture_screenshot, draw_cursor_overlay
from .tts import WindowsTTS

__all__ = [
    "HotkeyManager",
    "MediaRecorder",
    "WindowsTTS",
    "capture_screenshot",
    "compute_even_dimensions",
    "delete_recording_files",
    "draw_cursor_overlay",
    "encode_wav_to_mp3",
    "get_default_input_device_info",
    "mux_video_and_audio",
    "play_beep",
    "prune_recordings",
    "sweep_recordings_dir",
]
