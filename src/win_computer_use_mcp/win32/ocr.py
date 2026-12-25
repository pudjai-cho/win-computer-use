"""Offline Windows 11 WinRT OCR worker (`Windows.Media.Ocr`) returning normalized 0..1000 boxes."""

from __future__ import annotations

from collections.abc import Sequence
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Any

import mss
from PIL import Image

from .dpi import region_normalized_to_screen, resolve_monitor
from .windows import get_foreground_window_info, get_window_rect

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_PS_OCR_LOOP = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$lang = if ($null -ne $engine) { [string]$engine.RecognizerLanguage.LanguageTag } else { '' }

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $stream = $null
    $bmp = $null
    try {
        $req = $line | ConvertFrom-Json
        if ($req.cmd -eq 'quit') { break }
        if ($null -eq $engine) {
            [Console]::Out.WriteLine('{"ok":false,"error":"Windows OCR engine unavailable"}')
            [Console]::Out.Flush()
            continue
        }
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync([string]$req.path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $lines = New-Object 'System.Collections.Generic.List[object]'
        foreach ($ocrLine in $res.Lines) {
            $words = New-Object 'System.Collections.Generic.List[object]'
            foreach ($w in $ocrLine.Words) {
                $r = $w.BoundingRect
                $words.Add([ordered]@{
                    text = [string]$w.Text
                    x = [Math]::Round([double]$r.X, 1)
                    y = [Math]::Round([double]$r.Y, 1)
                    width = [Math]::Round([double]$r.Width, 1)
                    height = [Math]::Round([double]$r.Height, 1)
                })
            }
            $lines.Add([ordered]@{
                text = [string]$ocrLine.Text
                words = $words
            })
        }
        $out = [ordered]@{
            ok = $true
            language = $lang
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            lines = $lines
        } | ConvertTo-Json -Depth 6 -Compress
        [Console]::Out.WriteLine($out)
        [Console]::Out.Flush()
    } catch {
        $err = [ordered]@{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
        [Console]::Out.Flush()
    } finally {
        if ($null -ne $bmp) { try { $bmp.Dispose() } catch {} }
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
    }
}
"""


def _union_rect(words: Sequence[dict[str, Any]]) -> tuple[float, float, float, float]:
    x1 = min(float(w["x"]) for w in words)
    y1 = min(float(w["y"]) for w in words)
    x2 = max(float(w["x"]) + float(w["width"]) for w in words)
    y2 = max(float(w["y"]) + float(w["height"]) for w in words)
    return x1, y1, max(1.0, x2 - x1), max(1.0, y2 - y1)


def _to_normalized_box(
    x: float,
    y: float,
    w: float,
    h: float,
    origin_x: float,
    origin_y: float,
    mon: dict[str, int],
) -> dict[str, Any]:
    mw = max(1.0, float(mon["width"]))
    mh = max(1.0, float(mon["height"]))
    ml = float(mon["left"])
    mt = float(mon["top"])
    nx = round(((origin_x + x - ml) / mw) * 1000.0, 1)
    ny = round(((origin_y + y - mt) / mh) * 1000.0, 1)
    nw = round((w / mw) * 1000.0, 1)
    nh = round((h / mh) * 1000.0, 1)
    return {
        "rect_normalized": {"x": nx, "y": ny, "width": nw, "height": nh},
        "center": [round(nx + nw / 2.0, 1), round(ny + nh / 2.0, 1)],
    }


def _find_matching_spans(line: dict[str, Any], needle: str) -> list[dict[str, Any]]:
    """Return tight word-span matches inside an OCR line for a case-insensitive query."""
    words = line.get("words") or []
    text = str(line.get("text") or "")
    if not words:
        return []
    tokens = [t for t in needle.split() if t]
    if not tokens:
        return []
    lower_words = [str(w.get("text") or "").lower() for w in words]
    matches: list[dict[str, Any]] = []

    if len(tokens) == 1:
        tok = tokens[0]
        for idx, lw in enumerate(lower_words):
            if tok in lw:
                rx, ry, rw, rh = _union_rect([words[idx]])
                matches.append({"text": str(words[idx]["text"]), "rect": (rx, ry, rw, rh)})
    else:
        span_len = len(tokens)
        for start in range(0, len(lower_words) - span_len + 1):
            window = lower_words[start : start + span_len]
            if all(tok in word for tok, word in zip(tokens, window)):
                slice_words = words[start : start + span_len]
                rx, ry, rw, rh = _union_rect(slice_words)
                matches.append(
                    {"text": " ".join(str(w["text"]) for w in slice_words), "rect": (rx, ry, rw, rh)}
                )

    if not matches and needle in text.lower():
        rx, ry, rw, rh = _union_rect(words)
        matches.append({"text": text, "rect": (rx, ry, rw, rh)})
    return matches


def _resolve_ocr_rect(
    monitor: str = "active",
    hwnd: int | None = None,
    window_only: bool = False,
    region: Sequence[float] | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    mon = resolve_monitor(monitor)
    if region is not None:
        return mon, region_normalized_to_screen(region, mon)
    if hwnd or window_only:
        fg = get_foreground_window_info()
        target_hwnd = int(hwnd) if hwnd else (int(fg["hwnd"]) if fg else 0)
        if target_hwnd:
            wrect = get_window_rect(target_hwnd)
            if wrect is not None:
                ml, mt = int(mon["left"]), int(mon["top"])
                mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
                left = max(ml, wrect["left"])
                top = max(mt, wrect["top"])
                right = min(mr, wrect["left"] + wrect["width"])
                bottom = min(mb, wrect["top"] + wrect["height"])
                if right > left and bottom > top:
                    return mon, {"left": left, "top": top, "width": right - left, "height": bottom - top}
    return mon, {
        "left": int(mon["left"]),
        "top": int(mon["top"]),
        "width": int(mon["width"]),
        "height": int(mon["height"]),
    }


class WindowsOCR:
    """Thread-safe offline WinRT OCR worker (`Windows.Media.Ocr`)."""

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
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_OCR_LOOP],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            return self._proc
        except Exception as exc:
            logger.warning("Failed to start WinRT OCR worker: %s", exc)
            return None

    def ocr_image_file(self, image_path: Path) -> dict[str, Any]:
        """Run OCR directly on a local PNG/image file and return raw line/word geometry."""
        resolved = str(Path(image_path).resolve())
        with self._lock:
            proc = self._ensure_started()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return {"ok": False, "error": "Windows OCR worker unavailable"}
            try:
                proc.stdin.write((json.dumps({"path": resolved}) + "\n").encode("utf-8"))
                proc.stdin.flush()
                line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
                if not line:
                    self._close_locked()
                    return {"ok": False, "error": "OCR worker exited unexpectedly"}
                return json.loads(line)
            except Exception as exc:
                self._close_locked()
                return {"ok": False, "error": f"OCR query failed: {exc}"}

    def ocr_capture(
        self,
        monitor: str = "active",
        hwnd: int | None = None,
        window_only: bool = False,
        region: Sequence[float] | None = None,
        query: str = "",
        max_results: int = 100,
    ) -> dict[str, Any]:
        """Capture screen/window/region and return OCR lines (and exact query matches) in 0..1000 coords."""
        mon, capture_rect = _resolve_ocr_rect(
            monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
        )
        with tempfile.TemporaryDirectory(prefix="wcu_ocr_") as td:
            img_path = Path(td) / "capture.png"
            mss_cls = getattr(mss, "MSS", mss.mss)
            with mss_cls() as sct:
                shot = sct.grab(capture_rect)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            img.save(img_path, format="PNG")
            raw = self.ocr_image_file(img_path)

        if not raw.get("ok"):
            return raw

        origin_x = float(capture_rect["left"])
        origin_y = float(capture_rect["top"])
        cap_limit = max(1, min(300, int(max_results)))
        clean_query = (query or "").strip()
        needle = clean_query.lower()

        lines_out: list[dict[str, Any]] = []
        matches_out: list[dict[str, Any]] = []
        for line in raw.get("lines") or []:
            words = line.get("words") or []
            if not words:
                continue
            lx, ly, lw, lh = _union_rect(words)
            norm_box = _to_normalized_box(lx, ly, lw, lh, origin_x, origin_y, mon)
            lines_out.append({"text": str(line.get("text") or ""), **norm_box})
            if needle:
                for span in _find_matching_spans(line, needle):
                    sx, sy, sw, sh = span["rect"]
                    sbox = _to_normalized_box(sx, sy, sw, sh, origin_x, origin_y, mon)
                    matches_out.append(
                        {
                            "text": span["text"],
                            "line": str(line.get("text") or ""),
                            **sbox,
                        }
                    )

        lines_out.sort(key=lambda it: (it["rect_normalized"]["y"], it["rect_normalized"]["x"]))
        matches_out.sort(key=lambda it: (it["rect_normalized"]["y"], it["rect_normalized"]["x"]))

        result: dict[str, Any] = {
            "ok": True,
            "language": raw.get("language", ""),
            "elapsed_ms": raw.get("elapsed_ms", 0),
            "monitor_index": mon["index"],
            "capture_rect": capture_rect,
        }
        if needle:
            result["query"] = clean_query
            result["count"] = min(len(matches_out), cap_limit)
            result["truncated"] = len(matches_out) > cap_limit
            result["matches"] = matches_out[:cap_limit]
        else:
            result["count"] = min(len(lines_out), cap_limit)
            result["truncated"] = len(lines_out) > cap_limit
            result["lines"] = lines_out[:cap_limit]
        return result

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
