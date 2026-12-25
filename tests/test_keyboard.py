"""Tests for Win64 INPUT struct layout and hotkey parsing including ctrl+- and ctrl++."""

from __future__ import annotations

import ctypes

import pytest

from win_computer_use_mcp.win32.keyboard import parse_hotkey_combo, parse_key_token
from win_computer_use_mcp.win32.send_input import INPUT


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
