"""Tests for curved path sampling, mouse_path execution, mouse_action, and action_sequence."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
import pytest

from win_computer_use_mcp.app import AppContext
from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.state import SessionState
from win_computer_use_mcp.tools import _common as common_mod
from win_computer_use_mcp.tools import _mouse_exec as mouse_exec_mod
from win_computer_use_mcp.tools import input as input_mod
from win_computer_use_mcp.tools import sequence as seq_mod
from win_computer_use_mcp.tools.sequence import ActionStep, execute_action_sequence, validate_steps
from win_computer_use_mcp.win32 import mouse as mouse_mod
from win_computer_use_mcp.win32.curves import (
    finalize_pixel_path,
    sample_arc,
    sample_bezier,
    sample_polyline,
    sample_spline,
)
from win_computer_use_mcp.win32.send_input import (
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
)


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
        recordings_dir=tmp_path / "recordings",
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        click_feedback=False,
        beeps_enabled=False,
        session_idle_timeout_sec=0.0,
    )
    cfg.recordings_dir.mkdir(parents=True, exist_ok=True)
    stub = _StubObj()
    return AppContext(
        config=cfg,
        state=SessionState(),
        recorder=stub,  # type: ignore[arg-type]
        hotkeys=stub,  # type: ignore[arg-type]
        tts=stub,  # type: ignore[arg-type]
        uia=stub,  # type: ignore[arg-type]
    )


def _min_dist_to_path(target: tuple[float, float], path: list[tuple[float, float]]) -> float:
    return min(math.hypot(px - target[0], py - target[1]) for px, py in path)


def test_sample_polyline_open_closed_and_preserves_corners() -> None:
    pts = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0)]
    open_path = sample_polyline(pts, closed=False, steps=21)
    assert open_path[0] == (0.0, 0.0)
    assert open_path[-1] == (100.0, 100.0)
    assert (100.0, 0.0) in open_path

    closed_path = sample_polyline(pts, closed=True, steps=31)
    assert closed_path[0] == (0.0, 0.0)
    assert closed_path[-1] == (0.0, 0.0)
    assert (100.0, 0.0) in closed_path
    assert (100.0, 100.0) in closed_path


def test_sample_spline_open_closed_duplicates_and_two_points() -> None:
    pts = [(0.0, 0.0), (50.0, 80.0), (120.0, 10.0), (200.0, 90.0)]
    open_spline = sample_spline(pts, closed=False, steps=60)
    assert open_spline[0] == pts[0]
    assert open_spline[-1] == pts[-1]
    for wp in pts:
        assert _min_dist_to_path(wp, open_spline) < 1e-6

    closed_spline = sample_spline(pts, closed=True, steps=80)
    assert closed_spline[0] == pts[0]
    assert closed_spline[-1] == pts[0]
    for wp in pts:
        assert _min_dist_to_path(wp, closed_spline) < 1e-6

    # Consecutive duplicates must not cause ZeroDivisionError / NaN.
    dup_pts = [(0.0, 0.0), (0.0, 0.0), (60.0, 40.0), (60.0, 40.0), (120.0, 0.0)]
    dup_spline = sample_spline(dup_pts, closed=False, steps=30)
    assert dup_spline[0] == (0.0, 0.0)
    assert dup_spline[-1] == (120.0, 0.0)
    assert all(math.isfinite(x) and math.isfinite(y) for x, y in dup_spline)

    # 2-point fallback behaves like polyline.
    two_pt = sample_spline([(0.0, 0.0), (100.0, 50.0)], closed=False, steps=11)
    assert two_pt[0] == (0.0, 0.0)
    assert two_pt[-1] == (100.0, 50.0)
    assert len(two_pt) == 11


def test_sample_bezier_quadratic_cubic_and_closed() -> None:
    # Quadratic B(0.5) = 0.25*P0 + 0.5*P1 + 0.25*P2 = (50, 50)
    quad = sample_bezier([(0.0, 0.0), (50.0, 100.0), (100.0, 0.0)], steps=41)
    assert quad[0] == (0.0, 0.0)
    assert quad[-1] == (100.0, 0.0)
    assert _min_dist_to_path((50.0, 50.0), quad) < 0.5

    # Symmetric cubic B(0.5) = (1/8)*P0 + (3/8)*P1 + (3/8)*P2 + (1/8)*P3 = (50, 75)
    cubic = sample_bezier([(0.0, 0.0), (0.0, 100.0), (100.0, 100.0), (100.0, 0.0)], steps=51)
    assert cubic[0] == (0.0, 0.0)
    assert cubic[-1] == (100.0, 0.0)
    assert _min_dist_to_path((50.0, 75.0), cubic) < 0.5

    closed = sample_bezier([(0.0, 0.0), (50.0, 100.0), (100.0, 0.0)], closed=True, steps=41)
    assert closed[0] == (0.0, 0.0)
    assert closed[-1] == (0.0, 0.0)


def test_sample_arc_circle_cw_ccw_and_ellipse() -> None:
    circle = sample_arc(100.0, 100.0, 50.0, 50.0, start_angle_deg=0.0, end_angle_deg=360.0, steps=48)
    assert math.hypot(circle[0][0] - 150.0, circle[0][1] - 100.0) < 1e-6
    assert math.hypot(circle[-1][0] - 150.0, circle[-1][1] - 100.0) < 1e-6
    for x, y in circle:
        assert abs(math.hypot(x - 100.0, y - 100.0) - 50.0) < 0.5

    # Screen coordinates: 0° = right (+X), 90° = down (+Y) -> positive sweep is CW.
    cw = sample_arc(0.0, 0.0, 50.0, 50.0, start_angle_deg=0.0, end_angle_deg=90.0, steps=20)
    assert abs(cw[0][0] - 50.0) < 1e-6 and abs(cw[0][1]) < 1e-6
    assert abs(cw[-1][0]) < 1e-6 and abs(cw[-1][1] - 50.0) < 1e-6
    assert all(x >= -1e-6 and y >= -1e-6 for x, y in cw)

    # Negative sweep goes CCW (0° -> -90° = up, -Y).
    ccw = sample_arc(0.0, 0.0, 50.0, 50.0, start_angle_deg=0.0, end_angle_deg=-90.0, steps=20)
    assert abs(ccw[-1][0]) < 1e-6 and abs(ccw[-1][1] + 50.0) < 1e-6
    assert all(x >= -1e-6 and y <= 1e-6 for x, y in ccw)

    ellipse = sample_arc(100.0, 200.0, 80.0, 40.0, start_angle_deg=0.0, end_angle_deg=360.0, steps=40)
    xs = [p[0] for p in ellipse]
    ys = [p[1] for p in ellipse]
    assert abs((max(xs) - min(xs)) - 160.0) < 1.5
    assert abs((max(ys) - min(ys)) - 80.0) < 1.5


def test_finalize_pixel_path_rounds_clamps_and_dedups() -> None:
    samples = [(-10.2, 5.4), (-10.1, 5.2), (10.4, 10.6), (10.2, 10.8), (999.0, 50.0)]
    out = finalize_pixel_path(samples, bounds=(0, 0, 100, 100))
    assert out == [(0, 5), (10, 11), (100, 50)]


@pytest.mark.parametrize(
    ("button", "down_flag", "up_flag"),
    [
        ("left", MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        ("right", MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        ("middle", MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    ],
)
def test_mouse_path_press_settle_move_release_order(
    monkeypatch: Any,
    button: str,
    down_flag: int,
    up_flag: int,
) -> None:
    events: list[tuple[str, Any]] = []
    monkeypatch.setattr(mouse_mod, "mouse_move", lambda x, y: events.append(("move", (x, y))))
    monkeypatch.setattr(
        mouse_mod,
        "send_inputs",
        lambda inps: events.append(("flags", [i.u.mi.dwFlags for i in inps])),
    )
    monkeypatch.setattr(mouse_mod.time, "sleep", lambda s: events.append(("sleep", s)))

    res = mouse_mod.mouse_path([(10, 10), (20, 20), (30, 30)], press_button=button, duration_ms=0)
    assert res == {"points_sent": 3, "total_points": 3, "interrupted": False}
    down_idx = events.index(("flags", [down_flag]))
    up_idx = events.index(("flags", [up_flag]))
    assert events[0] == ("move", (10, 10))
    assert events[down_idx - 1][0] == "sleep"
    assert events[down_idx + 1][0] == "sleep"
    assert events[up_idx - 1][0] == "sleep"
    assert down_idx < events.index(("move", (20, 20))) < events.index(("move", (30, 30))) < up_idx


def test_mouse_path_no_button_and_should_stop_releases_button(monkeypatch: Any) -> None:
    events: list[tuple[str, Any]] = []
    monkeypatch.setattr(mouse_mod, "mouse_move", lambda x, y: events.append(("move", (x, y))))
    monkeypatch.setattr(
        mouse_mod,
        "send_inputs",
        lambda inps: events.append(("flags", [i.u.mi.dwFlags for i in inps])),
    )
    monkeypatch.setattr(mouse_mod.time, "sleep", lambda s: events.append(("sleep", s)))

    res = mouse_mod.mouse_path([(1, 1), (2, 2), (3, 3)], press_button=None, duration_ms=0)
    assert res == {"points_sent": 3, "total_points": 3, "interrupted": False}
    assert all(e[0] != "flags" for e in events)

    events.clear()
    checks = 0

    def _stop_after_one() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 2

    res = mouse_mod.mouse_path(
        [(0, 0), (10, 0), (20, 0), (30, 0)],
        press_button="left",
        duration_ms=0,
        modifiers=["shift"],
        should_stop=_stop_after_one,
    )
    assert res == {"points_sent": 2, "total_points": 4, "interrupted": True}
    # Button UP must still be sent before returning.
    flag_events = [e[1] for e in events if e[0] == "flags"]
    assert [MOUSEEVENTF_LEFTDOWN] in flag_events
    assert [MOUSEEVENTF_LEFTUP] in flag_events


def test_execute_mouse_op_drag_path_arc_circle_ellipse_and_no_center_jump() -> None:
    mon_16_9 = {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
    moves: list[tuple[int, int]] = []
    paths: list[tuple[list[tuple[int, int]], dict[str, Any]]] = []

    def _norm(x: float, y: float, mon: dict[str, Any]) -> tuple[int, int]:
        return (
            mon["left"] + round((x / 1000.0) * (mon["width"] - 1)),
            mon["top"] + round((y / 1000.0) * (mon["height"] - 1)),
        )

    ops = common_mod.MouseOps(
        resolve_monitor=lambda _m: mon_16_9,
        normalized_to_screen=_norm,
        get_cursor_pos=lambda: (0, 0),
        mouse_move=lambda x, y: moves.append((x, y)),
        mouse_click=lambda *_a, **_k: None,
        mouse_drag=lambda *_a, **_k: None,
        mouse_path=lambda pts, **kw: (
            paths.append((list(pts), kw)),
            {"points_sent": len(pts), "total_points": len(pts), "interrupted": False},
        )[1],
        mouse_scroll=lambda *_a, **_k: None,
        show_click_pulse=lambda *_a, **_k: True,
    )

    # Visual circle on 1920x1080: radius_y=None scales by min(w,h)-1 = 1079.
    fields, _mon, err = common_mod.execute_mouse_op(
        "drag_path",
        curve="arc",
        x=500,
        y=500,
        radius=100,
        steps=64,
        button="right",
        ops=ops,
    )
    assert err is None
    assert moves == []  # Must NOT jump to arc center first.
    pts, kw = paths[-1]
    assert kw["press_button"] == "right"
    assert kw["duration_ms"] == 400
    assert fields["button"] == "right"
    assert fields["center_screen_pos"] == {"x": 960, "y": 540}
    rx = (max(p[0] for p in pts) - min(p[0] for p in pts)) / 2.0
    ry = (max(p[1] for p in pts) - min(p[1] for p in pts)) / 2.0
    assert abs(rx - ry) <= 1.5
    assert abs(rx - 107.9) <= 2.0

    # Explicit ellipse with radius_y.
    fields, _mon, err = common_mod.execute_mouse_op(
        "drag_path",
        curve="arc",
        x=500,
        y=500,
        radius=200,
        radius_y=100,
        steps=64,
        ops=ops,
    )
    assert err is None
    pts, kw = paths[-1]
    rx = (max(p[0] for p in pts) - min(p[0] for p in pts)) / 2.0
    ry = (max(p[1] for p in pts) - min(p[1] for p in pts)) / 2.0
    assert abs(rx - 383.8) <= 2.5
    assert abs(ry - 107.9) <= 2.0

    # Validation errors.
    _, _, err = common_mod.execute_mouse_op("drag_path", curve="spline", points=[[100, 100]], ops=ops)
    assert err is not None
    _, _, err = common_mod.execute_mouse_op("drag_path", curve="arc", x=500, y=500, radius=0, ops=ops)
    assert err is not None
    _, _, err = common_mod.execute_mouse_op("drag_path", curve="arc", x=500, y=500, radius=50, start_angle=90, end_angle=90, ops=ops)
    assert err is not None


def test_mouse_action_tool_drag_path(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    mcp = MCPServer("test-curves")
    captured: dict[str, Any] = {}
    orig_tool = mcp.tool

    def _wrap_tool(*args: Any, **kwargs: Any) -> Any:
        dec = orig_tool(*args, **kwargs)

        def _wrap(fn: Any) -> Any:
            captured[fn.__name__] = fn
            return dec(fn)

        return _wrap

    monkeypatch.setattr(mcp, "tool", _wrap_tool)
    input_mod.register_input_tools(mcp)

    seen: list[tuple[list[tuple[int, int]], dict[str, Any]]] = []
    monkeypatch.setattr(
        mouse_exec_mod,
        "_DEFAULT_MOUSE_OPS",
        mouse_exec_mod.MouseOps(
            resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
            normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
            get_cursor_pos=lambda: (0, 0),
            mouse_move=lambda _x, _y: None,
            mouse_click=lambda *_a, **_k: None,
            mouse_drag=lambda *_a, **_k: None,
            mouse_path=lambda pts, **kw: (
                seen.append((list(pts), kw)),
                {"points_sent": len(pts), "total_points": len(pts), "interrupted": False},
            )[1],
            mouse_scroll=lambda *_a, **_k: None,
            show_click_pulse=lambda *_a, **_k: True,
        ),
    )

    res = captured["mouse_action"](
        _FakeCtx(app),
        action="drag_path",
        curve="bezier",
        points=[[100, 500], [300, 100], [700, 900], [900, 500]],
        duration_ms=250,
    )
    payload = json.loads(res.content[0].text)
    assert payload["ok"] is True
    assert payload["curve"] == "bezier"
    assert payload["button"] == "left"
    assert payload["points_sent"] == len(seen[0][0])
    assert seen[0][1]["press_button"] == "left"
    assert seen[0][1]["duration_ms"] == 250


def test_action_sequence_curves_validation_and_guide_only(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    recorded: list[tuple[str, Any]] = []

    monkeypatch.setattr(
        seq_mod,
        "resolve_monitor",
        lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
    )
    monkeypatch.setattr(seq_mod, "normalized_to_screen", lambda x, y, _mon: (int(x), int(y)))
    monkeypatch.setattr(
        seq_mod,
        "mouse_path",
        lambda pts, press_button=None, duration_ms=400, modifiers=None, should_stop=None: (
            recorded.append(("mouse_path", (len(pts), press_button, duration_ms))),
            {"points_sent": len(pts), "total_points": len(pts), "interrupted": False},
        )[1],
    )

    steps = [
        ActionStep(op="move_path", curve="polyline", points=[[100, 100], [200, 200]]),
        ActionStep(op="drag_path", curve="spline", points=[[200, 200], [300, 100], [400, 250]], closed=True),
        ActionStep(op="drag_path", curve="arc", x=500, y=500, radius=120, start_angle=0, end_angle=180),
    ]
    assert validate_steps(steps) is None
    res = execute_action_sequence(app, steps, default_delay_ms=0)
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["completed_count"] == 3
    assert recorded[0][1][1] is None
    assert recorded[1][1][1] == "left"
    assert recorded[2][1][1] == "left"

    # Bad path steps are rejected up front.
    for bad in (
        [ActionStep(op="drag_path", curve="spline", points=[[100, 100]])],
        [ActionStep(op="drag_path", curve="arc", x=500, y=500)],
        [ActionStep(op="move_path", curve="bezier")],
        [ActionStep(op="drag_path", curve="polyline", points=[[100, 100], [200, 200]], steps=1)],
    ):
        assert validate_steps(bad) is not None

    # Guide-only mode blocks drag_path and move_path.
    app.state.activate_session(guide_only=True)
    res_go = execute_action_sequence(app, [steps[0]], default_delay_ms=0)
    data_go = json.loads(res_go.content[0].text)
    assert data_go["blocked"] is True
    assert data_go["reason"] == "guide_only_mode"


def test_spline_single_point_raises_and_path_spec_exec() -> None:
    with pytest.raises(ValueError, match="at least 2 points"):
        sample_spline([(0.0, 0.0)])

    seen: list[list[tuple[int, int]]] = []
    ops = mouse_exec_mod.MouseOps(
        resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
        normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
        get_cursor_pos=lambda: (0, 0),
        mouse_move=lambda _x, _y: None,
        mouse_click=lambda *_a, **_k: None,
        mouse_drag=lambda *_a, **_k: None,
        mouse_path=lambda pts, **_kw: (
            seen.append(list(pts)),
            {"points_sent": len(pts), "total_points": len(pts), "interrupted": False},
        )[1],
        mouse_scroll=lambda *_a, **_k: None,
        show_click_pulse=lambda *_a, **_k: True,
    )
    spec = common_mod.PathSpec(curve="polyline", points=[[10, 20], [50, 60]], steps=5)
    fields, _mon, err = common_mod.execute_mouse_op("drag_path", path=spec, ops=ops)
    assert err is None
    assert fields["curve"] == "polyline"
    assert len(seen) == 1
    assert seen[0][0] == (10, 20)
    assert seen[0][-1] == (50, 60)
