"""Tests for Win64 INPUT struct layout and hotkey parsing including ctrl+- and ctrl++."""

from __future__ import annotations

import ctypes

import pytest

from win_computer_use_mcp.win32 import keyboard as kb_mod
from win_computer_use_mcp.win32.keyboard import keyboard_type, parse_hotkey_combo, parse_key_token
from win_computer_use_mcp.win32.send_input import INPUT, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE


def test_input_struct_size_on_x64() -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40
    else:
        assert ctypes.sizeof(INPUT) == 28


def test_parse_standard_and_symbol_hotkeys() -> None:
    assert [vk for vk, _ in parse_hotkey_combo("ctrl+shift+s")] == [0x11, 0x10, ord("S")]
    assert parse_hotkey_combo("win+r") == [(0x5B, True), (ord("R"), False)]
    assert parse_hotkey_combo("ctrl+-") == [(0x11, False), (0xBD, False)]
    assert parse_hotkey_combo("ctrl++") == [(0x11, False), (0xBB, False)]
    assert parse_hotkey_combo("ctrl+shift++") == [(0x11, False), (0x10, False), (0xBB, False)]
    assert parse_hotkey_combo("ctrl-c") == [(0x11, False), (ord("C"), False)]
    assert parse_hotkey_combo("ctrl--") == [(0x11, False), (0xBD, False)]
    assert parse_hotkey_combo("+") == [(0xBB, False)]
    assert parse_hotkey_combo("-") == [(0xBD, False)]
    assert parse_key_token("left") == (0x25, True)

    with pytest.raises(ValueError):
        parse_hotkey_combo("")


def test_keyboard_type_sends_per_char_unicode_with_pacing_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[list[INPUT]] = []
    sleeps: list[float] = []
    monkeypatch.setattr(kb_mod, "send_inputs", lambda evs: batches.append(list(evs)))
    monkeypatch.setattr(kb_mod.time, "sleep", lambda s: sleeps.append(s))

    # ASCII, Thai, CJK, emoji (surrogate pair), symbol, tab, CRLF (\r skipped)
    text = "Aส你😀€\t\r\n"
    typed = keyboard_type(text, char_delay_sec=0.016)
    assert typed == 7
    assert len(batches) == 7
    assert sleeps == [0.016] * 6

    # Emoji surrogate pair stays atomic (2 UTF-16 code units -> down/up x2 = 4 events)
    emoji_batch = batches[3]
    assert len(emoji_batch) == 4
    expected_units = [
        int.from_bytes("😀".encode("utf-16-le")[i : i + 2], "little") for i in (0, 2)
    ]
    assert [e.u.ki.wScan for e in emoji_batch] == [
        expected_units[0],
        expected_units[0],
        expected_units[1],
        expected_units[1],
    ]
    assert [e.u.ki.dwFlags for e in emoji_batch] == [
        KEYEVENTF_UNICODE,
        KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
        KEYEVENTF_UNICODE,
        KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
    ]
    # Tab and newline use VK codes
    assert [e.u.ki.wVk for e in batches[5]] == [0x09, 0x09]
    assert [e.u.ki.wVk for e in batches[6]] == [0x0D, 0x0D]

    # should_stop halts early
    batches.clear()
    sleeps.clear()
    calls = 0

    def _stop_after_two() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    assert keyboard_type("abcdef", should_stop=_stop_after_two) == 2
    assert len(batches) == 2
