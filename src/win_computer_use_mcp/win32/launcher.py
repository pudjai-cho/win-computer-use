"""Launch Windows apps, folders, files, or URLs directly via ShellExecute."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from typing import Any

_SHELL32: ctypes.WinDLL | None = None


def _get_shell32() -> ctypes.WinDLL:
    global _SHELL32
    if _SHELL32 is None:
        s32 = ctypes.WinDLL("shell32", use_last_error=True)
        s32.ShellExecuteW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        s32.ShellExecuteW.restype = ctypes.c_void_p
        _SHELL32 = s32
    return _SHELL32


def open_target(target: str, args: str = "") -> dict[str, Any]:
    """Open a file path, folder, URL, or executable via Windows ShellExecute."""
    cleaned = (target or "").strip()
    if not cleaned:
        return {"ok": False, "error": "target cannot be empty"}
    if sys.platform != "win32":
        return {"ok": False, "error": "open_target requires Windows"}
    try:
        if args and args.strip():
            rc = int(_get_shell32().ShellExecuteW(None, "open", cleaned, args.strip(), None, 1) or 0)
            if rc <= 32:
                return {"ok": False, "error": f"ShellExecuteW failed (code {rc})"}
        else:
            os.startfile(cleaned)
        return {"ok": True, "target": cleaned, "args": args.strip()}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "target": cleaned}
