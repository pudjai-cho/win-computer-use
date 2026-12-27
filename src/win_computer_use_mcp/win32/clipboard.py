"""64-bit-safe Win32 clipboard get/set with retry backoff and Ctrl+V paste helper."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any

from .keyboard import keyboard_hotkey

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL


def _open_clipboard_retry(retries: int = 6, delay_sec: float = 0.015) -> bool:
    for _ in range(max(1, retries)):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(delay_sec)
    return False


def get_clipboard_text(max_chars: int = 20000) -> dict[str, Any]:
    """Read UTF-16 text from the Windows clipboard without touching non-text content."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Clipboard requires Windows"}
    if not _open_clipboard_retry():
        return {"ok": False, "error": "Clipboard is locked by another application"}
    try:
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return {"ok": True, "has_text": False, "text": "", "length": 0}
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return {"ok": True, "has_text": False, "text": "", "length": 0}
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return {"ok": False, "error": "GlobalLock failed for clipboard handle"}
        try:
            text = ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()

    limit = max(1, int(max_chars))
    truncated = len(text) > limit
    out_text = text[:limit] if truncated else text
    return {
        "ok": True,
        "has_text": True,
        "text": out_text,
        "length": len(text),
        "truncated": truncated,
    }


def set_clipboard_text(text: str) -> dict[str, Any]:
    """Write Unicode text to the Windows clipboard."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Clipboard requires Windows"}
    encoded = (text + "\0").encode("utf-16-le")
    if not _open_clipboard_retry():
        return {"ok": False, "error": "Clipboard is locked by another application"}
    try:
        _user32.EmptyClipboard()
        hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            return {"ok": False, "error": "GlobalAlloc failed"}
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            _kernel32.GlobalFree(hmem)
            return {"ok": False, "error": "GlobalLock failed"}
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            _kernel32.GlobalUnlock(hmem)
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            _kernel32.GlobalFree(hmem)
            return {"ok": False, "error": "SetClipboardData failed"}
    finally:
        _user32.CloseClipboard()
    return {"ok": True, "length": len(text)}


def paste_text(text: str) -> dict[str, Any]:
    """Copy text to clipboard and paste it via Ctrl+V (fast, avoids IDE auto-indent)."""
    res = set_clipboard_text(text)
    if not res.get("ok"):
        return res
    time.sleep(0.025)
    keyboard_hotkey("ctrl+v")
    return {"ok": True, "action": "paste", "length": len(text)}
