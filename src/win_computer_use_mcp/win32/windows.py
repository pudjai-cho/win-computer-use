"""Windows app enumeration (process/class metadata, noise filtering), focus, and window operations."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
from typing import Any

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_IGNORED_TITLES = {
    "Program Manager",
    "WinComputerUseStatusBorder",
    "WinComputerUseHighlight",
    "WinComputerUseClickPulse",
}
_IGNORED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
}

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_KERNEL32: ctypes.WinDLL | None = None
_USER32: ctypes.WinDLL | None = None
GA_ROOT = 2


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.WindowFromPoint.argtypes = [wintypes.POINT]
        u32.WindowFromPoint.restype = wintypes.HWND
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        _USER32 = u32
    return _USER32


def get_foreground_hwnd() -> int:
    """Return the current foreground window handle (0 on non-Windows or none)."""
    if sys.platform != "win32":
        return 0
    try:
        return int(_get_user32().GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_root_window_at_point(px: int, py: int) -> int:
    """Return the root top-level window handle visible at screen point `(px, py)`."""
    if sys.platform != "win32":
        return 0
    try:
        u32 = _get_user32()
        pt = wintypes.POINT(int(px), int(py))
        hwnd = u32.WindowFromPoint(pt)
        if not hwnd:
            return 0
        root = u32.GetAncestor(hwnd, GA_ROOT)
        return int(root or hwnd or 0)
    except Exception:
        return 0


def _get_kernel32() -> ctypes.WinDLL:
    global _KERNEL32
    if _KERNEL32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _KERNEL32 = k32
    return _KERNEL32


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


def get_window_class_name(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        copied = ctypes.windll.user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
        return buf.value if copied > 0 else ""
    except Exception:
        return ""


def get_window_process_name(hwnd: int) -> str:
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        kernel32 = _get_kernel32()
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
            return ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def get_window_rect(hwnd: int) -> dict[str, int] | None:
    """Return `{left, top, width, height}` for a valid visible non-minimized window."""
    if sys.platform != "win32" or not hwnd:
        return None
    user32 = ctypes.windll.user32
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h) or not user32.IsWindowVisible(h) or user32.IsIconic(h):
        return None
    rect = wintypes.RECT()
    if not user32.GetWindowRect(h, ctypes.byref(rect)):
        return None
    w = int(rect.right - rect.left)
    h_px = int(rect.bottom - rect.top)
    if w <= 0 or h_px <= 0:
        return None
    return {"left": int(rect.left), "top": int(rect.top), "width": w, "height": h_px}


def get_foreground_window_info() -> dict[str, Any] | None:
    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return None
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return {
        "hwnd": hwnd,
        "title": get_window_title(hwnd),
        "process_name": get_window_process_name(hwnd),
        "class_name": get_window_class_name(hwnd),
        "rect": {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        },
    }


def list_windows(include_system: bool = False) -> list[dict[str, Any]]:
    """List visible top-level windows with process/class metadata, skipping shell/overlay noise."""
    user32 = ctypes.windll.user32
    fg = int(user32.GetForegroundWindow() or 0)
    windows: list[dict[str, Any]] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        h_int = int(hwnd)
        if not user32.IsWindowVisible(hwnd) or _is_window_cloaked(h_int):
            return True
        title = get_window_title(h_int).strip()
        if not title:
            return True
        cls_name = get_window_class_name(h_int)
        if not include_system and (
            title in _IGNORED_TITLES or cls_name in _IGNORED_CLASSES
        ):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w <= 0 or h <= 0:
            return True
        windows.append(
            {
                "hwnd": h_int,
                "title": title,
                "process_name": get_window_process_name(h_int),
                "class_name": cls_name,
                "is_foreground": h_int == fg,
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


def _find_window(
    hwnd: int | None = None,
    title: str = "",
    process: str = "",
) -> dict[str, Any] | None:
    if hwnd:
        if ctypes.windll.user32.IsWindow(wintypes.HWND(hwnd)):
            return {
                "hwnd": int(hwnd),
                "title": get_window_title(int(hwnd)),
                "process_name": get_window_process_name(int(hwnd)),
            }
        return None
    wins = list_windows(include_system=False)
    if process and process.strip():
        needle = process.strip().lower().removesuffix(".exe")
        for w in wins:
            pname = str(w.get("process_name") or "").lower().removesuffix(".exe")
            if pname == needle:
                if not title or title.lower() in w["title"].lower():
                    return w
        for w in wins:
            pname = str(w.get("process_name") or "").lower().removesuffix(".exe")
            if needle in pname:
                if not title or title.lower() in w["title"].lower():
                    return w
    if not title:
        return None
    needle = title.lower()
    for w in wins:
        if w["title"].lower() == needle:
            return w
    for w in wins:
        if needle in w["title"].lower():
            return w
    return None


def focus_window(
    hwnd: int | None = None,
    title: str = "",
    process: str = "",
) -> dict[str, Any]:
    target = _find_window(hwnd=hwnd, title=title, process=process)
    if not target:
        return {
            "ok": False,
            "error": f"Window not found (hwnd={hwnd}, title={title!r}, process={process!r})",
        }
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


def window_op(
    action: str,
    hwnd: int | None = None,
    title: str = "",
    process: str = "",
    include_system: bool = False,
) -> dict[str, Any]:
    act = action.strip().lower()
    if act == "list":
        return {"ok": True, "windows": list_windows(include_system=include_system)}
    if act == "focus":
        return focus_window(hwnd=hwnd, title=title, process=process)
    target = _find_window(hwnd=hwnd, title=title, process=process)
    if not target:
        return {
            "ok": False,
            "error": f"Window not found (hwnd={hwnd}, title={title!r}, process={process!r})",
        }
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
