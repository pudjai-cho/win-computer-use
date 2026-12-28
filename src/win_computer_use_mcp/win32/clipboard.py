"""64-bit-safe, bounds-checked Win32 clipboard get/set with validation and Ctrl+V paste helper."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any

from .keyboard import keyboard_hotkey
from .send_input import SendInputError

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_USER32: ctypes.WinDLL | None = None
_KERNEL32: ctypes.WinDLL | None = None


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.OpenClipboard.restype = wintypes.BOOL
        u32.CloseClipboard.argtypes = []
        u32.CloseClipboard.restype = wintypes.BOOL
        u32.EmptyClipboard.argtypes = []
        u32.EmptyClipboard.restype = wintypes.BOOL
        u32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        u32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        u32.GetClipboardData.argtypes = [wintypes.UINT]
        u32.GetClipboardData.restype = wintypes.HANDLE
        u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u32.SetClipboardData.restype = wintypes.HANDLE
        _USER32 = u32
    return _USER32


def _get_kernel32() -> ctypes.WinDLL:
    global _KERNEL32
    if _KERNEL32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalAlloc.restype = wintypes.HGLOBAL
        k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k32.GlobalUnlock.restype = wintypes.BOOL
        k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        k32.GlobalFree.restype = wintypes.HGLOBAL
        k32.GlobalSize.argtypes = [wintypes.HGLOBAL]
        k32.GlobalSize.restype = ctypes.c_size_t
        _KERNEL32 = k32
    return _KERNEL32


def _open_clipboard_retry(retries: int = 6, delay_sec: float = 0.015) -> bool:
    u32 = _get_user32()
    for _ in range(max(1, retries)):
        if u32.OpenClipboard(None):
            return True
        time.sleep(delay_sec)
    return False


def get_clipboard_text(max_chars: int = 20000) -> dict[str, Any]:
    """Read UTF-16 text from the Windows clipboard bounded by GlobalSize and max_chars."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Clipboard requires Windows"}
    limit = max(1, int(max_chars))
    if not _open_clipboard_retry():
        return {"ok": False, "error": "Clipboard is locked by another application"}
    u32 = _get_user32()
    k32 = _get_kernel32()
    try:
        if not u32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return {"ok": True, "has_text": False, "text": "", "length": 0, "truncated": False}
        handle = u32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return {"ok": True, "has_text": False, "text": "", "length": 0, "truncated": False}
        byte_size = int(k32.GlobalSize(handle))
        if byte_size < 2:
            return {"ok": True, "has_text": False, "text": "", "length": 0, "truncated": False}
        max_units = byte_size // 2
        read_units = min(max_units, (limit + 1) * 2)
        ptr = k32.GlobalLock(handle)
        if not ptr:
            err = int(ctypes.get_last_error())
            return {"ok": False, "error": f"GlobalLock failed for clipboard handle (winerror={err})"}
        try:
            raw = ctypes.string_at(ptr, read_units * 2)
        finally:
            k32.GlobalUnlock(handle)
    finally:
        u32.CloseClipboard()

    if read_units < max_units and len(raw) >= 2:
        last_unit = int.from_bytes(raw[-2:], "little")
        if 0xD800 <= last_unit <= 0xDBFF:
            raw = raw[:-2]

    decoded = raw.decode("utf-16-le", errors="replace")
    nul_idx = decoded.find("\0")
    if nul_idx != -1:
        text = decoded[:nul_idx]
        truncated = len(text) > limit
        out_text = text[:limit] if truncated else text
        length = len(text)
    else:
        truncated = (read_units < max_units) or (len(decoded) > limit)
        out_text = decoded[:limit] if len(decoded) > limit else decoded
        length = len(decoded)
    return {
        "ok": True,
        "has_text": True,
        "text": out_text,
        "length": length,
        "truncated": truncated,
    }


def set_clipboard_text(text: str) -> dict[str, Any]:
    """Write validated Unicode text to the Windows clipboard."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Clipboard requires Windows"}
    if "\x00" in text:
        return {"ok": False, "error": "Clipboard text cannot contain embedded NUL characters"}
    try:
        encoded = (text + "\0").encode("utf-16-le")
    except UnicodeEncodeError as exc:
        return {"ok": False, "error": f"Clipboard text contains invalid Unicode: {exc}"}
    if not _open_clipboard_retry():
        return {"ok": False, "error": "Clipboard is locked by another application"}
    u32 = _get_user32()
    k32 = _get_kernel32()
    try:
        ctypes.set_last_error(0)
        if not u32.EmptyClipboard():
            err = int(ctypes.get_last_error())
            return {"ok": False, "error": f"EmptyClipboard failed (winerror={err})"}
        ctypes.set_last_error(0)
        hmem = k32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            err = int(ctypes.get_last_error())
            return {"ok": False, "error": f"GlobalAlloc failed (winerror={err})"}
        ctypes.set_last_error(0)
        ptr = k32.GlobalLock(hmem)
        if not ptr:
            err = int(ctypes.get_last_error())
            k32.GlobalFree(hmem)
            return {"ok": False, "error": f"GlobalLock failed (winerror={err})"}
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            k32.GlobalUnlock(hmem)
        ctypes.set_last_error(0)
        if not u32.SetClipboardData(CF_UNICODETEXT, hmem):
            err = int(ctypes.get_last_error())
            k32.GlobalFree(hmem)
            return {"ok": False, "error": f"SetClipboardData failed (winerror={err})"}
    finally:
        u32.CloseClipboard()
    return {"ok": True, "length": len(text)}


def paste_text(text: str) -> dict[str, Any]:
    """Copy text to clipboard and paste it via Ctrl+V (fast, avoids IDE auto-indent)."""
    res = set_clipboard_text(text)
    if not res.get("ok"):
        return res
    time.sleep(0.025)
    try:
        keyboard_hotkey("ctrl+v")
    except SendInputError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "reason": "elevated_window_uipi" if exc.uipi_blocked else "send_input_failed",
            "uipi_blocked": exc.uipi_blocked,
            "winerror": exc.winerror,
        }
    return {"ok": True, "action": "paste", "length": len(text)}
