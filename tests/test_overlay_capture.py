"""Unit and live Win32 tests for OverlayCaptureRegistry, Capture Shield, and thumbnail masking."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes

import mss
import numpy as np
import pytest

from win_computer_use_mcp.media import screenshot as sc_mod
from win_computer_use_mcp.media.screenshot import capture_screenshot, grab_thumbnail, thumbnail_diff
from win_computer_use_mcp.win32._gdi_window import (
    PAINTSTRUCT,
    WM_CLOSE,
    WM_DESTROY,
    WM_PAINT,
    WM_TIMER,
    make_gdi_dlls,
    run_layered_overlay_window,
)
from win_computer_use_mcp.win32.overlay_capture import (
    WDA_EXCLUDEFROMCAPTURE,
    WDA_NONE,
    OverlayCaptureRegistry,
    get_default_exclude_from_capture,
    set_default_exclude_from_capture,
)


def test_registry_default_shareable_and_ref_counted_shield() -> None:
    calls: list[tuple[int, int]] = []
    settles: list[tuple[int, float, int]] = []

    reg = OverlayCaptureRegistry(
        default_exclude=False,
        set_affinity_fn=lambda hwnd, aff: (calls.append((hwnd, aff)), True)[1],
        settle_fn=lambda pre, sec, post: settles.append((pre, sec, post)),
    )

    assert reg.register(101, rects=[(10, 10, 50, 50)]) is True
    assert calls == []
    assert reg.get_visible_rects() == [(10, 10, 50, 50)]

    # Nested shield only flips/settles once and only restores when depth returns to 0.
    h1 = reg.acquire_shield()
    assert calls == [(101, WDA_EXCLUDEFROMCAPTURE)]
    assert settles == [(2, 0.015, 1)]
    assert reg.get_visible_rects() == []

    h2 = reg.acquire_shield()
    assert calls == [(101, WDA_EXCLUDEFROMCAPTURE)]
    assert len(settles) == 1

    h1.release()
    h1.release()  # idempotent
    assert calls == [(101, WDA_EXCLUDEFROMCAPTURE)]

    h2.release()
    assert calls == [(101, WDA_EXCLUDEFROMCAPTURE), (101, WDA_NONE)]
    assert reg.get_visible_rects() == [(10, 10, 50, 50)]


def test_registry_local_only_skips_settle_and_respects_pinned_overrides() -> None:
    calls: list[tuple[int, int]] = []
    settles: list[int] = []

    reg = OverlayCaptureRegistry(
        default_exclude=True,
        set_affinity_fn=lambda hwnd, aff: (calls.append((hwnd, aff)), True)[1],
        settle_fn=lambda _pre, _sec, _post: settles.append(1),
    )
    reg.register(1, rects=[(0, 0, 10, 10)])
    assert calls == [(1, WDA_EXCLUDEFROMCAPTURE)]
    assert reg.get_visible_rects() == []

    # Shielding when everything is already excluded incurs zero DWM settle calls.
    with reg.capture_shield():
        assert settles == []

    # Explicit pinned=False stays shareable even when default flips to True.
    reg.register(2, base_exclude=False, rects=[(20, 20, 40, 40)])
    calls.clear()
    reg.set_default_exclude(False, apply_existing=True)
    assert calls == [(1, WDA_NONE)]
    assert reg.get_visible_rects() == [(0, 0, 10, 10), (20, 20, 40, 40)]

    # Toggling back to Local-only while shielded updates base policy and defers restore.
    calls.clear()
    with reg.capture_shield():
        reg.set_default_exclude(False, apply_existing=True)
        # Should NOT restore WDA_NONE while shield is active!
        assert (1, WDA_NONE) not in calls
    assert (1, WDA_NONE) in calls


def test_registry_registers_excluded_during_active_shield_and_restores_on_exception() -> None:
    calls: list[tuple[int, int]] = []
    reg = OverlayCaptureRegistry(
        default_exclude=False,
        set_affinity_fn=lambda hwnd, aff: (calls.append((hwnd, aff)), True)[1],
        settle_fn=lambda _pre, _sec, _post: None,
    )
    reg.register(10, rects=[(0, 0, 100, 100)])

    with pytest.raises(RuntimeError, match="boom"), reg.capture_shield():
        reg.register(20, rects=[(5, 5, 15, 15)])
        assert (20, WDA_EXCLUDEFROMCAPTURE) in calls
        raise RuntimeError("boom")

    assert (10, WDA_NONE) in calls
    assert (20, WDA_NONE) in calls


def test_registry_concurrent_shield_waits_for_settle() -> None:
    entered_settle = threading.Event()
    allow_finish_settle = threading.Event()
    t2_acquired = threading.Event()

    def _blocking_settle(_pre: int, _sec: float, _post: int) -> None:
        entered_settle.set()
        allow_finish_settle.wait(timeout=2.0)

    reg = OverlayCaptureRegistry(
        default_exclude=False,
        set_affinity_fn=lambda _hwnd, _aff: True,
        settle_fn=_blocking_settle,
    )
    reg.register(1, rects=[(0, 0, 20, 20)])

    h1_box: list[object] = []

    def _t1() -> None:
        h = reg.acquire_shield()
        h1_box.append(h)

    def _t2() -> None:
        entered_settle.wait(timeout=2.0)
        with reg.capture_shield():
            t2_acquired.set()

    th1 = threading.Thread(target=_t1)
    th2 = threading.Thread(target=_t2)
    th1.start()
    th2.start()

    assert entered_settle.wait(timeout=1.0)
    assert t2_acquired.wait(timeout=0.08) is False
    allow_finish_settle.set()
    assert t2_acquired.wait(timeout=1.0) is True
    th1.join(timeout=1.0)
    th2.join(timeout=1.0)
    assert h1_box
    h1_box[0].release()  # type: ignore[union-attr]


def test_thumbnail_diff_ignores_nan_masked_overlay_pixels() -> None:
    a = np.zeros((20, 20), dtype=np.float32)
    b = np.zeros((20, 20), dtype=np.float32)
    # Overlay changes inside masked region -> diff must remain 0.0
    b[0:5, 0:5] = 1.0
    a[0:5, 0:5] = np.nan
    assert thumbnail_diff(a, b) == 0.0

    # Real change outside masked region is still detected
    b[10:15, 10:15] = 1.0
    assert thumbnail_diff(a, b) > 0.0

    # All-masked thumbnails return 0.0 safely
    all_nan = np.full((10, 10), np.nan, dtype=np.float32)
    assert thumbnail_diff(all_nan, all_nan) == 0.0


def test_grab_thumbnail_masks_visible_rects_and_falls_back_to_shield(monkeypatch) -> None:
    class _FakeShot:
        def __init__(self, w: int, h: int) -> None:
            self.width = w
            self.height = h
            self.bgra = np.full((h, w, 4), 128, dtype=np.uint8).tobytes()

    shield_entered: list[int] = []

    class _FakeCtx:
        def __enter__(self) -> None:
            shield_entered.append(1)

        def __exit__(self, *_a: object) -> None:
            pass

    monkeypatch.setattr(sc_mod, "_grab_shot", lambda r: _FakeShot(r["width"], r["height"]))
    monkeypatch.setattr(sc_mod, "capture_shield", lambda **_kw: _FakeCtx())

    # Small overlay -> masked as NaN without engaging shield
    monkeypatch.setattr(sc_mod, "get_visible_overlay_rects", lambda: [(0, 0, 20, 20)])
    thumb = grab_thumbnail({"left": 0, "top": 0, "width": 100, "height": 100}, size=(10, 10))
    assert np.any(np.isnan(thumb))
    assert not np.all(np.isnan(thumb))
    assert shield_entered == []

    # >=85% covered region -> falls back to capture shield and returns unmasked thumbnail
    monkeypatch.setattr(sc_mod, "get_visible_overlay_rects", lambda: [(0, 0, 100, 100)])
    thumb_full = grab_thumbnail({"left": 0, "top": 0, "width": 100, "height": 100}, size=(10, 10))
    assert not np.any(np.isnan(thumb_full))
    assert shield_entered == [1]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows live DWM capture test")
def test_live_capture_shield_hides_shareable_overlay_from_screenshot() -> None:
    prev_default = get_default_exclude_from_capture()
    set_default_exclude_from_capture(False, apply_existing=False)
    hwnd_box: list[int] = []
    ready = threading.Event()
    win_rect = (160, 160, 140, 140)

    def _run_overlay() -> None:
        user32, gdi32, kernel32 = make_gdi_dlls()

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                brush = gdi32.CreateSolidBrush(0x0000FF)  # solid pure red RGB(255,0,0)
                user32.FillRect(hdc, ctypes.byref(wintypes.RECT(0, 0, win_rect[2], win_rect[3])), brush)
                gdi32.DeleteObject(brush)
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg in (WM_TIMER, WM_CLOSE):
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        run_layered_overlay_window(
            user32,
            kernel32,
            class_name=f"WcuShieldLiveTest_{threading.get_ident()}",
            title="WcuShieldLiveTest",
            rect=win_rect,
            wnd_proc=_wnd_proc,
            timer_ms=8000,
            exclude_from_capture=False,
            initial_rects=((win_rect[0], win_rect[1], win_rect[0] + win_rect[2], win_rect[1] + win_rect[3]),),
            on_created=lambda h: (hwnd_box.append(h), True)[1],
            on_ready=ready.set,
        )

    t = threading.Thread(target=_run_overlay, daemon=True)
    t.start()
    try:
        assert ready.wait(timeout=3.0)
        assert hwnd_box
        time.sleep(0.12)
        probe_rect = {"left": 180, "top": 180, "width": 100, "height": 100}

        def _count_pure_red_raw(sct: mss.MSS) -> int:
            shot = sct.grab(probe_rect)
            arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
            return int(np.sum((arr[:, :, 2] > 240) & (arr[:, :, 1] < 15) & (arr[:, :, 0] < 15)))

        with mss.MSS() as sct:
            assert _count_pure_red_raw(sct) > 5000

            # capture_screenshot uses Capture Shield and must see ZERO pure-red overlay pixels.
            mon = sct.monitors[1]
            rx = (probe_rect["left"] - mon["left"]) / float(mon["width"]) * 1000.0
            ry = (probe_rect["top"] - mon["top"]) / float(mon["height"]) * 1000.0
            rw = probe_rect["width"] / float(mon["width"]) * 1000.0
            rh = probe_rect["height"] / float(mon["height"]) * 1000.0
            jpeg_bytes, _meta = capture_screenshot(
                monitor="primary",
                draw_cursor=False,
                max_width=0,
                region=[rx, ry, rw, rh],
            )
            import io

            from PIL import Image

            arr_img = np.asarray(Image.open(io.BytesIO(jpeg_bytes)).convert("RGB"))
            leaked = int(
                np.sum((arr_img[:, :, 0] > 220) & (arr_img[:, :, 1] < 35) & (arr_img[:, :, 2] < 35))
            )
            assert leaked == 0

            # After capture_screenshot returns, raw mss sees the overlay again.
            time.sleep(0.05)
            assert _count_pure_red_raw(sct) > 5000
    finally:
        if hwnd_box:
            user32, _, _ = make_gdi_dlls()
            user32.PostMessageW(wintypes.HWND(hwnd_box[0]), WM_CLOSE, 0, 0)
        t.join(timeout=2.0)
        set_default_exclude_from_capture(prev_default, apply_existing=False)
