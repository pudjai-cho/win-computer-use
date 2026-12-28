"""Regression tests for scroll bug fix, GuidanceQueue, and geometry helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from mcp.server.mcpserver import MCPServer

from win_computer_use_mcp.app import AppContext
from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.guidance_queue import GuidanceClip, GuidanceQueue
from win_computer_use_mcp.state import SessionState, utc_now_iso
from win_computer_use_mcp.tools import input as input_mod
from win_computer_use_mcp.win32.geometry import clamp_rect_to_monitor, rect_to_normalized_box


class _StubObj:
    def start(self) -> bool:
        return True

    def stop(self) -> None:
        pass

    def abort(self) -> None:
        pass

    def active_paths(self) -> list[str]:
        return []


class _FakeCtx:
    def __init__(self, app: AppContext) -> None:
        self.request_context = type("RC", (), {"lifespan_context": app})()


def _make_app(tmp_path: Path) -> AppContext:
    cfg = ComputerUseConfig(
        recordings_dir=tmp_path,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        click_feedback=False,
        session_idle_timeout_sec=0.0,
    )
    stub = _StubObj()
    return AppContext(
        config=cfg,
        state=SessionState(),
        recorder=stub,  # type: ignore[arg-type]
        hotkeys=stub,  # type: ignore[arg-type]
        tts=stub,  # type: ignore[arg-type]
        uia=stub,  # type: ignore[arg-type]
    )


def test_mouse_action_scroll_succeeds_without_name_error(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    mcp = MCPServer("test-input")
    captured_tools: dict[str, Any] = {}
    orig_tool = mcp.tool

    def _capture_tool(*args: Any, **kwargs: Any) -> Any:
        dec = orig_tool(*args, **kwargs)

        def _wrap(fn: Any) -> Any:
            captured_tools[fn.__name__] = fn
            return dec(fn)

        return _wrap

    monkeypatch.setattr(mcp, "tool", _capture_tool)
    input_mod.register_input_tools(mcp)

    thumbs = iter([np.zeros((10, 10), dtype=np.float32), np.ones((10, 10), dtype=np.float32)])
    scroll_calls: list[tuple[int, int]] = []
    slept: list[float] = []

    monkeypatch.setattr(
        input_mod,
        "resolve_capture_rect",
        lambda **_kw: ({}, {"left": 0, "top": 0, "width": 100, "height": 100}, None),
    )
    monkeypatch.setattr(input_mod, "grab_thumbnail", lambda _rect: next(thumbs))
    monkeypatch.setattr(input_mod.time, "sleep", lambda s: slept.append(s))

    from win_computer_use_mcp.tools import _mouse_exec as mouse_exec_mod

    monkeypatch.setattr(
        mouse_exec_mod,
        "_DEFAULT_MOUSE_OPS",
        mouse_exec_mod.MouseOps(
            resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
            normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
            get_cursor_pos=lambda: (50, 50),
            mouse_move=lambda _x, _y: None,
            mouse_click=lambda *_a, **_k: None,
            mouse_drag=lambda *_a, **_k: None,
            mouse_scroll=lambda delta_y=0, delta_x=0: scroll_calls.append((delta_y, delta_x)),
            show_click_pulse=lambda *_a, **_k: True,
        ),
    )

    res = captured_tools["mouse_action"](_FakeCtx(app), action="scroll", scroll_delta=-3)
    payload = json.loads(res.content[0].text)
    assert payload["ok"] is True
    assert payload["action"] == "scroll"
    assert payload["screen_changed"] is True
    assert scroll_calls == [(-3, 0)]
    assert slept == [0.12]


def test_guidance_queue_lifecycle(tmp_path: Path) -> None:
    q = GuidanceQueue(max_recent=2)
    c1 = GuidanceClip(id="c1", kind="audio", path=str(tmp_path / "c1.mp3"), duration_sec=1.0, created_at=utc_now_iso())
    c2 = GuidanceClip(id="c2", kind="audio", path=str(tmp_path / "c2.mp3"), duration_sec=1.0, created_at=utc_now_iso())
    c3 = GuidanceClip(id="c3", kind="video", path=str(tmp_path / "c3.mp4"), duration_sec=2.0, created_at=utc_now_iso())

    q.add(c1)
    q.add(c2)
    q.add(c3)
    assert q.pending_count == 3
    assert [c["id"] for c in q.recent_dicts()] == ["c2", "c3"]

    delivered = q.drain_to_delivered(now=100.0)
    assert [c["id"] for c in delivered] == ["c1", "c2", "c3"]
    assert q.pending_count == 0
    assert q.delivered_count == 3

    popped_by_id = q.pop_delivered_for_cleanup(targets=["c2"], now=101.0)
    assert [c.id for c in popped_by_id] == ["c2"]
    assert q.delivered_count == 2

    assert q.pop_delivered_for_cleanup(min_age_sec=10.0, now=105.0) == []
    popped_aged = q.pop_delivered_for_cleanup(min_age_sec=10.0, now=110.0)
    assert {c.id for c in popped_aged} == {"c1", "c3"}
    assert q.delivered_count == 0
    assert q.recent_dicts() == []


def test_geometry_clamp_and_normalize() -> None:
    mon = {"index": 1, "left": 100, "top": 200, "width": 1000, "height": 500}
    assert clamp_rect_to_monitor({"left": 50, "top": 250, "width": 300, "height": 500}, mon) == {
        "left": 100,
        "top": 250,
        "width": 250,
        "height": 450,
    }
    assert clamp_rect_to_monitor({"left": 2000, "top": 2000, "width": 100, "height": 100}, mon) is None

    box = rect_to_normalized_box(50, 100, 200, 100, mon, origin_x=150, origin_y=200)
    assert box == {
        "rect_normalized": {"x": 100.0, "y": 200.0, "width": 200.0, "height": 200.0},
        "center": [200.0, 300.0],
    }


def test_json_response_is_compact() -> None:
    from win_computer_use_mcp.app import json_response

    out = json_response({"ok": True, "items": [1, 2], "text": "hello"})
    assert "\n" not in out
    assert ": " not in out
    assert out == '{"ok":true,"items":[1,2],"text":"hello"}'


def test_format_maybe_screenshot_uses_smart_settle_when_before_thumb_provided(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from win_computer_use_mcp.tools import _common as common_mod

    app = _make_app(tmp_path)
    poll_calls: list[dict[str, Any]] = []

    def _fake_poll(_app: AppContext, **kwargs: Any) -> tuple[dict[str, Any], None]:
        poll_calls.append(kwargs)
        return ({"ok": True, "status": "changed", "changed": True, "diff_pct": 5.0, "elapsed_sec": 0.1}, None)

    monkeypatch.setattr(common_mod, "poll_for_change", _fake_poll)
    monkeypatch.setattr(common_mod, "capture_screenshot", lambda **_kw: (b"jpeg", {"ok": True}))

    thumb = np.zeros((10, 10), dtype=np.float32)
    res = common_mod.format_maybe_screenshot(
        app,
        {"ok": True},
        screenshot_after=True,
        after_delay_ms=350,
        monitor="active",
        before_thumb=thumb,
        settle_ms=120,
    )
    assert res.content[0].type == "image"
    assert len(poll_calls) == 1
    assert poll_calls[0]["base_thumb"] is thumb
    assert poll_calls[0]["settle_ms"] == 120
    assert poll_calls[0]["timeout_sec"] == 0.35


def test_mouse_drag_settles_on_down_and_up_and_no_double_move(monkeypatch: Any) -> None:
    from win_computer_use_mcp.tools import _common as common_mod
    from win_computer_use_mcp.win32 import mouse as mouse_mod
    from win_computer_use_mcp.win32.send_input import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    events: list[tuple[str, Any]] = []
    monkeypatch.setattr(mouse_mod, "mouse_move", lambda x, y: events.append(("move", (x, y))))
    monkeypatch.setattr(
        mouse_mod,
        "send_inputs",
        lambda inps: events.append(("flags", [i.u.mi.dwFlags for i in inps])),
    )
    monkeypatch.setattr(mouse_mod.time, "sleep", lambda s: events.append(("sleep", s)))

    mouse_mod.mouse_drag(10, 20, 110, 120, duration_ms=48)
    down_idx = next(i for i, e in enumerate(events) if e == ("flags", [MOUSEEVENTF_LEFTDOWN]))
    up_idx = next(i for i, e in enumerate(events) if e == ("flags", [MOUSEEVENTF_LEFTUP]))
    # Must settle after initial move, after LEFTDOWN (before first drag move), and before LEFTUP.
    assert events[down_idx - 1][0] == "sleep"
    assert events[down_idx + 1][0] == "sleep"
    assert events[down_idx + 1][1] >= 0.03
    assert events[up_idx - 1][0] == "sleep"
    assert events[up_idx - 1][1] >= 0.02

    moves: list[tuple[int, int]] = []
    drags: list[tuple[int, int, int, int]] = []
    ops = common_mod.MouseOps(
        resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
        normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
        get_cursor_pos=lambda: (0, 0),
        mouse_move=lambda x, y: moves.append((x, y)),
        mouse_click=lambda *_a, **_k: None,
        mouse_drag=lambda x1, y1, x2, y2, **_k: drags.append((x1, y1, x2, y2)),
        mouse_scroll=lambda *_a, **_k: None,
        show_click_pulse=lambda *_a, **_k: True,
    )
    common_mod.execute_mouse_op("drag", x=10, y=20, x2=100, y2=200, ops=ops)
    assert moves == []
    assert drags == [(10, 20, 100, 200)]


def test_mouse_click_dwell_and_emergency_release(monkeypatch: Any) -> None:
    from win_computer_use_mcp.win32 import input_state as input_state_mod
    from win_computer_use_mcp.win32 import mouse as mouse_mod
    from win_computer_use_mcp.win32.send_input import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    events: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        mouse_mod,
        "send_inputs",
        lambda inps: events.append(("flags", [i.u.mi.dwFlags for i in inps])),
    )
    input_state_mod.clear_held_inputs()
    try:
        # Normal click splits DOWN / sleep(CLICK_HOLD_SEC) / UP and leaves nothing held.
        slept: list[float] = []
        monkeypatch.setattr(mouse_mod.time, "sleep", lambda s: (slept.append(s), events.append(("sleep", s))))
        mouse_mod.mouse_click("left", clicks=1)
        assert events == [
            ("flags", [MOUSEEVENTF_LEFTDOWN]),
            ("sleep", mouse_mod.CLICK_HOLD_SEC),
            ("flags", [MOUSEEVENTF_LEFTUP]),
        ]
        assert input_state_mod.held_inputs_snapshot() == ([], [])

        # Emergency release during hold prevents duplicate UP in finally.
        events.clear()
        emergency_batches: list[list[Any]] = []

        def _sleep_and_release(_s: float) -> None:
            input_state_mod.release_all_held_inputs(send_fn=emergency_batches.append)

        monkeypatch.setattr(mouse_mod.time, "sleep", _sleep_and_release)
        mouse_mod.mouse_click("left", clicks=1)
        assert events == [("flags", [MOUSEEVENTF_LEFTDOWN])]
        assert len(emergency_batches) == 1
        assert emergency_batches[0][0].u.mi.dwFlags == MOUSEEVENTF_LEFTUP

        # hold_sec=0 sends DOWN and UP in one batch.
        events.clear()
        mouse_mod.mouse_click("left", clicks=1, hold_sec=0.0)
        assert events == [("flags", [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP])]
    finally:
        input_state_mod.clear_held_inputs()


def test_execute_mouse_op_click_move_settle(monkeypatch: Any) -> None:
    from win_computer_use_mcp.tools import _mouse_exec as mouse_exec_mod

    slept: list[float] = []
    monkeypatch.setattr(mouse_exec_mod.time, "sleep", lambda s: slept.append(s))

    ops_moved = mouse_exec_mod.MouseOps(
        resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
        normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
        get_cursor_pos=lambda: (0, 0),
        mouse_move=lambda _x, _y: None,
        mouse_click=lambda *_a, **_k: None,
        mouse_drag=lambda *_a, **_k: None,
        mouse_scroll=lambda *_a, **_k: None,
        show_click_pulse=lambda *_a, **_k: True,
    )
    mouse_exec_mod.execute_mouse_op("click", x=100, y=200, ops=ops_moved)
    assert slept == [mouse_exec_mod.CLICK_MOVE_SETTLE_SEC]

    # When cursor is already at target pixel, skip move-settle sleep.
    slept.clear()
    ops_same = mouse_exec_mod.MouseOps(
        resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
        normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
        get_cursor_pos=lambda: (100, 200),
        mouse_move=lambda _x, _y: None,
        mouse_click=lambda *_a, **_k: None,
        mouse_drag=lambda *_a, **_k: None,
        mouse_scroll=lambda *_a, **_k: None,
        show_click_pulse=lambda *_a, **_k: True,
    )
    mouse_exec_mod.execute_mouse_op("click", x=100, y=200, ops=ops_same)
    assert slept == []


def test_input_tools_grid_deferred_diff_and_empty_paste(tmp_path: Path, monkeypatch: Any) -> None:
    from win_computer_use_mcp.tools import _common as common_mod
    from win_computer_use_mcp.tools import _mouse_exec as mouse_exec_mod

    app = _make_app(tmp_path)
    mcp = MCPServer("test-input-extra")
    tools: dict[str, Any] = {}
    orig_tool = mcp.tool

    def _capture_tool(*args: Any, **kwargs: Any) -> Any:
        dec = orig_tool(*args, **kwargs)

        def _wrap(fn: Any) -> Any:
            tools[fn.__name__] = fn
            return dec(fn)

        return _wrap

    monkeypatch.setattr(mcp, "tool", _capture_tool)
    input_mod.register_input_tools(mcp)

    shot_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        common_mod,
        "capture_screenshot",
        lambda **kw: (shot_calls.append(kw), (b"jpeg", {"ok": True, "grid": kw.get("grid", False)}))[1],
    )
    monkeypatch.setattr(
        input_mod,
        "resolve_capture_rect",
        lambda **_kw: ({}, {"left": 0, "top": 0, "width": 100, "height": 100}, None),
    )
    monkeypatch.setattr(input_mod, "grab_thumbnail", lambda _rect: np.zeros((10, 10), dtype=np.float32))
    monkeypatch.setattr(
        mouse_exec_mod,
        "_DEFAULT_MOUSE_OPS",
        mouse_exec_mod.MouseOps(
            resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
            normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
            get_cursor_pos=lambda: (100, 100),
            mouse_move=lambda _x, _y: None,
            mouse_click=lambda *_a, **_k: None,
            mouse_drag=lambda *_a, **_k: None,
            mouse_scroll=lambda *_a, **_k: None,
            show_click_pulse=lambda *_a, **_k: True,
        ),
    )

    poll_calls: list[dict[str, Any]] = []

    def _fake_poll(_app: AppContext, **kw: Any) -> tuple[dict[str, Any], None]:
        poll_calls.append(kw)
        return ({"ok": True, "status": "changed", "changed": True, "diff_pct": 14.2, "elapsed_sec": 0.1}, None)

    monkeypatch.setattr(common_mod, "poll_for_change", _fake_poll)
    monkeypatch.setattr(input_mod, "poll_for_change", _fake_poll)

    # 1) mouse_action with detect_change=True + screenshot_after=True + grid=True reuses poll_for_change once
    res = tools["mouse_action"](
        _FakeCtx(app),
        action="click",
        x=100,
        y=100,
        detect_change=True,
        screenshot_after=True,
        grid=True,
    )
    payload = json.loads(res.content[1].text)
    assert payload["ok"] is True
    assert payload["screen_changed"] is True
    assert payload["diff_pct"] == 14.2
    assert len(poll_calls) == 1
    assert shot_calls[-1]["grid"] is True

    # 2) mouse_action click with detect_change=True and screenshot_after=False uses poll_for_change
    poll_calls.clear()
    res_no_shot = tools["mouse_action"](
        _FakeCtx(app),
        action="click",
        x=100,
        y=100,
        detect_change=True,
        screenshot_after=False,
    )
    payload_no_shot = json.loads(res_no_shot.content[0].text)
    assert payload_no_shot["screen_changed"] is True
    assert payload_no_shot["diff_pct"] == 14.2
    assert len(poll_calls) == 1

    # 3) keyboard_action and window_action forward grid=True
    monkeypatch.setattr(input_mod, "get_foreground_hwnd", lambda: 0)
    monkeypatch.setattr(input_mod, "keyboard_press", lambda *_a, **_k: 1)
    monkeypatch.setattr(
        input_mod,
        "window_op",
        lambda **_kw: {"ok": True, "window": {"hwnd": 321, "title": "App"}},
    )
    tools["keyboard_action"](_FakeCtx(app), action="press", keys="enter", screenshot_after=True, grid=True)
    assert shot_calls[-1]["grid"] is True
    tools["window_action"](_FakeCtx(app), action="focus", process="app.exe", screenshot_after=True, grid=True)
    assert shot_calls[-1]["grid"] is True

    # 4) clipboard_action(action="paste", text="") sends ctrl+v without calling paste_text
    hotkeys: list[str] = []
    paste_calls: list[str] = []
    monkeypatch.setattr(input_mod, "keyboard_hotkey", lambda k: hotkeys.append(k))
    monkeypatch.setattr(
        input_mod,
        "paste_text",
        lambda t: (paste_calls.append(t), {"ok": True})[1],
    )
    empty_paste = json.loads(tools["clipboard_action"](_FakeCtx(app), action="paste", text=""))
    assert empty_paste == {
        "ok": True,
        "action": "paste",
        "from_clipboard": True,
        "pending_guidance": [],
    }
    assert hotkeys == ["ctrl+v"]
    assert paste_calls == []
