"""Persistent DPI-aware Windows UI Automation worker with deep wrapper-aware traversal."""

from __future__ import annotations

from typing import Any

from ._ps_worker import PersistentPowerShellWorker
from .dpi import resolve_monitor, resolve_monitor_for_rect
from .geometry import rect_to_normalized_box
from .windows import get_window_rect

_PS_UIA_LOOP = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
$cs = @"
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;
using System.Windows.Automation;

public static class WcuUiaFast {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr hWnd, uint gaFlags);

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    private const uint GW_OWNER = 4;
    private const uint GA_ROOTOWNER = 3;

    private static readonly HashSet<string> Interactive = new HashSet<string>(StringComparer.Ordinal) {
        "Button","Edit","ComboBox","CheckBox","RadioButton","TabItem",
        "MenuItem","ListItem","Hyperlink","TreeItem","Slider","SplitButton",
        "DataItem","Document","MenuBar","ToolBar"
    };
    private static readonly HashSet<string> Wrappers = new HashSet<string>(StringComparer.Ordinal) {
        "Pane","Group","Custom","Window","Document","ScrollBar","Dialog","Menu"
    };

    private static string NormText(string s) {
        if (string.IsNullOrEmpty(s)) return "";
        var sb = new StringBuilder(s.Length);
        for (int i = 0; i < s.Length; i++) {
            char c = s[i];
            if (c == '\u2018' || c == '\u2019' || c == '\u201B' || c == '\u2032') sb.Append('\'');
            else if (c == '\u201C' || c == '\u201D' || c == '\u201F' || c == '\u2033') sb.Append('"');
            else if (c == '\u00A0') sb.Append(' ');
            else sb.Append(c);
        }
        return sb.ToString().Trim().ToLowerInvariant();
    }

    private static string Esc(string s) {
        if (string.IsNullOrEmpty(s)) return "";
        var sb = new StringBuilder(s.Length + 8);
        for (int i = 0; i < s.Length; i++) {
            char c = s[i];
            if (c == '"') sb.Append("\\\"");
            else if (c == '\\') sb.Append("\\\\");
            else if (c == '\b') sb.Append("\\b");
            else if (c == '\f') sb.Append("\\f");
            else if (c == '\n') sb.Append("\\n");
            else if (c == '\r') sb.Append("\\r");
            else if (c == '\t') sb.Append("\\t");
            else if (c < 0x20) sb.AppendFormat("\\u{0:x4}", (int)c);
            else sb.Append(c);
        }
        return sb.ToString();
    }

    private struct Node {
        public AutomationElement El;
        public int Sem;
        public int Raw;
        public bool InDoc;
    }

    public static string Inspect(
        long hwndVal,
        int maxDepth,
        int maxElements,
        bool interactiveOnly,
        string query,
        bool exact,
        string controlType,
        bool enabledOnly,
        int timeoutMs
    ) {
        var sw = Stopwatch.StartNew();
        IntPtr hwnd = hwndVal != 0 ? new IntPtr(hwndVal) : GetForegroundWindow();
        if (hwnd == IntPtr.Zero) return "{\"ok\":false,\"error\":\"No foreground window\"}";

        var cr = new CacheRequest();
        cr.Add(AutomationElement.ControlTypeProperty);
        cr.Add(AutomationElement.NameProperty);
        cr.Add(AutomationElement.AutomationIdProperty);
        cr.Add(AutomationElement.BoundingRectangleProperty);
        cr.Add(AutomationElement.IsOffscreenProperty);
        cr.Add(AutomationElement.IsEnabledProperty);
        cr.Add(AutomationElement.NativeWindowHandleProperty);
        cr.TreeFilter = Automation.ControlViewCondition;
        cr.TreeScope = TreeScope.Element;

        AutomationElement root;
        using (cr.Activate()) {
            root = AutomationElement.FromHandle(hwnd);
        }
        if (root == null) return "{\"ok\":false,\"error\":\"Failed to get AutomationElement for window\"}";

        string winTitle = "";
        try { winTitle = root.Cached.Name ?? ""; } catch {}

        string q = NormText(query);
        string ctFilter = (controlType ?? "").Trim().ToLowerInvariant();
        int maxRawDepth = Math.Max(24, maxDepth * 2);

        var visitedHwnds = new HashSet<int> { hwnd.ToInt32() };
        var ownedPopups = new List<IntPtr>();
        try {
            EnumWindows((h, lp) => {
                if (ownedPopups.Count >= 8) return false;
                if (h != hwnd && IsWindowVisible(h)) {
                    if (GetWindow(h, GW_OWNER) == hwnd || GetAncestor(h, GA_ROOTOWNER) == hwnd) {
                        ownedPopups.Add(h);
                    }
                }
                return true;
            }, IntPtr.Zero);
        } catch {}

        var chromeQueue = new Queue<Node>();
        var docQueue = new Queue<Node>();
        foreach (IntPtr popupHwnd in ownedPopups) {
            try {
                AutomationElement popupRoot;
                using (cr.Activate()) {
                    popupRoot = AutomationElement.FromHandle(popupHwnd);
                }
                if (popupRoot != null) {
                    visitedHwnds.Add(popupHwnd.ToInt32());
                    chromeQueue.Enqueue(new Node { El = popupRoot, Sem = 0, Raw = 0, InDoc = false });
                }
            } catch {}
        }
        chromeQueue.Enqueue(new Node { El = root, Sem = 0, Raw = 0, InDoc = false });
        var emittedKeys = new HashSet<string>(StringComparer.Ordinal);
        bool preferDoc = true;
        var sb = new StringBuilder(4096);
        sb.Append("{\"ok\":true,\"window_title\":\"").Append(Esc(winTitle))
          .Append("\",\"hwnd\":").Append(hwnd.ToInt64())
          .Append(",\"elements\":[");

        int count = 0;
        bool truncated = false;
        while (chromeQueue.Count > 0 || docQueue.Count > 0) {
            if (count >= maxElements || sw.ElapsedMilliseconds >= timeoutMs) {
                truncated = true;
                break;
            }
            Node item;
            if (docQueue.Count > 0 && (preferDoc || chromeQueue.Count == 0)) {
                item = docQueue.Dequeue();
                preferDoc = false;
            } else {
                item = chromeQueue.Dequeue();
                preferDoc = true;
            }
            try {
                var cur = item.El.Cached;
                string ct = "";
                if (cur.ControlType != null) {
                    ct = cur.ControlType.ProgrammaticName ?? "";
                    if (ct.StartsWith("ControlType.", StringComparison.Ordinal)) ct = ct.Substring(12);
                }
                Rect rect = cur.BoundingRectangle;
                bool validRect = (!rect.IsEmpty)
                    && !double.IsNaN(rect.Left) && !double.IsInfinity(rect.Left)
                    && !double.IsNaN(rect.Top) && !double.IsInfinity(rect.Top)
                    && !double.IsNaN(rect.Width) && !double.IsInfinity(rect.Width)
                    && !double.IsNaN(rect.Height) && !double.IsInfinity(rect.Height)
                    && rect.Width >= 4.0 && rect.Height >= 4.0
                    && (!cur.IsOffscreen);
                string name = cur.Name ?? "";
                string autoId = cur.AutomationId ?? "";
                bool isEnabled = cur.IsEnabled;
                if (name.Length > 80) name = name.Substring(0, 80);

                if (item.Raw > 0 && validRect) {
                    bool include = interactiveOnly
                        ? Interactive.Contains(ct)
                        : (name.Length > 0 || Interactive.Contains(ct));
                    if (include && enabledOnly && !isEnabled) include = false;
                    if (include && ctFilter.Length > 0 && ct.ToLowerInvariant() != ctFilter) include = false;
                    if (include && q.Length > 0) {
                        string nl = NormText(name);
                        string al = NormText(autoId);
                        include = exact ? (nl == q || al == q) : (nl.Contains(q) || al.Contains(q));
                    }
                    if (include) {
                        int rl = (int)Math.Round(rect.Left);
                        int rt = (int)Math.Round(rect.Top);
                        int rw = (int)Math.Round(rect.Width);
                        int rh = (int)Math.Round(rect.Height);
                        string dedupKey = ct + "\0" + name + "\0" + autoId + "\0" + rl + "\0" + rt + "\0" + rw + "\0" + rh;
                        if (!emittedKeys.Add(dedupKey)) {
                            include = false;
                        } else {
                            if (count > 0) sb.Append(',');
                            sb.Append("{\"type\":\"").Append(Esc(ct))
                              .Append("\",\"name\":\"").Append(Esc(name)).Append('"');
                            if (autoId.Length > 0) {
                                sb.Append(",\"automation_id\":\"").Append(Esc(autoId)).Append('"');
                            }
                            sb.Append(",\"enabled\":").Append(isEnabled ? "true" : "false")
                              .Append(",\"depth\":").Append(item.Sem)
                              .Append(",\"left\":").Append(rl)
                              .Append(",\"top\":").Append(rt)
                              .Append(",\"width\":").Append(rw)
                              .Append(",\"height\":").Append(rh)
                              .Append('}');
                            count++;
                        }
                    }
                }

                int nextSem = Wrappers.Contains(ct) ? item.Sem : item.Sem + 1;
                if (nextSem <= maxDepth && item.Raw < maxRawDepth) {
                    AutomationElementCollection children = null;
                    try {
                        using (cr.Activate()) {
                            children = item.El.FindAll(TreeScope.Children, Condition.TrueCondition);
                        }
                    } catch {}
                    if (children != null) {
                        for (int i = 0; i < children.Count; i++) {
                            if (sw.ElapsedMilliseconds >= timeoutMs) {
                                truncated = true;
                                break;
                            }
                            try {
                                AutomationElement child = children[i];
                                int childHwnd = 0;
                                try { childHwnd = child.Cached.NativeWindowHandle; } catch {}
                                if (childHwnd != 0 && visitedHwnds.Contains(childHwnd)) {
                                    continue;
                                }
                                bool childInDoc = item.InDoc;
                                if (!childInDoc) {
                                    var childCtObj = child.Cached.ControlType;
                                    if (childCtObj != null) {
                                        string childCt = childCtObj.ProgrammaticName ?? "";
                                        if (childCt.StartsWith("ControlType.", StringComparison.Ordinal)) {
                                            childCt = childCt.Substring(12);
                                        }
                                        if (string.Equals(childCt, "Document", StringComparison.Ordinal)) {
                                            childInDoc = true;
                                        }
                                    }
                                }
                                var nextNode = new Node { El = child, Sem = nextSem, Raw = item.Raw + 1, InDoc = childInDoc };
                                if (childInDoc) {
                                    docQueue.Enqueue(nextNode);
                                } else {
                                    chromeQueue.Enqueue(nextNode);
                                }
                            } catch {}
                        }
                    }
                }
            } catch {}
        }

        sb.Append("],\"elapsed_ms\":").Append((int)sw.ElapsedMilliseconds)
          .Append(",\"truncated\":").Append(truncated ? "true" : "false")
          .Append('}');
        return sb.ToString();
    }
}
"@
Add-Type -TypeDefinition $cs -ReferencedAssemblies @("UIAutomationClient", "UIAutomationTypes", "WindowsBase") -ErrorAction Stop | Out-Null
try { [void][WcuUiaFast]::SetProcessDpiAwarenessContext([IntPtr](-4)) } catch {}

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $req = $line | ConvertFrom-Json
        if ($req.cmd -eq 'quit') { break }
        $hwndVal = if ($null -ne $req.hwnd) { [int64]$req.hwnd } else { [int64]0 }
        $queryVal = if ($null -ne $req.query) { [string]$req.query } else { '' }
        $exactVal = if ($null -ne $req.exact) { [bool]$req.exact } else { $false }
        $ctVal = if ($null -ne $req.control_type) { [string]$req.control_type } else { '' }
        $enabledVal = if ($null -ne $req.enabled_only) { [bool]$req.enabled_only } else { $false }
        $out = [WcuUiaFast]::Inspect(
            $hwndVal,
            [int]$req.max_depth,
            [int]$req.max_elements,
            [bool]$req.interactive_only,
            $queryVal,
            $exactVal,
            $ctVal,
            $enabledVal,
            [int]$req.timeout_ms
        )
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
    """Thread-safe Windows UI Automation inspector using a persistent compiled-C# PowerShell worker."""

    def __init__(self) -> None:
        self._worker = PersistentPowerShellWorker(_PS_UIA_LOOP, "Windows UIA", capture_stdout=True)

    def warm(self) -> bool:
        return self._worker.warm()

    def inspect(
        self,
        monitor: str = "active",
        hwnd: int | None = None,
        max_depth: int = 8,
        max_elements: int = 80,
        interactive_only: bool = True,
        query: str = "",
        exact: bool = False,
        control_type: str = "",
        enabled_only: bool = False,
        timeout_ms: int = 2500,
        include_screen_center: bool = False,
    ) -> dict[str, Any]:
        clean_query = (query or "").strip()
        clean_ct = (control_type or "").strip()
        req = {
            "hwnd": int(hwnd) if hwnd else 0,
            "max_depth": max(1, min(24, int(max_depth))),
            "max_elements": max(1, min(250, int(max_elements))),
            "interactive_only": bool(interactive_only),
            "query": clean_query,
            "exact": bool(exact),
            "control_type": clean_ct,
            "enabled_only": bool(enabled_only),
            "timeout_ms": max(300, min(8000, int(timeout_ms))),
        }
        data = self._worker.request(req)
        if not data.get("ok"):
            return data

        resolved_hwnd = int(data.get("hwnd") or hwnd or 0)
        mode = (monitor or "active").strip().lower()
        mon: dict[str, Any] | None = None
        if mode in {"active", "cursor"} and resolved_hwnd:
            wrect = get_window_rect(resolved_hwnd)
            if wrect is not None:
                mon = resolve_monitor_for_rect(wrect, fallback=monitor)
        if mon is None:
            mon = resolve_monitor(monitor)

        normalized: list[dict[str, Any]] = []
        for el in data.get("elements") or []:
            norm_box = rect_to_normalized_box(el["left"], el["top"], el["width"], el["height"], mon)
            item: dict[str, Any] = {
                "type": el["type"],
                "name": el["name"],
                "enabled": bool(el.get("enabled", True)),
                "depth": int(el.get("depth", 1)),
                **norm_box,
            }
            if include_screen_center:
                item["screen_center"] = [
                    int(round(el["left"] + el["width"] / 2.0)),
                    int(round(el["top"] + el["height"] / 2.0)),
                ]
            auto_id = el.get("automation_id", "")
            if auto_id:
                item["automation_id"] = auto_id
            normalized.append(item)
        uia_sparse = len(normalized) <= 4 and interactive_only and not clean_query and not clean_ct
        result: dict[str, Any] = {
            "ok": True,
            "window_title": data.get("window_title", ""),
            "hwnd": resolved_hwnd,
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
        elif len(normalized) == 0 and (clean_query or clean_ct):
            result["hint"] = (
                "No matching UIA controls found (web/Electron/custom controls are often outside UIA). "
                "Try ocr_screen(query=...) or click_text(query=...) to locate visible text."
            )
        return result

    def close(self) -> None:
        self._worker.close()
