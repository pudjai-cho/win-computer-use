"""CLI self-test (`win-computer-use-test`) verifying capture, clipboard, UIA, OCR, audio, FFmpeg, and overlay."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .config import ComputerUseConfig
from .media import (
    WindowsTTS,
    capture_screenshot,
    compute_even_dimensions,
    encode_wav_to_mp3,
    get_default_input_device_info,
    mux_video_and_audio,
)
from .win32 import (
    HighlightManager,
    WindowsOCR,
    WindowsUIA,
    get_clipboard_text,
    get_dpi_awareness_mode,
    list_monitors,
    resolve_monitor,
)


def _write_test_wav(path: Path, samplerate: int = 16000, duration_sec: float = 0.5) -> None:
    t = np.linspace(0, duration_sec, int(samplerate * duration_sec), endpoint=False)
    samples = (np.sin(2 * np.pi * 440.0 * t) * 8000).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(samplerate)
        wf.writeframes(samples.tobytes())


def _write_test_raw_video(ffmpeg_path: str, out_mp4: Path, width: int = 320, height: int = 180) -> None:
    cmd = [
        ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", "5", "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an",
        str(out_mp4),
    ]
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[:, :, 1] = 160
    res = subprocess.run(cmd, input=frame.tobytes() * 5, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", errors="replace").strip())


def _write_test_ocr_png(path: Path) -> None:
    img = Image.new("RGB", (480, 120), "white")
    draw = ImageDraw.Draw(img)
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    try:
        font = ImageFont.truetype("segoeui.ttf", 32)
    except Exception:
        font = ImageFont.load_default()
    draw.text((20, 35), "Win Computer Use OK", fill="black", font=font)
    img.save(path, format="PNG")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify win-computer-use environment.")
    parser.add_argument("--no-overlay", action="store_true", help="Skip 1s visual highlight box.")
    args = parser.parse_args(argv)

    cfg = ComputerUseConfig.from_env()
    print(f"[OK] DPI awareness: {get_dpi_awareness_mode()}")

    monitors = list_monitors()
    print(f"[OK] Monitors detected: {len(monitors) - 1} physical (+ virtual desktop)")
    for m in monitors:
        print(f"     - #{m['index']} ({m['kind']}): {m['width']}x{m['height']} @ ({m['left']},{m['top']})")

    jpeg_bytes, meta = capture_screenshot(monitor=cfg.monitor_mode, max_width=cfg.screenshot_max_width)
    print(f"[OK] Screenshot captured: {len(jpeg_bytes)} bytes, size={meta['image_size']}")

    clip = get_clipboard_text(max_chars=120)
    print(f"[OK] Clipboard read: ok={clip.get('ok')} has_text={clip.get('has_text')}")

    uia = WindowsUIA()
    try:
        uia_res = uia.inspect(monitor=cfg.monitor_mode, max_depth=4, max_elements=15)
        if uia_res.get("ok"):
            print(f"[OK] UI Automation: {uia_res['count']} elements in {uia_res['elapsed_ms']}ms")
        else:
            print(f"[WARN] UI Automation: {uia_res.get('error')}")
    finally:
        uia.close()

    with tempfile.TemporaryDirectory(prefix="wcu_test_") as td:
        tmp = Path(td)
        ocr_png = tmp / "ocr.png"
        _write_test_ocr_png(ocr_png)
        ocr = WindowsOCR()
        try:
            ocr_res = ocr.ocr_image_file(ocr_png)
            if ocr_res.get("ok"):
                text = " ".join(ln.get("text", "") for ln in ocr_res.get("lines") or [])
                print(f"[OK] WinRT OCR ({ocr_res.get('language')}): {text!r} in {ocr_res.get('elapsed_ms')}ms")
            else:
                print(f"[WARN] WinRT OCR: {ocr_res.get('error')}")
        finally:
            ocr.close()

        mic = get_default_input_device_info(cfg.audio_device)
        if mic.get("ok"):
            print(f"[OK] Audio input: {mic['name']} ({mic['default_samplerate']} Hz)")
        else:
            print(f"[WARN] Audio input unavailable: {mic.get('error')}")

        tts = WindowsTTS(config=cfg)
        try:
            tts_info = tts.status()
            print(
                f"[OK] TTS backend: {tts_info['active_backend']} "
                f"(configured={tts_info['configured_backend']}, "
                f"en={tts_info['en_backend']}:{tts_info['voice']} ready={tts_info['model_ready']}, "
                f"zh={tts_info['zh_backend']}:{tts_info['zh_voice']} ready={tts_info['zh_model_ready']}, "
                f"subtitles={cfg.subtitles_enabled})"
            )
        finally:
            tts.close()

        ver = subprocess.run([cfg.ffmpeg_path, "-version"], capture_output=True, text=True, check=False)
        if ver.returncode != 0:
            print(f"[FAIL] FFmpeg not usable at {cfg.ffmpeg_path}")
            return 1
        print(f"[OK] FFmpeg: {(ver.stdout or '').splitlines()[0] if ver.stdout else 'unknown'}")
        share_part = f"share={cfg.key_share.upper()}, " if cfg.enable_share_hotkey else ""
        print(
            f"[OK] Hotkeys ({cfg.recording_mode}): text={cfg.key_text.upper()}, "
            f"audio={cfg.key_audio.upper()}, "
            f"video={cfg.key_video.upper()}, pause={cfg.key_pause.upper()}, "
            f"mute={cfg.key_mute.upper()}, history={cfg.key_history.upper()}, "
            f"{share_part}"
            f"stop={cfg.key_stop.upper()}, exit={cfg.key_exit.upper()}"
        )

        wav, mp3, raw_mp4, final_mp4 = tmp / "t.wav", tmp / "t.mp3", tmp / "r.mp4", tmp / "f.mp4"
        _write_test_wav(wav)
        encode_wav_to_mp3(cfg.ffmpeg_path, wav, mp3)
        print(f"[OK] Synthetic MP3 encoded: {mp3.stat().st_size} bytes")

        mon = resolve_monitor(cfg.monitor_mode)
        ev_w, ev_h = compute_even_dimensions(mon["width"], mon["height"], cfg.video_max_width)
        print(f"[OK] Target video dims: {ev_w}x{ev_h} @ {cfg.video_fps} FPS")
        _write_test_raw_video(cfg.ffmpeg_path, raw_mp4)
        mux_video_and_audio(cfg.ffmpeg_path, raw_mp4, wav, final_mp4)
        print(f"[OK] Synthetic MP4 muxed: {final_mp4.stat().st_size} bytes")

    if not args.no_overlay and sys.platform == "win32":
        mon = resolve_monitor("primary")
        mgr = HighlightManager()
        mgr.show(
            mon["left"] + 120, mon["top"] + 120, 240, 90,
            label="Win Computer Use OK", duration_ms=1000, wait=True,
        )
        print("[OK] Highlight overlay displayed and auto-dismissed")

    print("\nAll win-computer-use self-tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
