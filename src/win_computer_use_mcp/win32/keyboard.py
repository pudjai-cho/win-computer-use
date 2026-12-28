"""Keyboard parsing (supports ctrl+-, ctrl++), scan codes, paced hotkeys, and Unicode typing."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes

from .input_state import track_key_down, untrack_key_up
from .send_input import (
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    SendInputError,
    make_key_input,
    send_inputs,
)

logger = logging.getLogger(__name__)

_USER32: ctypes.WinDLL | None = None


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is None:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.VkKeyScanW.argtypes = [ctypes.c_uint16]
        u32.VkKeyScanW.restype = wintypes.SHORT
        _USER32 = u32
    return _USER32

VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bksp": 0x08,
    "tab": 0x09, "clear": 0x0C,
    "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13, "capslock": 0x14, "caps": 0x14,
    "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "spacebar": 0x20,
    "pgup": 0x21, "pageup": 0x21, "page_up": 0x21,
    "pgdn": 0x22, "pagedown": 0x22, "page_down": 0x22,
    "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "super": 0x5B, "meta": 0x5B, "cmd": 0x5B,
    "rwin": 0x5C, "apps": 0x5D,
    "numlock": 0x90, "scrolllock": 0x91,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    "plus": 0xBB, "equals": 0xBB, "equal": 0xBB, "+": 0xBB, "=": 0xBB,
    "comma": 0xBC, ",": 0xBC,
    "minus": 0xBD, "-": 0xBD,
    "period": 0xBE, "dot": 0xBE, ".": 0xBE,
    "slash": 0xBF, "/": 0xBF,
    "grave": 0xC0, "backtick": 0xC0, "`": 0xC0,
    "lbracket": 0xDB, "[": 0xDB,
    "backslash": 0xDC, "\\": 0xDC,
    "rbracket": 0xDD, "]": 0xDD,
    "quote": 0xDE, "'": 0xDE,
    "semicolon": 0xBA, ";": 0xBA,
}

for _i in range(1, 25):
    VK_MAP[f"f{_i}"] = 0x70 + (_i - 1)
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS: set[int] = {
    0x21, 0x22, 0x23, 0x24,
    0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E,
    0x5B, 0x5C, 0x5D,
    0xA3, 0xA5,
}


def parse_key_token(token: str) -> tuple[int, bool]:
    """Parse a single key name (e.g. 'ctrl', 's', 'f8', '+', '-') into (vk, is_extended)."""
    norm = token.strip().lower()
    if not norm:
        raise ValueError("Empty key token")
    if norm in VK_MAP:
        vk = VK_MAP[norm]
        return vk, vk in EXTENDED_VKS
    if len(norm) == 1 and sys.platform == "win32":
        res = int(_get_user32().VkKeyScanW(ord(norm)))
        if res != -1:
            vk = res & 0xFF
            return vk, vk in EXTENDED_VKS
    raise ValueError(f"Unknown key token: {token!r}")


def _split_combo_tokens(raw: str, sep: str) -> list[str]:
    """Split a hotkey string by `sep`, preserving a trailing literal separator key (e.g. 'ctrl++')."""
    if raw.endswith(sep + sep):
        prefix = raw[: -len(sep) - 1]
        head = [p.strip() for p in prefix.split(sep) if p.strip()]
        return head + [sep]
    return [p.strip() for p in raw.split(sep) if p.strip()]


def parse_hotkey_combo(combo: str) -> list[tuple[int, bool]]:
    """Parse a combo like 'ctrl+shift+s', 'ctrl+-', 'ctrl++', or 'ctrl-c' into (vk, is_extended)."""
    raw = (combo or "").strip()
    if not raw:
        raise ValueError("Empty hotkey combo")
    if raw in {"+", "-"}:
        return [parse_key_token(raw)]
    if "+" in raw:
        parts = _split_combo_tokens(raw, "+")
    elif "-" in raw:
        parts = _split_combo_tokens(raw, "-")
    else:
        parts = [raw]
    if not parts:
        raise ValueError(f"Empty hotkey combo: {combo!r}")
    return [parse_key_token(p) for p in parts]


def _send_vk(vk: int, extended: bool, key_up: bool = False) -> None:
    flags = (KEYEVENTF_EXTENDEDKEY if extended else 0) | (KEYEVENTF_KEYUP if key_up else 0)
    send_inputs([make_key_input(vk=vk, flags=flags)])


def _release_vk_if_held(vk: int, ext: bool, *, suppress_error: bool) -> None:
    if not untrack_key_up(vk, ext):
        return
    try:
        _send_vk(vk, ext, key_up=True)
    except SendInputError as exc:
        if not suppress_error:
            raise
        logger.warning("Failed to release key VK=0x%X after error: %s", vk, exc)


@contextmanager
def hold_modifiers(modifiers: Sequence[str] | None) -> Iterator[None]:
    """Press modifier keys down around an action, always releasing in reverse order."""
    parsed = [parse_key_token(m) for m in (modifiers or ()) if m and m.strip()]
    pressed: list[tuple[int, bool]] = []
    had_error = False
    try:
        for vk, ext in parsed:
            _send_vk(vk, ext, key_up=False)
            track_key_down(vk, ext)
            pressed.append((vk, ext))
        if pressed:
            time.sleep(0.02)
        yield
    except BaseException:
        had_error = True
        raise
    finally:
        if pressed:
            time.sleep(0.02)
            for vk, ext in reversed(pressed):
                _release_vk_if_held(vk, ext, suppress_error=had_error)


def keyboard_hotkey(combo: str, pace_sec: float = 0.02) -> None:
    """Trigger a keyboard shortcut with hardware scan codes and modifier pacing."""
    keys = parse_hotkey_combo(combo)
    if len(keys) == 1:
        vk, ext = keys[0]
        had_error = False
        _send_vk(vk, ext, key_up=False)
        track_key_down(vk, ext)
        try:
            time.sleep(0.015)
        except BaseException:
            had_error = True
            raise
        finally:
            _release_vk_if_held(vk, ext, suppress_error=had_error)
        return

    mods, main = keys[:-1], keys[-1]
    pressed: list[tuple[int, bool]] = []
    had_error = False
    try:
        for vk, ext in mods:
            _send_vk(vk, ext, key_up=False)
            track_key_down(vk, ext)
            pressed.append((vk, ext))
        time.sleep(pace_sec)
        _send_vk(main[0], main[1], key_up=False)
        track_key_down(main[0], main[1])
        pressed.append((main[0], main[1]))
        time.sleep(0.015)
        _release_vk_if_held(main[0], main[1], suppress_error=False)
        pressed.pop()
        time.sleep(pace_sec)
    except BaseException:
        had_error = True
        raise
    finally:
        for vk, ext in reversed(pressed):
            _release_vk_if_held(vk, ext, suppress_error=had_error)


def keyboard_press(
    key: str,
    repeat: int = 1,
    interval_sec: float = 0.025,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Press a single key `repeat` times (clamped 1..50); returns actual count sent."""
    vk, ext = parse_key_token(key)
    count = max(1, min(50, int(repeat)))
    sent = 0
    for i in range(count):
        if should_stop is not None and should_stop():
            break
        had_error = False
        _send_vk(vk, ext, key_up=False)
        track_key_down(vk, ext)
        try:
            time.sleep(0.01)
        except BaseException:
            had_error = True
            raise
        finally:
            _release_vk_if_held(vk, ext, suppress_error=had_error)
        sent += 1
        if i + 1 < count:
            time.sleep(interval_sec)
    return sent


def keyboard_type(
    text: str,
    char_delay_sec: float = 0.016,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Type arbitrary Unicode text via paced per-character SendInput KEYEVENTF_UNICODE.

    Windows 11 WinUI 3 / RichEdit apps (e.g. modern Notepad) drop, truncate, or repeat
    characters when large KEYEVENTF_UNICODE batches are submitted in one SendInput call.
    Sending one code point per call (keeping UTF-16 surrogate pairs together for emoji)
    with a ~16 ms pacing delay keeps ASCII, Thai, CJK, symbols, and emoji exact without
    modifying the user's clipboard. Returns the number of characters typed.
    """
    if not text:
        return 0
    delay = max(0.0, float(char_delay_sec))
    chars = [ch for ch in text if ch != "\r"]
    sent = 0
    for idx, ch in enumerate(chars):
        if should_stop is not None and should_stop():
            break
        if ch == "\n":
            events = [make_key_input(vk=0x0D), make_key_input(vk=0x0D, flags=KEYEVENTF_KEYUP)]
        elif ch == "\t":
            events = [make_key_input(vk=0x09), make_key_input(vk=0x09, flags=KEYEVENTF_KEYUP)]
        else:
            raw = ch.encode("utf-16-le")
            events = []
            for i in range(0, len(raw), 2):
                code_unit = int.from_bytes(raw[i : i + 2], "little")
                events.append(make_key_input(vk=0, scan=code_unit, flags=KEYEVENTF_UNICODE))
                events.append(
                    make_key_input(vk=0, scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
                )
        send_inputs(events)
        sent += 1
        if delay > 0 and idx + 1 < len(chars):
            time.sleep(delay)
    return sent
