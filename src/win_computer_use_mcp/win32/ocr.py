"""Offline Windows 11 WinRT OCR worker (`Windows.Media.Ocr`) returning normalized 0..1000 boxes."""

from __future__ import annotations

import contextlib
import re
import string
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import mss
from PIL import Image

from ._ps_worker import PersistentPowerShellWorker
from .dpi import get_display_topology_key
from .geometry import rect_to_normalized_box, resolve_capture_rect
from .overlay_capture import capture_shield

_EDGE_PUNCT = string.punctuation
_QUOTE_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201f": '"',
        "\u2033": '"',
        "\u00a0": " ",
    }
)
_SEP_SPLIT_RE = re.compile(r"[_\-/]+")
_MSS_LOCAL = threading.local()


def _normalize_text(text: str) -> str:
    return text.translate(_QUOTE_TRANS).lower()


def _grab_rgb(capture_rect: dict[str, int]) -> Image.Image:
    """Capture `capture_rect` using a thread-local mss instance, resetting on hot-plug or error."""
    topo = get_display_topology_key()
    sct = getattr(_MSS_LOCAL, "sct", None)
    if sct is not None and getattr(_MSS_LOCAL, "topo", None) != topo:
        with contextlib.suppress(Exception):
            sct.close()
        sct = None
        _MSS_LOCAL.sct = None
    if sct is None:
        mss_cls = getattr(mss, "MSS", mss.mss)
        sct = mss_cls()
        _MSS_LOCAL.sct = sct
        _MSS_LOCAL.topo = topo
    with capture_shield():
        try:
            shot = sct.grab(capture_rect)
        except Exception:
            with contextlib.suppress(Exception):
                sct.close()
            _MSS_LOCAL.sct = None
            mss_cls = getattr(mss, "MSS", mss.mss)
            sct = mss_cls()
            _MSS_LOCAL.sct = sct
            _MSS_LOCAL.topo = topo
            shot = sct.grab(capture_rect)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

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


def _token_matches(query_tok: str, word: str, *, exact: bool) -> bool:
    if not exact:
        return query_tok in word
    if word == query_tok:
        return True
    stripped = word.strip(_EDGE_PUNCT)
    return bool(stripped) and stripped == query_tok


def _find_matching_spans(
    line: dict[str, Any],
    needle: str,
    *,
    exact: bool = False,
) -> list[dict[str, Any]]:
    """Return tight word-span matches inside an OCR line for a case-insensitive query."""
    words = line.get("words") or []
    text = str(line.get("text") or "")
    if not words:
        return []
    norm_needle = _normalize_text(needle).strip()
    tokens = [t for t in norm_needle.split() if t]
    if not tokens:
        return []
    lower_words = [_normalize_text(str(w.get("text") or "")) for w in words]
    matches: list[dict[str, Any]] = []

    if len(tokens) == 1:
        tok = tokens[0]
        for idx, lw in enumerate(lower_words):
            if _token_matches(tok, lw, exact=exact):
                rx, ry, rw, rh = _union_rect([words[idx]])
                matches.append({"text": str(words[idx]["text"]), "rect": (rx, ry, rw, rh)})
    else:
        span_len = len(tokens)
        for start in range(0, len(lower_words) - span_len + 1):
            window = lower_words[start : start + span_len]
            if all(
                _token_matches(tok, word, exact=exact)
                for tok, word in zip(tokens, window, strict=True)
            ):
                slice_words = words[start : start + span_len]
                rx, ry, rw, rh = _union_rect(slice_words)
                matches.append(
                    {"text": " ".join(str(w["text"]) for w in slice_words), "rect": (rx, ry, rw, rh)}
                )

    if not matches:
        line_lower = _normalize_text(text).strip()
        if (line_lower == norm_needle) if exact else (norm_needle in line_lower):
            rx, ry, rw, rh = _union_rect(words)
            matches.append({"text": text, "rect": (rx, ry, rw, rh)})

    if not matches and not exact:
        sep_tokens = [part for tok in tokens for part in _SEP_SPLIT_RE.split(tok) if part]
        if sep_tokens:
            expanded: list[tuple[str, int]] = []
            for w_idx, lw in enumerate(lower_words):
                for part in _SEP_SPLIT_RE.split(lw):
                    if part:
                        expanded.append((part, w_idx))
            span_len = len(sep_tokens)
            seen_spans: set[tuple[int, int]] = set()
            for start in range(0, len(expanded) - span_len + 1):
                if all(
                    sep_tok in expanded[start + offset][0]
                    for offset, sep_tok in enumerate(sep_tokens)
                ):
                    word_indices = [expanded[start + offset][1] for offset in range(span_len)]
                    w_start, w_end = min(word_indices), max(word_indices)
                    if (w_start, w_end) in seen_spans:
                        continue
                    seen_spans.add((w_start, w_end))
                    slice_words = words[w_start : w_end + 1]
                    rx, ry, rw, rh = _union_rect(slice_words)
                    matches.append(
                        {
                            "text": " ".join(str(w["text"]) for w in slice_words),
                            "rect": (rx, ry, rw, rh),
                        }
                    )
    return matches


def _stitch_adjacent_lines(raw_lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge tightly gap-bounded same-row OCR lines (only returns merged chains of 2+ lines)."""
    entries: list[tuple[float, float, float, float, dict[str, Any]]] = []
    for line in raw_lines:
        words = line.get("words") or []
        if not words:
            continue
        lx, ly, lw, lh = _union_rect(words)
        entries.append((lx, ly, lw, lh, line))

    entries.sort(key=lambda item: (item[1] + item[3] / 2.0, item[0]))
    rows: list[list[tuple[float, float, float, float, dict[str, Any]]]] = []
    for entry in entries:
        _x, y, _w, h, _line = entry
        placed = False
        for row in rows:
            _rx, ry, _rw, rh, _rline = row[-1]
            overlap = min(y + h, ry + rh) - max(y, ry)
            if overlap >= 0.5 * min(h, rh):
                row.append(entry)
                placed = True
                break
        if not placed:
            rows.append([entry])

    stitched: list[dict[str, Any]] = []
    for row in rows:
        if len(row) < 2:
            continue
        row.sort(key=lambda item: item[0])
        chains: list[list[tuple[float, float, float, float, dict[str, Any]]]] = [[row[0]]]
        for entry in row[1:]:
            prev = chains[-1][-1]
            px, py, pw, ph, _pline = prev
            ex, ey, _ew, eh, _eline = entry
            overlap = min(py + ph, ey + eh) - max(py, ey)
            gap = ex - (px + pw)
            if overlap >= 0.5 * min(ph, eh) and (-0.5 * min(ph, eh) <= gap <= 1.5 * max(ph, eh)):
                chains[-1].append(entry)
            else:
                chains.append([entry])
        for chain in chains:
            if len(chain) < 2:
                continue
            merged_words = sorted(
                (w for item in chain for w in (item[4].get("words") or [])),
                key=lambda w: (float(w["x"]), float(w["y"])),
            )
            merged_text = " ".join(
                str(item[4].get("text") or "").strip()
                for item in chain
                if str(item[4].get("text") or "").strip()
            )
            stitched.append({"text": merged_text, "words": merged_words})
    return stitched


class WindowsOCR:
    """Thread-safe offline WinRT OCR worker (`Windows.Media.Ocr`)."""

    def __init__(self) -> None:
        self._worker = PersistentPowerShellWorker(_PS_OCR_LOOP, "Windows OCR", capture_stdout=True)

    def warm(self) -> bool:
        return self._worker.warm()

    def ocr_image_file(self, image_path: Path) -> dict[str, Any]:
        """Run OCR directly on a local PNG/BMP/image file and return raw line/word geometry."""
        resolved = str(Path(image_path).resolve())
        return self._worker.request({"path": resolved})

    def ocr_capture(
        self,
        monitor: str = "active",
        hwnd: int | None = None,
        window_only: bool = False,
        region: Sequence[float] | None = None,
        query: str = "",
        exact: bool = False,
        max_results: int = 100,
        include_screen_center: bool = False,
    ) -> dict[str, Any]:
        """Capture screen/window/region and return OCR lines (and exact query matches) in 0..1000 coords."""
        mon, capture_rect, win_info = resolve_capture_rect(
            monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
        )
        with tempfile.TemporaryDirectory(prefix="wcu_ocr_") as td:
            img_path = Path(td) / "capture.bmp"
            img = _grab_rgb(capture_rect)
            img.save(img_path, format="BMP")
            raw = self.ocr_image_file(img_path)

        if not raw.get("ok"):
            return raw

        origin_x = float(capture_rect["left"])
        origin_y = float(capture_rect["top"])
        cap_limit = max(1, min(300, int(max_results)))
        clean_query = (query or "").strip()
        needle = clean_query.lower()

        raw_lines = raw.get("lines") or []
        lines_out: list[dict[str, Any]] = []
        matches_out: list[dict[str, Any]] = []
        for line in raw_lines:
            words = line.get("words") or []
            if not words:
                continue
            lx, ly, lw, lh = _union_rect(words)
            norm_box = rect_to_normalized_box(lx, ly, lw, lh, mon, origin_x=origin_x, origin_y=origin_y)
            line_item: dict[str, Any] = {"text": str(line.get("text") or ""), **norm_box}
            if include_screen_center:
                line_item["screen_center"] = [
                    int(round(origin_x + lx + lw / 2.0)),
                    int(round(origin_y + ly + lh / 2.0)),
                ]
            lines_out.append(line_item)
            if needle:
                for span in _find_matching_spans(line, needle, exact=exact):
                    sx, sy, sw, sh = span["rect"]
                    sbox = rect_to_normalized_box(sx, sy, sw, sh, mon, origin_x=origin_x, origin_y=origin_y)
                    match_item: dict[str, Any] = {
                        "text": span["text"],
                        "line": str(line.get("text") or ""),
                        **sbox,
                    }
                    if include_screen_center:
                        match_item["screen_center"] = [
                            int(round(origin_x + sx + sw / 2.0)),
                            int(round(origin_y + sy + sh / 2.0)),
                        ]
                    matches_out.append(match_item)

        if needle and not matches_out:
            for stitched in _stitch_adjacent_lines(raw_lines):
                for span in _find_matching_spans(stitched, needle, exact=exact):
                    sx, sy, sw, sh = span["rect"]
                    sbox = rect_to_normalized_box(sx, sy, sw, sh, mon, origin_x=origin_x, origin_y=origin_y)
                    match_item = {
                        "text": span["text"],
                        "line": str(stitched.get("text") or ""),
                        **sbox,
                    }
                    if include_screen_center:
                        match_item["screen_center"] = [
                            int(round(origin_x + sx + sw / 2.0)),
                            int(round(origin_y + sy + sh / 2.0)),
                        ]
                    matches_out.append(match_item)

        lines_out.sort(key=lambda it: (it["rect_normalized"]["y"], it["rect_normalized"]["x"]))
        matches_out.sort(key=lambda it: (it["rect_normalized"]["y"], it["rect_normalized"]["x"]))

        result: dict[str, Any] = {
            "ok": True,
            "language": raw.get("language", ""),
            "elapsed_ms": raw.get("elapsed_ms", 0),
            "monitor_index": mon["index"],
            "capture_rect": capture_rect,
        }
        if isinstance(win_info, dict) and win_info.get("hwnd"):
            result["hwnd"] = int(win_info["hwnd"])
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

    def close(self) -> None:
        self._worker.close()
