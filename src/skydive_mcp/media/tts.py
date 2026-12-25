"""Offline Windows SAPI text-to-speech worker via persistent PowerShell process."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_PS_TTS_LOOP = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $msg = $line | ConvertFrom-Json
        if ($msg.cmd -eq "quit") { break }
        if ($msg.interrupt) { $synth.SpeakAsyncCancelAll() }
        if ($null -ne $msg.rate) {
            $r = [Math]::Max(-10, [Math]::Min(10, [int]$msg.rate))
            $synth.Rate = $r
        }
        if (-not [string]::IsNullOrEmpty($msg.text)) {
            [void]$synth.SpeakAsync([string]$msg.text)
        }
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
    }
}
$synth.SpeakAsyncCancelAll()
$synth.Dispose()
"""


class WindowsTTS:
    """Thread-safe, non-blocking offline Windows SAPI speech synthesizer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _ensure_started(self) -> subprocess.Popen[bytes] | None:
        if sys.platform != "win32":
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        try:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_TTS_LOOP],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            return self._proc
        except Exception as exc:
            logger.warning("Failed to start Windows TTS worker: %s", exc)
            return None

    def speak(self, text: str, rate: int = 1, interrupt: bool = True) -> bool:
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        payload = json.dumps(
            {"text": cleaned, "rate": max(-10, min(10, int(rate))), "interrupt": bool(interrupt)},
            ensure_ascii=False,
        )
        with self._lock:
            proc = self._ensure_started()
            if proc is None or proc.stdin is None:
                return False
            try:
                proc.stdin.write((payload + "\n").encode("utf-8"))
                proc.stdin.flush()
                return True
            except Exception as exc:
                logger.warning("TTS write failed: %s", exc)
                self._close_locked()
                return False

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.write(b'{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()
