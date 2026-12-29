"""Human-readable, privacy-safe action labels for the live status border."""

from __future__ import annotations

import re
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlparse

_APP_DISPLAY_NAMES: dict[str, str] = {
    "firefox": "Firefox",
    "chrome": "Chrome",
    "msedge": "Edge",
    "code": "VS Code",
    "explorer": "File Explorer",
    "notepad": "Notepad",
    "calc": "Calculator",
    "calculatorapp": "Calculator",
    "wt": "Terminal",
    "windowsterminal": "Terminal",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
    "cmd": "Command Prompt",
    "mspaint": "Paint",
    "taskmgr": "Task Manager",
    "discord": "Discord",
    "slack": "Slack",
    "spotify": "Spotify",
    "winword": "Word",
    "excel": "Excel",
    "powerpnt": "PowerPoint",
}

_STRIP_EXTS = (".exe", ".lnk", ".bat", ".cmd")

_KEY_DISPLAY_NAMES: dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "lctrl": "Ctrl",
    "rctrl": "Ctrl",
    "shift": "Shift",
    "lshift": "Shift",
    "rshift": "Shift",
    "alt": "Alt",
    "menu": "Alt",
    "lalt": "Alt",
    "ralt": "Alt",
    "win": "Win",
    "lwin": "Win",
    "rwin": "Win",
    "enter": "Enter",
    "return": "Enter",
    "tab": "Tab",
    "esc": "Esc",
    "escape": "Esc",
    "backspace": "Backspace",
    "delete": "Delete",
    "del": "Delete",
    "space": "Space",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pgup": "PgUp",
    "pageup": "PgUp",
    "pgdn": "PgDn",
    "pagedown": "PgDn",
    "home": "Home",
    "end": "End",
    "insert": "Insert",
    "ins": "Insert",
    "plus": "+",
}

_WINDOW_VERBS: dict[str, str] = {
    "focus": "Focusing",
    "minimize": "Minimizing",
    "maximize": "Maximizing",
    "restore": "Restoring",
    "close": "Closing",
}

_MOUSE_LABELS: dict[str, str] = {
    "click": "Clicking",
    "double_click": "Double-clicking",
    "right_click": "Right-clicking",
    "middle_click": "Middle-clicking",
    "move": "Moving cursor",
    "drag": "Dragging",
    "drag_path": "Drawing curve",
    "move_path": "Moving along curve",
}

_CLIPBOARD_LABELS: dict[str, str] = {
    "paste": "Pasting text",
    "set": "Copying to clipboard",
    "clipboard_set": "Copying to clipboard",
    "get": "Reading clipboard",
    "clipboard_get": "Reading clipboard",
}

_FKEY_RE = re.compile(r"^f([1-9]|1[0-9]|2[0-4])$", re.IGNORECASE)


def _truncate(text: str, max_len: int = 24) -> str:
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    return text[: max_len - 3] + "..."


def _quote_short(text: str, max_len: int = 20) -> str:
    collapsed = " ".join((text or "").split())
    return f'"{_truncate(collapsed, max_len)}"'


def _clean_app_name(raw: str) -> str:
    cleaned = (raw or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""

    low = cleaned.lower()
    if low.startswith("ms-settings:"):
        page = cleaned.split(":", 1)[1].strip().strip("/")
        if not page:
            return "Windows Settings"
        return _truncate(f"Settings ({page})", 24)

    if low.startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").strip()
        if host.lower().startswith("www."):
            host = host[4:]
        return _truncate(host or parsed.scheme or cleaned, 24)

    has_path_sep = ("\\" in cleaned) or ("/" in cleaned)
    has_strip_ext = low.endswith(_STRIP_EXTS)
    if has_path_sep or has_strip_ext or low.endswith(".msc"):
        name = PureWindowsPath(cleaned).name or cleaned
    else:
        name = cleaned

    name_low = name.lower()
    for ext in _STRIP_EXTS:
        if name_low.endswith(ext) and len(name) > len(ext):
            name = name[: -len(ext)]
            name_low = name.lower()
            break

    mapped = _APP_DISPLAY_NAMES.get(name_low)
    if mapped is not None:
        return _truncate(mapped, 24)

    if name.isalpha() and name.islower():
        name = name.capitalize()
    return _truncate(name, 24)


def _format_keys(keys: str) -> str:
    raw = (keys or "").strip()
    if not raw:
        return ""
    if raw == "+":
        return "+"
    normalized = raw.replace("++", "+PLUS")
    parts: list[str] = []
    for tok in normalized.split("+"):
        t = tok.strip()
        if not t:
            continue
        t_low = t.lower()
        mapped = _KEY_DISPLAY_NAMES.get(t_low)
        if mapped is not None:
            parts.append(mapped)
        elif _FKEY_RE.match(t) or len(t) == 1 and t.isalpha():
            parts.append(t.upper())
        else:
            parts.append(t)
    return "+".join(parts)


def label_open_target(target: str) -> str:
    """Format a readable label for `open_target`."""
    name = _clean_app_name(target)
    return f"Opening {name}" if name else "Opening app"


def label_window_action(
    action: str,
    *,
    title: str = "",
    process: str = "",
    hwnd: int | None = None,
) -> str:
    """Format a readable label for `window_action` / sequence `focus`."""
    del hwnd
    verb = _WINDOW_VERBS.get((action or "").strip().lower(), "Managing")
    if (title or "").strip():
        target = _truncate(" ".join(title.split()), 24)
    elif (process or "").strip():
        target = _clean_app_name(process)
    else:
        target = "window"
    return f"{verb} {target}" if target else f"{verb} window"


def label_mouse_action(
    action: str,
    *,
    scroll_delta: int = 0,
    scroll_x: int = 0,
    curve: str | None = None,
) -> str:
    """Format a readable label for `mouse_action`."""
    act = (action or "").strip().lower()
    if act == "scroll":
        if scroll_delta < 0:
            return "Scrolling down"
        if scroll_delta > 0:
            return "Scrolling up"
        if scroll_x > 0:
            return "Scrolling right"
        if scroll_x < 0:
            return "Scrolling left"
        return "Scrolling"
    if act == "drag_path":
        curve_norm = (curve or "").strip().lower()
        if curve_norm == "arc":
            return "Drawing arc"
        if curve_norm == "polyline":
            return "Drawing path"
        return "Drawing curve"
    return _MOUSE_LABELS.get(act, act.replace("_", " ").capitalize() or "Mouse action")


def label_keyboard_action(
    action: str,
    *,
    keys: str = "",
    repeat: int = 1,
) -> str:
    """Format a privacy-safe label for `keyboard_action` (never includes typed text)."""
    act = (action or "").strip().lower()
    if act == "type":
        return "Typing text"
    formatted = _format_keys(keys)
    if act == "hotkey":
        return f"Hotkey {formatted}" if formatted else "Hotkey"
    if act == "press":
        if not formatted:
            return "Pressing key"
        if repeat > 1:
            return f"Pressing {formatted} x{repeat}"
        return f"Pressing {formatted}"
    return act.capitalize() or "Keyboard action"


def label_clipboard_action(action: str) -> str:
    """Format a privacy-safe label for `clipboard_action` (never includes clipboard contents)."""
    act = (action or "").strip().lower()
    return _CLIPBOARD_LABELS.get(act, "Clipboard action")


def label_capture_action(
    kind: str,
    *,
    query: str = "",
    window_only: bool = False,
    hwnd: int | None = None,
    region: Any = None,
) -> str:
    """Format a readable label for capture/inspection tools."""
    k = (kind or "").strip().lower()
    if k == "screenshot":
        if region is not None:
            return "Zooming in"
        if window_only or hwnd:
            return "Capturing window"
        return "Taking screenshot"
    if k == "ocr":
        return f"Finding {_quote_short(query)}" if (query or "").strip() else "Reading screen text"
    if k == "uia":
        return f"Finding UI {_quote_short(query)}" if (query or "").strip() else "Inspecting UI"
    if k == "wait_for_change":
        return "Waiting for screen update"
    return k.replace("_", " ").capitalize() or "Capturing screen"


def label_highlight(label: str = "") -> str:
    """Format a readable label for `highlight`."""
    return f"Highlighting {_quote_short(label)}" if (label or "").strip() else "Highlighting target"


def label_sequence_step(idx: int, total: int, step: Any) -> str:
    """Format a concise readable label for an `action_sequence` step."""
    op = str(getattr(step, "op", "") or "").strip().lower()
    prefix = f"{idx + 1}/{total} "
    if op == "open":
        desc = label_open_target(str(getattr(step, "target", "") or ""))
    elif op in ("click_ui", "click_text"):
        query = str(getattr(step, "query", "") or "")
        desc = f"Clicking {_quote_short(query)}" if query.strip() else "Clicking element"
    elif op in ("wait_for_ui", "wait_for_text"):
        query = str(getattr(step, "query", "") or "")
        desc = f"Waiting for {_quote_short(query)}" if query.strip() else "Waiting for element"
    elif op in ("focus", "maximize", "minimize", "restore"):
        desc = label_window_action(
            op,
            title=str(getattr(step, "title", "") or ""),
            process=str(getattr(step, "process", "") or ""),
            hwnd=getattr(step, "hwnd", None),
        )
    elif op in ("hotkey", "press", "type"):
        desc = label_keyboard_action(
            op,
            keys=str(getattr(step, "keys", "") or ""),
            repeat=int(getattr(step, "repeat", 1) or 1),
        )
    elif op in ("paste", "clipboard_set", "clipboard_get"):
        desc = label_clipboard_action(op)
    elif op in _MOUSE_LABELS or op == "scroll":
        desc = label_mouse_action(
            op,
            scroll_delta=int(getattr(step, "scroll_delta", 0) or 0),
            scroll_x=int(getattr(step, "scroll_x", 0) or 0),
            curve=getattr(step, "curve", None),
        )
    elif op == "wait_for_change":
        desc = label_capture_action("wait_for_change")
    elif op == "wait":
        desc = "Waiting"
    else:
        desc = op.replace("_", " ").capitalize() or "Action"
    return f"{prefix}{desc}"
