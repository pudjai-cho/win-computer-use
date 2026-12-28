"""Win32 SendInput structs (40 bytes verified on x64) and low-level event builders."""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

logger = logging.getLogger(__name__)

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MAPVK_VK_TO_VSC = 0
ERROR_ACCESS_DENIED = 5

_USER32: ctypes.WinDLL | None = None


class SendInputError(RuntimeError):
    """Raised when Win32 SendInput sends fewer events than requested."""

    def __init__(self, *, requested: int, sent: int, winerror: int = 0) -> None:
        self.requested = requested
        self.sent = sent
        self.winerror = winerror
        self.uipi_blocked = winerror == ERROR_ACCESS_DENIED
        detail = " (likely blocked by UIPI / elevated target window)" if self.uipi_blocked else ""
        super().__init__(
            f"SendInput sent {sent}/{requested} events (winerror={winerror}){detail}"
        )


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


if ctypes.sizeof(ctypes.c_void_p) == 8:
    assert ctypes.sizeof(INPUT) == 40, f"Expected 40-byte INPUT on x64, got {ctypes.sizeof(INPUT)}"


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u32.SendInput.restype = wintypes.UINT
        u32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        u32.MapVirtualKeyW.restype = wintypes.UINT
        _USER32 = u32
    return _USER32


def vk_to_scancode(vk: int) -> int:
    """Translate a virtual-key code to its hardware scan code via MapVirtualKeyW."""
    if sys.platform != "win32" or vk <= 0:
        return 0
    try:
        return int(_get_user32().MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)) & 0xFF
    except Exception:
        return 0


def make_mouse_input(flags: int, dx: int = 0, dy: int = 0, mouse_data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.u.mi = MOUSEINPUT(
        dx=dx,
        dy=dy,
        mouseData=ctypes.c_uint32(mouse_data).value,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def make_key_input(vk: int = 0, scan: int | None = None, flags: int = 0) -> INPUT:
    resolved_scan = vk_to_scancode(vk) if scan is None else scan
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = KEYBDINPUT(
        wVk=vk,
        wScan=resolved_scan,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def send_inputs(inputs: list[INPUT]) -> int:
    """Send input events via Win32 SendInput; raise SendInputError on partial/zero delivery."""
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    ctypes.set_last_error(0)
    sent = int(_get_user32().SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))
    if sent != len(inputs):
        err = int(ctypes.get_last_error())
        logger.warning("SendInput sent %d/%d events (winerror=%d)", sent, len(inputs), err)
        raise SendInputError(requested=len(inputs), sent=sent, winerror=err)
    return sent
