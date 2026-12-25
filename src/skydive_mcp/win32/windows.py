"""Windows app enumeration (DWM cloaked filtering), focus, and window operations."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010
DWMWA_CLOAKED = 14

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _is_window_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def get_window_title(hwnd: int) -> str:
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


def get_foreground_window_info() -> dict[str, Any] | None:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {
        "hwnd": int(hwnd),
        "title": get_window_title(int(hwnd)),
        "rect": {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        },
    }


def list_windows() -> list[dict[str, Any]]:
    user32 = ctypes.windll.user32
    fg = int(user32.GetForegroundWindow() or 0)
    windows: list[dict[str, Any]] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or _is_window_cloaked(int(hwnd)):
            return True
        title = get_window_title(int(hwnd)).strip()
        if not title:
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w <= 0 or h <= 0:
            return True
        windows.append(
            {
                "hwnd": int(hwnd),
                "title": title,
                "is_foreground": int(hwnd) == fg,
                "minimized": bool(user32.IsIconic(hwnd)),
                "rect": {
                    "left": int(rect.left),
                    "top": int(rect.top),
                    "width": w,
                    "height": h,
                },
            }
        )
        return True

    user32.EnumWindows(_EnumWindowsProc(_cb), 0)
    return windows


def _find_window(hwnd: int | None = None, title: str = "") -> dict[str, Any] | None:
    if hwnd:
        if ctypes.windll.user32.IsWindow(wintypes.HWND(hwnd)):
            return {"hwnd": int(hwnd), "title": get_window_title(int(hwnd))}
        return None
    if not title:
        return None
    needle = title.lower()
    wins = list_windows()
    for w in wins:
        if w["title"].lower() == needle:
            return w
    for w in wins:
        if needle in w["title"].lower():
            return w
    return None


def focus_window(hwnd: int | None = None, title: str = "") -> dict[str, Any]:
    target = _find_window(hwnd=hwnd, title=title)
    if not target:
        return {"ok": False, "error": f"Window not found (hwnd={hwnd}, title={title!r})"}
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    h = wintypes.HWND(target["hwnd"])
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    fg = user32.GetForegroundWindow()
    if not user32.SetForegroundWindow(h):
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        tgt_tid = user32.GetWindowThreadProcessId(h, None)
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and tgt_tid != cur_tid:
                attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            user32.BringWindowToTop(h)
            user32.SetForegroundWindow(h)
        finally:
            if attached_tgt:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
    return {"ok": True, "window": target}


def window_op(action: str, hwnd: int | None = None, title: str = "") -> dict[str, Any]:
    act = action.strip().lower()
    if act == "list":
        return {"ok": True, "windows": list_windows()}
    if act == "focus":
        return focus_window(hwnd=hwnd, title=title)
    target = _find_window(hwnd=hwnd, title=title)
    if not target:
        return {"ok": False, "error": f"Window not found (hwnd={hwnd}, title={title!r})"}
    user32 = ctypes.windll.user32
    h = wintypes.HWND(target["hwnd"])
    if act == "minimize":
        user32.ShowWindow(h, SW_MINIMIZE)
    elif act == "maximize":
        user32.ShowWindow(h, SW_MAXIMIZE)
    elif act == "restore":
        user32.ShowWindow(h, SW_RESTORE)
    elif act == "close":
        user32.PostMessageW(h, WM_CLOSE, 0, 0)
    else:
        return {"ok": False, "error": f"Unknown window action: {action!r}"}
    return {"ok": True, "action": act, "window": target}
