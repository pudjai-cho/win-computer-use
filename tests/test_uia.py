"""Smoke test for the wrapper-aware DPI-aware Windows UI Automation worker."""

from __future__ import annotations

from win_computer_use_mcp.win32.uia import WindowsUIA


def test_uia_inspect_smoke() -> None:
    uia = WindowsUIA()
    try:
        res = uia.inspect(monitor="primary", max_depth=4, max_elements=15, interactive_only=False)
        assert res["ok"] is True
        assert isinstance(res["elements"], list)
        assert res["count"] == len(res["elements"])
        assert "uia_sparse" in res
        if res["elements"]:
            el = res["elements"][0]
            assert "rect_normalized" in el
            assert "center" in el and len(el["center"]) == 2
    finally:
        uia.close()
