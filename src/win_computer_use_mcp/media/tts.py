"""Offline Windows SAPI text-to-speech worker via persistent PowerShell process."""

from __future__ import annotations

from ..win32._ps_worker import PersistentPowerShellWorker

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
        self._worker = PersistentPowerShellWorker(_PS_TTS_LOOP, "Windows TTS", capture_stdout=False)

    def speak(self, text: str, rate: int = 1, interrupt: bool = True) -> bool:
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        return self._worker.send(
            {"text": cleaned, "rate": max(-10, min(10, int(rate))), "interrupt": bool(interrupt)}
        )

    def close(self) -> None:
        self._worker.close()
