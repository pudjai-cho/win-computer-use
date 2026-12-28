"""Mouse operation execution, injectable primitives, and curved-path validation/sampling."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ..win32 import (
    CLICK_MOVE_SETTLE_SEC,
    CURVE_TYPES,
    MAX_CONTROL_POINTS,
    SendInputError,
    finalize_pixel_path,
    get_cursor_pos,
    get_root_window_at_point,
    get_window_process_name,
    get_window_title,
    is_window_uipi_blocked,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_path,
    mouse_scroll,
    normalized_to_screen,
    resolve_monitor,
    sample_arc,
    sample_bezier,
    sample_polyline,
    sample_spline,
    show_click_pulse,
)


@dataclass(frozen=True)
class PathSpec:
    """Grouped parameters describing a curved or multi-point mouse path."""

    points: Sequence[Sequence[float]] | None = None
    curve: str = "spline"
    closed: bool = False
    radius: float | None = None
    radius_y: float | None = None
    start_angle: float = 0.0
    end_angle: float = 360.0
    steps: int | None = None


def default_check_point_uipi(px: int, py: int) -> dict[str, Any] | None:
    """Return UIPI error metadata if the top-level window at `(px, py)` is elevated."""
    hwnd = int(get_root_window_at_point(px, py) or 0)
    if hwnd and is_window_uipi_blocked(hwnd):
        title = get_window_title(hwnd)
        proc = get_window_process_name(hwnd)
        label = title or proc or f"hwnd={hwnd}"
        return {
            "reason": "elevated_window_uipi",
            "uipi_blocked": True,
            "hwnd": hwnd,
            "title": title,
            "process_name": proc,
            "error": (
                f"Target window {label!r} is running elevated (Administrator); "
                "Windows UIPI blocks input from this non-elevated MCP server."
            ),
        }
    return None


@dataclass(frozen=True)
class MouseOps:
    """Injectable mouse primitives so tests can monkeypatch callers cleanly."""

    resolve_monitor: Callable[[str], dict[str, Any]] = resolve_monitor
    normalized_to_screen: Callable[[float, float, dict[str, Any]], tuple[int, int]] = normalized_to_screen
    get_cursor_pos: Callable[[], tuple[int, int]] = get_cursor_pos
    mouse_move: Callable[[int, int], Any] = mouse_move
    mouse_click: Callable[..., Any] = mouse_click
    mouse_drag: Callable[..., Any] = mouse_drag
    mouse_path: Callable[..., Any] = mouse_path
    mouse_scroll: Callable[..., Any] = mouse_scroll
    show_click_pulse: Callable[..., Any] = show_click_pulse
    check_point_uipi: Callable[[int, int], dict[str, Any] | None] | None = None


_DEFAULT_MOUSE_OPS = MouseOps(check_point_uipi=default_check_point_uipi)
_CLICK_SPEC: dict[str, tuple[str, int, str]] = {
    "click": ("left", 1, "left"),
    "double_click": ("left", 2, "left"),
    "right_click": ("right", 1, "right"),
    "middle_click": ("middle", 1, "middle"),
}
_VALID_BUTTONS = frozenset({"left", "right", "middle"})


def _is_finite_num(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def validate_path_params(
    *,
    path: PathSpec | None = None,
    curve: str = "spline",
    points: Sequence[Sequence[float]] | None = None,
    x: float | None = None,
    y: float | None = None,
    radius: float | None = None,
    radius_y: float | None = None,
    start_angle: float = 0.0,
    end_angle: float = 360.0,
    steps: int | None = None,
    button: str = "left",
    duration_ms: int | None = None,
) -> str | None:
    """Validate curved path parameters for `drag_path` / `move_path`."""
    spec = path if path is not None else PathSpec(
        points=points,
        curve=curve,
        radius=radius,
        radius_y=radius_y,
        start_angle=start_angle,
        end_angle=end_angle,
        steps=steps,
    )
    curve_norm = (spec.curve or "").strip().lower()
    if curve_norm not in CURVE_TYPES:
        return f"curve must be one of {sorted(CURVE_TYPES)} (got {spec.curve!r})"
    if (button or "").strip().lower() not in _VALID_BUTTONS:
        return f"button must be 'left', 'right', or 'middle' (got {button!r})"
    if spec.steps is not None and (
        not isinstance(spec.steps, int) or isinstance(spec.steps, bool) or spec.steps < 2
    ):
        return "steps must be an integer >= 2"
    if duration_ms is not None and (not _is_finite_num(duration_ms) or float(duration_ms) < 0):
        return "duration_ms must be >= 0"

    if curve_norm == "arc":
        if not (_is_finite_num(x) and _is_finite_num(y)):
            return "x and y center coordinates are required for arc"
        if spec.radius is None or not _is_finite_num(spec.radius) or float(spec.radius) <= 0:
            return "radius must be a positive number for arc"
        if spec.radius_y is not None and (
            not _is_finite_num(spec.radius_y) or float(spec.radius_y) <= 0
        ):
            return "radius_y must be a positive number for arc"
        if not (_is_finite_num(spec.start_angle) and _is_finite_num(spec.end_angle)):
            return "start_angle and end_angle must be finite numbers"
        if abs(float(spec.end_angle) - float(spec.start_angle)) < 1e-6:
            return "end_angle must differ from start_angle for arc"
        return None

    if spec.points is None or len(spec.points) < 2:
        return f"{curve_norm} requires at least 2 points"
    if len(spec.points) > MAX_CONTROL_POINTS:
        return f"points must contain at most {MAX_CONTROL_POINTS} points (got {len(spec.points)})"
    for idx, pt in enumerate(spec.points):
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            return f"points[{idx}] must be a [x, y] pair"
        if not (_is_finite_num(pt[0]) and _is_finite_num(pt[1])):
            return f"points[{idx}] coordinates must be finite numbers"
    return None


def _build_pixel_path(
    m: MouseOps,
    mon: dict[str, Any],
    spec: PathSpec,
    *,
    x: float | None,
    y: float | None,
) -> tuple[list[tuple[int, int]], tuple[int, int] | None]:
    """Convert normalized curve parameters into clamped integer pixel waypoints."""
    ml = int(mon["left"])
    mt = int(mon["top"])
    mw = max(1, int(mon["width"]))
    mh = max(1, int(mon["height"]))
    bounds = (ml, mt, ml + mw - 1, mt + mh - 1)
    curve_norm = spec.curve.strip().lower()
    center_px: tuple[int, int] | None = None

    if curve_norm == "arc":
        if x is None or y is None or spec.radius is None:
            raise ValueError("arc requires center (x, y) and positive radius")
        cx, cy = m.normalized_to_screen(x, y, mon)
        center_px = (cx, cy)
        if spec.radius_y is None:
            scale = max(1, min(mw, mh) - 1)
            rx_px = ry_px = (float(spec.radius) / 1000.0) * scale
        else:
            rx_px = (float(spec.radius) / 1000.0) * max(1, mw - 1)
            ry_px = (float(spec.radius_y) / 1000.0) * max(1, mh - 1)
        samples = sample_arc(
            cx,
            cy,
            rx_px,
            ry_px,
            start_angle_deg=float(spec.start_angle),
            end_angle_deg=float(spec.end_angle),
            steps=spec.steps,
        )
    else:
        if spec.points is None:
            raise ValueError(f"{curve_norm} requires at least 2 points")
        ctrl = [m.normalized_to_screen(float(px), float(py), mon) for px, py in spec.points]
        if curve_norm == "polyline":
            samples = sample_polyline(ctrl, closed=spec.closed, steps=spec.steps)
        elif curve_norm == "bezier":
            samples = sample_bezier(ctrl, closed=spec.closed, steps=spec.steps)
        else:
            samples = sample_spline(ctrl, closed=spec.closed, steps=spec.steps)

    return finalize_pixel_path(samples, bounds=bounds), center_px


def _apply_uipi_fields(fields: dict[str, Any], info: dict[str, Any]) -> str:
    for key in ("reason", "uipi_blocked", "hwnd", "title", "process_name"):
        if key in info:
            fields[key] = info[key]
    return str(info.get("error", "Target window is blocked by Windows UIPI"))


def _apply_send_input_error(fields: dict[str, Any], exc: SendInputError) -> str:
    fields["reason"] = "elevated_window_uipi" if exc.uipi_blocked else "send_input_failed"
    fields["uipi_blocked"] = exc.uipi_blocked
    fields["winerror"] = exc.winerror
    return str(exc)


def move_and_settle(
    m: MouseOps,
    px: int,
    py: int,
    *,
    settle_sec: float = CLICK_MOVE_SETTLE_SEC,
) -> bool:
    """Move cursor to `(px, py)` and sleep briefly when it moved so hover handlers settle."""
    cur_x, cur_y = m.get_cursor_pos()
    m.mouse_move(px, py)
    if (cur_x, cur_y) != (px, py) and settle_sec > 0:
        time.sleep(settle_sec)
        return True
    return False


def execute_mouse_op(
    action: str,
    *,
    x: float | None = None,
    y: float | None = None,
    x2: float | None = None,
    y2: float | None = None,
    path: PathSpec | None = None,
    points: Sequence[Sequence[float]] | None = None,
    curve: str = "spline",
    closed: bool = False,
    radius: float | None = None,
    radius_y: float | None = None,
    start_angle: float = 0.0,
    end_angle: float = 360.0,
    steps: int | None = None,
    button: str = "left",
    scroll_delta: int = 0,
    scroll_x: int = 0,
    modifiers: Sequence[str] | None = None,
    duration_ms: int | None = None,
    monitor: str = "active",
    end_monitor: str | None = None,
    click_feedback: bool = True,
    should_stop: Callable[[], bool] | None = None,
    ops: MouseOps | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Execute one mouse operation and return `(result_fields, monitor_info, error_message)`."""
    m = ops or _DEFAULT_MOUSE_OPS
    mon = m.resolve_monitor(monitor)
    fields: dict[str, Any] = {}
    is_path_op = action in ("drag_path", "move_path")

    if modifiers:
        fields["modifiers"] = list(modifiers)

    if not is_path_op:
        if x is not None and y is not None:
            px, py = m.normalized_to_screen(x, y, mon)
            fields["screen_pos"] = {"x": px, "y": py}
            fields["normalized_pos"] = {"x": x, "y": y}
        else:
            px, py = m.get_cursor_pos()

        if action == "move" and (x is None or y is None):
            return fields, mon, "x and y are required for move"
        if action == "drag" and (x is None or y is None or x2 is None or y2 is None):
            return fields, mon, "x, y, x2, y2 are required for drag"
        if m.check_point_uipi is not None:
            uipi = m.check_point_uipi(px, py)
            if uipi is not None:
                return fields, mon, _apply_uipi_fields(fields, uipi)

        if x is not None and y is not None and action != "drag":
            try:
                if action in _CLICK_SPEC:
                    move_and_settle(m, px, py)
                else:
                    m.mouse_move(px, py)
            except SendInputError as exc:
                return fields, mon, _apply_send_input_error(fields, exc)

    try:
        if action == "move":
            pass
        elif action in _CLICK_SPEC:
            btn, clicks, pulse_btn = _CLICK_SPEC[action]
            if click_feedback:
                m.show_click_pulse(px, py, button=pulse_btn)
            m.mouse_click(btn, clicks=clicks, modifiers=modifiers)
        elif action == "drag":
            btn_norm = (button or "left").strip().lower()
            if btn_norm not in _VALID_BUTTONS:
                return fields, mon, f"button must be 'left', 'right', or 'middle' (got {button!r})"
            eff_duration = 180 if duration_ms is None else int(duration_ms)
            end_mon = (
                m.resolve_monitor(end_monitor)
                if (end_monitor and end_monitor.strip())
                else mon
            )
            px2, py2 = m.normalized_to_screen(float(x2), float(y2), end_mon)  # type: ignore[arg-type]
            drag_kwargs: dict[str, Any] = {}
            if btn_norm != "left":
                drag_kwargs["button"] = btn_norm
                fields["button"] = btn_norm
            if should_stop is not None:
                drag_kwargs["should_stop"] = should_stop
            m.mouse_drag(px, py, px2, py2, duration_ms=eff_duration, modifiers=modifiers, **drag_kwargs)
            fields["end_screen_pos"] = {"x": px2, "y": py2}
            fields["end_normalized_pos"] = {"x": x2, "y": y2}
            if end_mon.get("index") != mon.get("index"):
                fields["end_monitor_index"] = end_mon["index"]
        elif is_path_op:
            spec = path if path is not None else PathSpec(
                points=points,
                curve=curve,
                closed=closed,
                radius=radius,
                radius_y=radius_y,
                start_angle=start_angle,
                end_angle=end_angle,
                steps=steps,
            )
            path_err = validate_path_params(
                path=spec,
                x=x,
                y=y,
                button=button,
                duration_ms=duration_ms,
            )
            if path_err is not None:
                return fields, mon, path_err
            curve_norm = spec.curve.strip().lower()
            btn_norm = (button or "left").strip().lower()
            eff_duration = 400 if duration_ms is None else int(duration_ms)
            pixel_points, center_px = _build_pixel_path(m, mon, spec, x=x, y=y)
            if m.check_point_uipi is not None and pixel_points:
                uipi = m.check_point_uipi(pixel_points[0][0], pixel_points[0][1])
                if uipi is not None:
                    return fields, mon, _apply_uipi_fields(fields, uipi)
            path_res = m.mouse_path(
                pixel_points,
                press_button=(btn_norm if action == "drag_path" else None),
                duration_ms=eff_duration,
                modifiers=modifiers,
                should_stop=should_stop,
            )
            points_sent = (
                int(path_res.get("points_sent", len(pixel_points)))
                if isinstance(path_res, dict)
                else len(pixel_points)
            )
            interrupted = bool(path_res.get("interrupted", False)) if isinstance(path_res, dict) else False
            fields["curve"] = curve_norm
            if curve_norm != "arc":
                fields["closed"] = bool(spec.closed)
            elif center_px is not None:
                fields["center_screen_pos"] = {"x": center_px[0], "y": center_px[1]}
            if action == "drag_path":
                fields["button"] = btn_norm
            fields["duration_ms"] = eff_duration
            fields["point_count"] = len(pixel_points)
            fields["points_sent"] = points_sent
            fields["interrupted"] = interrupted
            fields["start_screen_pos"] = {"x": pixel_points[0][0], "y": pixel_points[0][1]}
            fields["end_screen_pos"] = {"x": pixel_points[-1][0], "y": pixel_points[-1][1]}
        elif action == "scroll":
            m.mouse_scroll(delta_y=scroll_delta, delta_x=scroll_x)
            fields["scroll_delta"] = scroll_delta
            fields["scroll_x"] = scroll_x
        else:
            return fields, mon, f"Unknown mouse action: {action!r}"
    except SendInputError as exc:
        return fields, mon, _apply_send_input_error(fields, exc)

    return fields, mon, None
