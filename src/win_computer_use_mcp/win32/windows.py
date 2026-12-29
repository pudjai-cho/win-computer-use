"""Windows app enumeration (process/class/elevation metadata), focus verification, and window ops."""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes
from typing import Any

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20
ERROR_ACCESS_DENIED = 5
GA_ROOT = 2
GA_ROOTOWNER = 3
GW_OWNER = 4

_IGNORED_TITLES = {
    "Program Manager",
    "WinComputerUseStatusBorder",
    "WinComputerUseHighlight",
    "WinComputerUseClickPulse",
    "WinComputerUseTextInput",
}
_IGNORED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
}

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_USER32: ctypes.WinDLL | None = None
_KERNEL32: ctypes.WinDLL | None = None
_ADVAPI32: ctypes.WinDLL | None = None
_DWMAPI: ctypes.WinDLL | None = None
_SELF_ELEVATED: bool | None = None


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.WindowFromPoint.argtypes = [wintypes.POINT]
        u32.WindowFromPoint.restype = wintypes.HWND
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetWindow.restype = wintypes.HWND
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetClassNameW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.EnumWindows.argtypes = [_EnumWindowsProc, wintypes.LPARAM]
        u32.EnumWindows.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u32.AttachThreadInput.restype = wintypes.BOOL
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        _USER32 = u32
    return _USER32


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
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = wintypes.DWORD
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        _KERNEL32 = k32
    return _KERNEL32


def _get_advapi32() -> ctypes.WinDLL:
    global _ADVAPI32
    if _ADVAPI32 is None:
        a32 = ctypes.WinDLL("advapi32", use_last_error=True)
        a32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        a32.OpenProcessToken.restype = wintypes.BOOL
        a32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        a32.GetTokenInformation.restype = wintypes.BOOL
        _ADVAPI32 = a32
    return _ADVAPI32


def _get_dwmapi() -> ctypes.WinDLL:
    global _DWMAPI
    if _DWMAPI is None:
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwm.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        _DWMAPI = dwm
    return _DWMAPI


def is_current_process_elevated() -> bool:
    """Return True when the current process runs with an elevated (admin) token."""
    global _SELF_ELEVATED
    if _SELF_ELEVATED is not None:
        return _SELF_ELEVATED
    if sys.platform != "win32":
        _SELF_ELEVATED = False
        return False
    elevated = False
    try:
        k32 = _get_kernel32()
        a32 = _get_advapi32()
        token = wintypes.HANDLE()
        if a32.OpenProcessToken(k32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            try:
                info = _TOKEN_ELEVATION()
                ret_len = wintypes.DWORD(0)
                if a32.GetTokenInformation(
                    token,
                    TOKEN_ELEVATION_CLASS,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                    ctypes.byref(ret_len),
                ):
                    elevated = bool(info.TokenIsElevated)
            finally:
                k32.CloseHandle(token)
    except Exception:
        elevated = False
    _SELF_ELEVATED = elevated
    return elevated


def is_process_elevated(pid: int) -> bool | None:
    """Return True/False for target process elevation, or None if unavailable.

    From a non-elevated (medium-IL) process, OpenProcess or OpenProcessToken on an
    elevated process fails with ERROR_ACCESS_DENIED (5), which is treated as elevated.
    """
    if sys.platform != "win32" or pid <= 0:
        return None
    if pid == os.getpid():
        return is_current_process_elevated()
    try:
        k32 = _get_kernel32()
        a32 = _get_advapi32()
        self_elev = is_current_process_elevated()
        ctypes.set_last_error(0)
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = int(ctypes.get_last_error())
            if err == ERROR_ACCESS_DENIED and not self_elev:
                return True
            return None
        try:
            token = wintypes.HANDLE()
            ctypes.set_last_error(0)
            if not a32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
                err = int(ctypes.get_last_error())
                if err == ERROR_ACCESS_DENIED and not self_elev:
                    return True
                return None
            try:
                info = _TOKEN_ELEVATION()
                ret_len = wintypes.DWORD(0)
                if a32.GetTokenInformation(
                    token,
                    TOKEN_ELEVATION_CLASS,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                    ctypes.byref(ret_len),
                ):
                    return bool(info.TokenIsElevated)
                return None
            finally:
                k32.CloseHandle(token)
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None


def _get_window_pid(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    try:
        pid = wintypes.DWORD(0)
        _get_user32().GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def is_window_elevated(hwnd: int) -> bool:
    """Return True if the owning process of `hwnd` is elevated (or UIPI-inaccessible)."""
    pid = _get_window_pid(hwnd)
    return bool(is_process_elevated(pid))


def is_window_uipi_blocked(hwnd: int) -> bool:
    """Return True when sending input to `hwnd` is likely blocked by Windows UIPI."""
    if sys.platform != "win32" or not hwnd:
        return False
    return (not is_current_process_elevated()) and is_window_elevated(hwnd)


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


def _is_window_cloaked(hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_int(0)
        hr = int(
            _get_dwmapi().DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                DWMWA_CLOAKED,
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def get_window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = _get_user32()
    h = wintypes.HWND(hwnd)
    length = int(user32.GetWindowTextLengthW(h))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(h, buf, length + 1)
    return buf.value


def get_window_class_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        copied = int(_get_user32().GetClassNameW(wintypes.HWND(hwnd), buf, 256))
        return buf.value if copied > 0 else ""
    except Exception:
        return ""


def get_window_process_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        pid = _get_window_pid(hwnd)
        if not pid:
            return ""
        kernel32 = _get_kernel32()
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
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
    user32 = _get_user32()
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
    if sys.platform != "win32":
        return None
    user32 = _get_user32()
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
        "is_elevated": is_window_elevated(hwnd),
        "rect": {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        },
    }


def list_windows(include_system: bool = False) -> list[dict[str, Any]]:
    """List visible top-level windows with process/class/elevation metadata."""
    if sys.platform != "win32":
        return []
    user32 = _get_user32()
    fg = int(user32.GetForegroundWindow() or 0)
    windows: list[dict[str, Any]] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        h_int = int(hwnd or 0)
        if not h_int:
            return True
        h = wintypes.HWND(h_int)
        if not user32.IsWindowVisible(h) or _is_window_cloaked(h_int):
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
        user32.GetWindowRect(h, ctypes.byref(rect))
        w = int(rect.right - rect.left)
        h_px = int(rect.bottom - rect.top)
        if w <= 0 or h_px <= 0:
            return True
        windows.append(
            {
                "hwnd": h_int,
                "title": title,
                "process_name": get_window_process_name(h_int),
                "class_name": cls_name,
                "is_foreground": h_int == fg,
                "minimized": bool(user32.IsIconic(h)),
                "is_elevated": is_window_elevated(h_int),
                "rect": {
                    "left": int(rect.left),
                    "top": int(rect.top),
                    "width": w,
                    "height": h_px,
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
        if _get_user32().IsWindow(wintypes.HWND(hwnd)):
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
            if pname == needle and (not title or title.lower() in w["title"].lower()):
                return w
        for w in wins:
            pname = str(w.get("process_name") or "").lower().removesuffix(".exe")
            if needle in pname and (not title or title.lower() in w["title"].lower()):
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


def _matches_foreground(user32: ctypes.WinDLL, target_hwnd: int, fg_hwnd: int) -> bool:
    """Return True if `fg_hwnd` is `target_hwnd` or an owned popup/dialog belonging to it."""
    if not fg_hwnd or not target_hwnd:
        return False
    if fg_hwnd == target_hwnd:
        return True
    fg_h = wintypes.HWND(fg_hwnd)
    root_owner = int(user32.GetAncestor(fg_h, GA_ROOTOWNER) or 0)
    if root_owner == target_hwnd:
        return True
    owner = int(user32.GetWindow(fg_h, GW_OWNER) or 0)
    return owner == target_hwnd


def is_same_window_or_owned(hwnd: int, owner_hwnd: int) -> bool:
    """Return True when `hwnd` equals `owner_hwnd` or is an owned popup/dialog of it."""
    if not hwnd or not owner_hwnd:
        return False
    h_int = int(hwnd)
    o_int = int(owner_hwnd)
    if h_int == o_int:
        return True
    if sys.platform != "win32":
        return False
    try:
        return _matches_foreground(_get_user32(), o_int, h_int)
    except Exception:
        return False


def focus_window(
    hwnd: int | None = None,
    title: str = "",
    process: str = "",
    *,
    verify_timeout_ms: int = 250,
) -> dict[str, Any]:
    """Focus a window and poll GetForegroundWindow() to report truthful post-focus state."""
    target = _find_window(hwnd=hwnd, title=title, process=process)
    if not target:
        return {
            "ok": False,
            "error": f"Window not found (hwnd={hwnd}, title={title!r}, process={process!r})",
        }
    user32 = _get_user32()
    kernel32 = _get_kernel32()
    target_hwnd = int(target["hwnd"])
    h = wintypes.HWND(target_hwnd)
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    fg = user32.GetForegroundWindow()
    if not user32.SetForegroundWindow(h):
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
        tgt_tid = int(user32.GetWindowThreadProcessId(h, None))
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

    timeout_sec = max(0.0, float(verify_timeout_ms) / 1000.0)
    deadline = time.monotonic() + timeout_sec
    while True:
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        is_minimized = bool(user32.IsIconic(h))
        is_fg = _matches_foreground(user32, target_hwnd, fg_hwnd)
        if is_fg and not is_minimized:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.01, remaining))

    elevated = is_window_elevated(target_hwnd)
    uipi_blocked = is_window_uipi_blocked(target_hwnd)
    window_info = {
        **target,
        "is_foreground": is_fg,
        "minimized": is_minimized,
        "is_elevated": elevated,
    }
    if is_fg and not is_minimized:
        return {"ok": True, "window": window_info, "foreground_hwnd": fg_hwnd}

    if uipi_blocked:
        err_msg = (
            f"Could not focus elevated window {target.get('title')!r} "
            "(likely blocked by Windows UIPI)"
        )
    elif is_minimized:
        err_msg = f"Window {target.get('title')!r} remained minimized after restore attempt"
    else:
        err_msg = (
            f"Failed to bring window {target.get('title')!r} to the foreground "
            f"(foreground_hwnd={fg_hwnd})"
        )
    return {
        "ok": False,
        "error": err_msg,
        "reason": "elevated_window_uipi" if uipi_blocked else "focus_failed",
        "uipi_blocked": uipi_blocked,
        "window": window_info,
        "foreground_hwnd": fg_hwnd,
        "foreground_title": get_window_title(fg_hwnd) if fg_hwnd else "",
    }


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
    user32 = _get_user32()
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
