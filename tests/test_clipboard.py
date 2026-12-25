"""Tests for 64-bit-safe Windows clipboard get/set (preserving original clipboard content)."""

from __future__ import annotations

from win_computer_use_mcp.win32.clipboard import get_clipboard_text, set_clipboard_text


def test_clipboard_roundtrip_restores_original() -> None:
    original = get_clipboard_text(max_chars=100_000)
    assert original["ok"] is True
    try:
        sample = "win-computer-use clipboard test — Unicode ✓ 123"
        set_res = set_clipboard_text(sample)
        assert set_res["ok"] is True

        read_res = get_clipboard_text(max_chars=1000)
        assert read_res["ok"] is True
        assert read_res["has_text"] is True
        assert read_res["text"] == sample
        assert read_res["truncated"] is False

        trunc_res = get_clipboard_text(max_chars=7)
        assert trunc_res["truncated"] is True
        assert trunc_res["text"] == sample[:7]
    finally:
        if original.get("has_text"):
            set_clipboard_text(original["text"])
