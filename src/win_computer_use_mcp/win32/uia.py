"""Persistent DPI-aware Windows UI Automation worker with deep wrapper-aware traversal."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from typing import Any

from .dpi import resolve_monitor

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_PS_UIA_LOOP = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WcuNative {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@ -ErrorAction SilentlyContinue | Out-Null

try { [void][WcuNative]::SetProcessDpiAwarenessContext([IntPtr](-4)) } catch {}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$interactiveTypes = [System.Collections.Generic.HashSet[string]]::new([string[]]@(
    'Button','Edit','ComboBox','CheckBox','RadioButton','TabItem',
    'MenuItem','ListItem','Hyperlink','TreeItem','Slider','SplitButton',
    'DataItem','Document','MenuBar','ToolBar'
))
$wrapperTypes = [System.Collections.Generic.HashSet[string]]::new([string[]]@(
    'Pane','Group','Custom','Window','Document','ScrollBar'
))

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $req = $line | ConvertFrom-Json
        if ($req.cmd -eq 'quit') { break }
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $hwnd = if ($null -ne $req.hwnd -and [int64]$req.hwnd -ne 0) { [IntPtr][int64]$req.hwnd } else { [WcuNative]::GetForegroundWindow() }
        if ($hwnd -eq [IntPtr]::Zero) {
            [Console]::Out.WriteLine('{"ok":false,"error":"No foreground window"}')
            [Console]::Out.Flush()
            continue
        }
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
        $maxDepth = [int]$req.max_depth
        $maxRawDepth = [Math]::Max(24, $maxDepth * 2)
        $maxElements = [int]$req.max_elements
        $interactiveOnly = [bool]$req.interactive_only
        $timeoutMs = [int]$req.timeout_ms
        $query = if ($null -ne $req.query) { ([string]$req.query).Trim().ToLowerInvariant() } else { '' }

        $queue = New-Object 'System.Collections.Generic.Queue[object]'
        $queue.Enqueue(@{ el = $root; sem = 0; raw = 0 })
        $elements = New-Object 'System.Collections.Generic.List[object]'
        $truncated = $false

        while ($queue.Count -gt 0) {
            if ($elements.Count -ge $maxElements -or $sw.ElapsedMilliseconds -ge $timeoutMs) {
                $truncated = $true
                break
            }
            $item = $queue.Dequeue()
            $el = $item.el
            $sem = $item.sem
            $raw = $item.raw
            try {
                $cur = $el.Current
                $ct = $cur.ControlType.ProgrammaticName -replace '^ControlType\.', ''
                $rect = $cur.BoundingRectangle
                $validRect = (-not $rect.IsEmpty) -and ($rect.Width -ge 4) -and ($rect.Height -ge 4) -and (-not $cur.IsOffscreen)
                $name = if ($cur.Name) { [string]$cur.Name } else { '' }
                $autoId = if ($cur.AutomationId) { [string]$cur.AutomationId } else { '' }
                if ($name.Length -gt 80) { $name = $name.Substring(0, 80) }
                if ($raw -gt 0 -and $validRect) {
                    $include = if ($interactiveOnly) { $interactiveTypes.Contains($ct) } else { ($name -ne '') -or $interactiveTypes.Contains($ct) }
                    if ($include -and $query -ne '') {
                        $include = $name.ToLowerInvariant().Contains($query) -or $autoId.ToLowerInvariant().Contains($query)
                    }
                    if ($include) {
                        $elements.Add([ordered]@{
                            type = $ct
                            name = $name
                            automation_id = $autoId
                            enabled = [bool]$cur.IsEnabled
                            depth = $sem
                            raw_depth = $raw
                            left = [int][Math]::Round($rect.Left)
                            top = [int][Math]::Round($rect.Top)
                            width = [int][Math]::Round($rect.Width)
                            height = [int][Math]::Round($rect.Height)
                        })
                    }
                }
                $nextSem = if ($wrapperTypes.Contains($ct)) { $sem } else { $sem + 1 }
                if ($nextSem -le $maxDepth -and $raw -lt $maxRawDepth) {
                    $child = $walker.GetFirstChild($el)
                    while ($null -ne $child) {
                        if ($sw.ElapsedMilliseconds -ge $timeoutMs) { $truncated = $true; break }
                        $queue.Enqueue(@{ el = $child; sem = $nextSem; raw = $raw + 1 })
                        $child = $walker.GetNextSibling($child)
                    }
                }
            } catch {}
        }
        $out = [ordered]@{
            ok = $true
            window_title = if ($root.Current.Name) { [string]$root.Current.Name } else { '' }
            elapsed_ms = [int]$sw.ElapsedMilliseconds
            truncated = $truncated
            elements = $elements
        } | ConvertTo-Json -Depth 5 -Compress
        [Console]::Out.WriteLine($out)
        [Console]::Out.Flush()
    } catch {
        $err = [ordered]@{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
        [Console]::Out.Flush()
    }
}
"""


class WindowsUIA:
    """Thread-safe Windows UI Automation inspector using a persistent PowerShell worker."""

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
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_UIA_LOOP],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            return self._proc
        except Exception as exc:
            logger.warning("Failed to start UIA worker: %s", exc)
            return None

    def inspect(
        self,
        monitor: str = "active",
        hwnd: int | None = None,
        max_depth: int = 8,
        max_elements: int = 80,
        interactive_only: bool = True,
        query: str = "",
        timeout_ms: int = 2500,
    ) -> dict[str, Any]:
        clean_query = (query or "").strip()
        req = {
            "hwnd": int(hwnd) if hwnd else 0,
            "max_depth": max(1, min(24, int(max_depth))),
            "max_elements": max(1, min(250, int(max_elements))),
            "interactive_only": bool(interactive_only),
            "query": clean_query,
            "timeout_ms": max(300, min(8000, int(timeout_ms))),
        }
        with self._lock:
            proc = self._ensure_started()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return {"ok": False, "error": "Windows UIA worker unavailable"}
            try:
                proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                proc.stdin.flush()
                line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
                if not line:
                    self._close_locked()
                    return {"ok": False, "error": "UIA worker exited unexpectedly"}
                data = json.loads(line)
            except Exception as exc:
                self._close_locked()
                return {"ok": False, "error": f"UIA query failed: {exc}"}

        if not data.get("ok"):
            return data

        mon = resolve_monitor(monitor)
        mw = max(1.0, float(mon["width"]))
        mh = max(1.0, float(mon["height"]))
        ml = float(mon["left"])
        mt = float(mon["top"])

        normalized: list[dict[str, Any]] = []
        for el in data.get("elements") or []:
            x = round(((el["left"] - ml) / mw) * 1000.0, 1)
            y = round(((el["top"] - mt) / mh) * 1000.0, 1)
            w = round((el["width"] / mw) * 1000.0, 1)
            h = round((el["height"] / mh) * 1000.0, 1)
            normalized.append(
                {
                    "type": el["type"],
                    "name": el["name"],
                    "automation_id": el.get("automation_id", ""),
                    "enabled": bool(el.get("enabled", True)),
                    "depth": int(el.get("depth", 1)),
                    "center": [round(x + w / 2.0, 1), round(y + h / 2.0, 1)],
                    "rect_normalized": {"x": x, "y": y, "width": w, "height": h},
                }
            )
        uia_sparse = len(normalized) <= 4 and interactive_only and not clean_query
        result: dict[str, Any] = {
            "ok": True,
            "window_title": data.get("window_title", ""),
            "monitor_index": mon["index"],
            "elapsed_ms": data.get("elapsed_ms", 0),
            "truncated": bool(data.get("truncated", False)),
            "uia_sparse": uia_sparse,
            "count": len(normalized),
            "elements": normalized,
        }
        if uia_sparse:
            result["hint"] = (
                "Few UIA controls found (common in Electron/Chromium/custom-rendered apps). "
                "Use ocr_screen(query=...) to locate visible text and buttons."
            )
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
