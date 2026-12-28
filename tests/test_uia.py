"""Tests for the compiled C# CacheRequest DPI-aware Windows UI Automation worker."""

from __future__ import annotations

from win_computer_use_mcp.win32.uia import WindowsUIA


def test_uia_inspect_smoke() -> None:
    uia = WindowsUIA()
    try:
        assert uia.warm() is True
        res = uia.inspect(monitor="primary", max_depth=4, max_elements=15, interactive_only=False)
        assert res["ok"] is True
        assert isinstance(res["elements"], list)
        assert res["count"] == len(res["elements"])
        assert "uia_sparse" in res
        assert isinstance(res.get("hwnd"), int)
        for el in res["elements"]:
            assert "rect_normalized" in el
            assert "center" in el and len(el["center"]) == 2
            if "automation_id" in el:
                assert el["automation_id"] != ""

        filtered = uia.inspect(
            monitor="primary",
            hwnd=res["hwnd"] or None,
            max_depth=6,
            max_elements=10,
            interactive_only=True,
            control_type="Button",
            enabled_only=True,
            query="__definitely_no_such_control_xyz__",
            exact=True,
        )
        assert filtered["ok"] is True
        assert filtered["count"] == 0
        assert "hint" in filtered
        assert "ocr_screen" in filtered["hint"]
        assert "click_text" in filtered["hint"]
    finally:
        uia.close()
