"""Speculative short action-sequence MCP tool with per-step guards and fail-fast assertions."""

from __future__ import annotations

import time
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult
from pydantic import BaseModel, ConfigDict

from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
)
from ..media import grab_thumbnail, resolve_capture_rect
from ..win32 import (
    get_cursor_pos,
    get_foreground_hwnd,
    get_root_window_at_point,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_path,
    mouse_scroll,
    normalized_to_screen,
    paste_text,
    resolve_monitor,
    set_clipboard_text,
    show_click_pulse,
    window_op,
)
from ._common import (
    MouseOps,
    execute_mouse_op,
    format_maybe_screenshot,
    poll_for_change,
    text_result,
    validate_path_params,
)
from ._labels import label_sequence_step
from ._sequence_targets import run_click_ui, run_wait_for_text, run_wait_for_ui

MAX_SEQUENCE_STEPS = 15
NON_MUTATING_OPS = frozenset({"focus", "wait", "wait_for_change", "wait_for_ui", "wait_for_text"})
WAIT_OPS = frozenset({"wait", "wait_for_change", "wait_for_ui", "wait_for_text"})
REQUIRE_CHANGE_DEFAULT_OPS = frozenset({"wait_for_change", "wait_for_ui", "wait_for_text"})
MOUSE_OPS = frozenset(
    {"move", "click", "double_click", "right_click", "middle_click", "drag", "drag_path", "move_path", "scroll"}
)
_OP_DEFAULT_DELAY_MS: dict[str, int] = {
    "type": 50,
    "clipboard_set": 50,
    "move": 50,
    "move_path": 50,
    "press": 80,
    "paste": 80,
    "scroll": 80,
}

StepOp = Literal[
    "click",
    "double_click",
    "right_click",
    "middle_click",
    "move",
    "drag",
    "drag_path",
    "move_path",
    "scroll",
    "click_ui",
    "type",
    "press",
    "hotkey",
    "paste",
    "clipboard_set",
    "focus",
    "wait",
    "wait_for_change",
    "wait_for_ui",
    "wait_for_text",
]


class ActionStep(BaseModel):
    """Single step in an `action_sequence` batch (flat `op` schema)."""

    model_config = ConfigDict(extra="forbid")

    op: StepOp
    # Mouse fields (0..1000 normalized coords)
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    points: list[list[float]] | None = None
    curve: Literal["spline", "polyline", "bezier", "arc"] = "spline"
    closed: bool = False
    radius: float | None = None
    radius_y: float | None = None
    start_angle: float = 0.0
    end_angle: float = 360.0
    steps: int | None = None
    scroll_delta: int = 0
    scroll_x: int = 0
    modifiers: list[str] | None = None
    duration_ms: int | None = None
    # UIA / OCR target fields
    query: str = ""
    control_type: str = ""
    exact: bool | None = None
    button: Literal["left", "right", "middle"] = "left"
    clicks: int = 1
    # Keyboard / clipboard fields
    text: str = ""
    keys: str = ""
    repeat: int = 1
    # Window focus fields
    title: str = ""
    process: str = ""
    hwnd: int | None = None
    # Timing & visual assertion fields
    seconds: float = 0.5
    timeout_sec: float | None = None
    threshold: float = 0.005
    settle_ms: int = 250
    region: list[float] | None = None
    window_only: bool | None = None
    monitor: str | None = None
    end_monitor: str | None = None
    require_change: bool | None = None
    delay_after_ms: int | None = None


def validate_steps(steps: list[ActionStep]) -> str | None:
    """Validate all sequence steps up front before executing any action."""
    if not steps:
        return "steps must contain at least 1 step"
    if len(steps) > MAX_SEQUENCE_STEPS:
        return f"steps must contain at most {MAX_SEQUENCE_STEPS} steps (got {len(steps)})"

    for idx, step in enumerate(steps):
        if step.op == "move":
            if step.x is None or step.y is None:
                return f"step {idx} (move): x and y are required"
        elif step.op == "drag":
            if step.x is None or step.y is None or step.x2 is None or step.y2 is None:
                return f"step {idx} (drag): x, y, x2, and y2 are required"
        elif step.op in ("drag_path", "move_path"):
            path_err = validate_path_params(
                curve=step.curve,
                points=step.points,
                x=step.x,
                y=step.y,
                radius=step.radius,
                radius_y=step.radius_y,
                start_angle=step.start_angle,
                end_angle=step.end_angle,
                steps=step.steps,
                button=step.button,
                duration_ms=step.duration_ms,
            )
            if path_err is not None:
                return f"step {idx} ({step.op}): {path_err}"
        elif step.op in ("click", "double_click", "right_click", "middle_click"):
            if (step.x is None) != (step.y is None):
                return f"step {idx} ({step.op}): both x and y must be provided together"
        elif step.op == "click_ui":
            if not step.query.strip():
                return f"step {idx} (click_ui): query is required"
            if step.clicks not in (1, 2):
                return f"step {idx} (click_ui): clicks must be 1 or 2"
        elif step.op in ("wait_for_ui", "wait_for_text"):
            if not step.query.strip():
                return f"step {idx} ({step.op}): query is required"
        elif step.op in ("press", "hotkey"):
            if not step.keys:
                return f"step {idx} ({step.op}): keys is required"
        elif step.op in ("type", "paste"):
            if not step.text:
                return f"step {idx} ({step.op}): text is required"
        elif step.op == "focus":
            if not step.title and not step.process and step.hwnd is None:
                return f"step {idx} (focus): one of title, process, or hwnd is required"
    return None


def _interrupt_payload(
    wait_res: dict[str, Any],
    *,
    results: list[dict[str, Any]],
    total: int,
    stopped_at: int,
) -> dict[str, Any]:
    status = str(wait_res.get("status", "interrupted"))
    if status == "session_ended_by_user":
        reason = "session_ended_by_user"
        message = (
            "User pressed the Exit hotkey (Ctrl+Shift+F10) to end the session completely "
            "(border hidden and hotkeys released). Stop completely and do NOT call "
            "wait_for_guidance() or any desktop tool again until the user asks to start "
            "a new session in chat."
        )
    elif status == "cancelled_by_user":
        reason = "cancelled_by_user"
        message = (
            "User pressed the Stop hotkey (Shift+F10) to cancel all current tasks. "
            "Abandon the previous task immediately and call wait_for_guidance()."
        )
    elif status == "interrupted_by_pause":
        reason = "paused_by_user_f10"
        message = "Agent input is paused. Do not retry until resumed."
    elif status == "interrupted_by_guidance":
        reason = "user_interrupted_with_guidance"
        message = (
            "User spoke/recorded during sequence. Remaining steps were skipped; "
            "immediately call read_file on each pending_guidance path."
        )
    else:
        reason = status
        message = f"Sequence interrupted ({status})."

    payload: dict[str, Any] = {
        "ok": False,
        "blocked": True,
        "reason": reason,
        "message": message,
        "completed_count": sum(1 for r in results if r.get("ok")),
        "total_count": total,
        "stopped_at": stopped_at,
        "stop_reason": reason,
        "results": results,
        "pending_guidance": wait_res.get("pending_guidance", []),
    }
    if reason == "session_ended_by_user":
        payload["cancelled"] = True
        payload["ended_by_user"] = True
        payload["session_active"] = False
    elif reason == "cancelled_by_user":
        payload["cancelled"] = True
    if wait_res.get("instruction"):
        payload["instruction"] = wait_res["instruction"]
    return payload


def _blocked_payload(
    blocked: dict[str, Any],
    *,
    results: list[dict[str, Any]],
    total: int,
    stopped_at: int,
) -> dict[str, Any]:
    reason = str(blocked.get("reason", "blocked"))
    payload: dict[str, Any] = {
        "ok": False,
        "blocked": True,
        "reason": reason,
        "message": blocked.get("message", ""),
        "completed_count": sum(1 for r in results if r.get("ok")),
        "total_count": total,
        "stopped_at": stopped_at,
        "stop_reason": reason,
        "results": results,
        "pending_guidance": blocked.get("pending_guidance", []),
    }
    if blocked.get("cancelled"):
        payload["cancelled"] = True
    if blocked.get("ended_by_user"):
        payload["ended_by_user"] = True
        payload["session_active"] = False
    return payload


def _current_mouse_ops() -> MouseOps:
    """Bind module-level symbols at call time so monkeypatches in tests take effect."""
    return MouseOps(
        resolve_monitor=resolve_monitor,
        normalized_to_screen=normalized_to_screen,
        get_cursor_pos=get_cursor_pos,
        mouse_move=mouse_move,
        mouse_click=mouse_click,
        mouse_drag=mouse_drag,
        mouse_path=mouse_path,
        mouse_scroll=mouse_scroll,
        show_click_pulse=show_click_pulse,
    )


def _capture_before_thumb(
    *,
    monitor: str,
    hwnd: int | None,
    window_only: bool,
    region: list[float] | None,
) -> Any:
    try:
        _, rect, _ = resolve_capture_rect(
            monitor=monitor,
            hwnd=hwnd,
            window_only=window_only,
            region=region,
        )
        return grab_thumbnail(rect)
    except Exception:
        return None


def _run_step(
    app: AppContext,
    step: ActionStep,
    idx: int,
    *,
    eff_mon: str,
    eff_win_only: bool,
    eff_hwnd: int | None,
    eff_require_change: bool,
) -> tuple[dict[str, Any], int | None, str | None, dict[str, Any] | None]:
    """Execute one sequence step. Returns `(step_res, new_hwnd, stop_reason, interrupt_res)`."""
    step_res: dict[str, Any] = {"index": idx, "op": step.op, "ok": True}
    new_hwnd: int | None = None

    if step.op in MOUSE_OPS:
        fields, _mon, err = execute_mouse_op(
            step.op,
            x=step.x,
            y=step.y,
            x2=step.x2,
            y2=step.y2,
            points=step.points,
            curve=step.curve,
            closed=step.closed,
            radius=step.radius,
            radius_y=step.radius_y,
            start_angle=step.start_angle,
            end_angle=step.end_angle,
            steps=step.steps,
            button=step.button,
            scroll_delta=step.scroll_delta,
            scroll_x=step.scroll_x,
            modifiers=step.modifiers,
            duration_ms=step.duration_ms,
            monitor=eff_mon,
            end_monitor=step.end_monitor,
            click_feedback=app.config.click_feedback,
            should_stop=app.state.should_stop_input,
            ops=_current_mouse_ops(),
        )
        step_res.update(fields)
        if err is not None:
            step_res["ok"] = False
            step_res["error"] = err
            return step_res, None, "step_error", None
        return step_res, None, None, None

    if step.op == "type":
        typed = keyboard_type(step.text, should_stop=app.state.should_stop_input)
        step_res["length"] = len(step.text)
        step_res["typed"] = typed
    elif step.op == "press":
        sent = keyboard_press(
            step.keys,
            repeat=step.repeat,
            should_stop=app.state.should_stop_input,
        )
        step_res["keys"] = step.keys
        step_res["repeat_sent"] = sent
    elif step.op == "hotkey":
        keyboard_hotkey(step.keys)
        step_res["keys"] = step.keys
    elif step.op == "paste":
        res = paste_text(step.text)
        step_res.update(res)
        if not res.get("ok"):
            step_res["ok"] = False
            return step_res, None, "step_error", None
    elif step.op == "clipboard_set":
        res = set_clipboard_text(step.text)
        step_res.update(res)
        if not res.get("ok"):
            step_res["ok"] = False
            return step_res, None, "step_error", None
    elif step.op == "focus":
        res = window_op(
            action="focus",
            hwnd=step.hwnd,
            title=step.title,
            process=step.process,
        )
        step_res.update(res)
        if not res.get("ok"):
            step_res["ok"] = False
            return step_res, None, "step_error", None
        win_info = res.get("window")
        if isinstance(win_info, dict) and win_info.get("hwnd"):
            new_hwnd = int(win_info["hwnd"])
    elif step.op == "wait":
        wait_res = app.state.interruptible_wait(step.seconds)
        if wait_res.get("status") != "completed":
            return step_res, None, None, wait_res
        step_res["elapsed_sec"] = wait_res.get("elapsed_sec")
    elif step.op == "wait_for_change":
        change_res, int_res = poll_for_change(
            app,
            timeout_sec=step.timeout_sec if step.timeout_sec is not None else 3.0,
            threshold=step.threshold,
            settle_ms=step.settle_ms,
            monitor=eff_mon,
            hwnd=eff_hwnd,
            window_only=eff_win_only,
            region=step.region,
        )
        if int_res is not None:
            return step_res, None, None, int_res
        step_res["status"] = change_res["status"]
        step_res["changed"] = change_res["changed"]
        step_res["diff_pct"] = change_res["diff_pct"]
        step_res["elapsed_sec"] = change_res["elapsed_sec"]
        if eff_require_change and not change_res["changed"]:
            step_res["ok"] = False
            return step_res, None, "no_change", None

    return step_res, new_hwnd, None, None


def _verify_step_change(
    app: AppContext,
    step: ActionStep,
    step_res: dict[str, Any],
    *,
    before_thumb: Any,
    eff_mon: str,
    eff_hwnd: int | None,
    eff_win_only: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    change_res, int_res = poll_for_change(
        app,
        timeout_sec=step.timeout_sec if step.timeout_sec is not None else 0.8,
        threshold=step.threshold,
        settle_ms=0,
        monitor=eff_mon,
        hwnd=eff_hwnd,
        window_only=eff_win_only,
        region=step.region,
        base_thumb=before_thumb,
    )
    if int_res is not None:
        return None, int_res
    step_res["screen_changed"] = change_res["changed"]
    step_res["diff_pct"] = change_res["diff_pct"]
    if not change_res["changed"]:
        step_res["ok"] = False
        return "no_change", None
    return None, None


def _sleep_between_steps(
    app: AppContext,
    step: ActionStep,
    default_delay_ms: int,
) -> dict[str, Any] | None:
    if step.delay_after_ms is not None:
        delay_ms = max(0, min(5000, int(step.delay_after_ms)))
    elif step.op in WAIT_OPS:
        delay_ms = 0
    elif default_delay_ms == 120:
        delay_ms = _OP_DEFAULT_DELAY_MS.get(step.op, 120)
    else:
        delay_ms = max(0, min(5000, int(default_delay_ms)))

    if delay_ms >= 50:
        wait_res = app.state.interruptible_wait(delay_ms / 1000.0)
        if wait_res.get("status") != "completed":
            return wait_res
    elif delay_ms > 0:
        time.sleep(delay_ms / 1000.0)
    return None


def execute_action_sequence(
    app: AppContext,
    steps: list[ActionStep],
    *,
    default_delay_ms: int = 120,
    monitor: str = "active",
    window_only: bool = False,
    hwnd: int | None = None,
    screenshot_after: bool = False,
    after_delay_ms: int = 350,
    grid: bool = False,
) -> CallToolResult:
    blocked = app.state.cancel_blocker()
    if blocked is not None:
        return text_result(blocked)

    err = validate_steps(steps)
    if err is not None:
        payload: dict[str, Any] = {
            "ok": False,
            "error": err,
            "completed_count": 0,
            "total_count": len(steps),
            "results": [],
        }
        cleanup_and_attach_pending(payload, app)
        return text_result(payload)

    ensure_session_active(app)
    cleanup_read_clips(app)

    total = len(steps)
    results: list[dict[str, Any]] = []
    active_hwnd = hwnd
    expected_hwnd = int(hwnd) if hwnd is not None else int(get_foreground_hwnd() or 0)
    stop_reason: str | None = None
    stopped_at: int | None = None
    last_op = ""
    last_before_thumb: Any = None

    with app.state.track_working(
        label_sequence_step(0, total, steps[0]),
        hold_sec=app.config.working_hold_sec,
    ):
        for idx, step in enumerate(steps):
            blocked = app.state.guard_action(mutating=(step.op not in NON_MUTATING_OPS))
            if blocked is not None:
                return text_result(
                    _blocked_payload(blocked, results=results, total=total, stopped_at=idx)
                )

            with app.state.track_working(
                label_sequence_step(idx, total, step),
                hold_sec=app.config.working_hold_sec,
            ):
                eff_mon = step.monitor or monitor
                eff_win_only = window_only if step.window_only is None else step.window_only
                eff_hwnd = step.hwnd if step.hwnd is not None else active_hwnd
                eff_require_change = (
                    (step.op in REQUIRE_CHANGE_DEFAULT_OPS)
                    if step.require_change is None
                    else bool(step.require_change)
                )
                need_step_thumb = eff_require_change and step.op not in REQUIRE_CHANGE_DEFAULT_OPS
                need_after_thumb = (
                    idx == total - 1
                    and screenshot_after
                    and after_delay_ms > 0
                    and step.op not in WAIT_OPS
                )
                before_thumb = (
                    _capture_before_thumb(
                        monitor=eff_mon,
                        hwnd=eff_hwnd,
                        window_only=eff_win_only,
                        region=step.region if need_step_thumb else None,
                    )
                    if (need_step_thumb or need_after_thumb)
                    else None
                )
                if idx == total - 1 and need_after_thumb:
                    last_before_thumb = before_thumb

                if step.op == "click_ui":
                    step_res, step_stop, post_blocked = run_click_ui(
                        app,
                        step,
                        idx,
                        eff_mon=eff_mon,
                        eff_hwnd=eff_hwnd,
                        expected_hwnd=expected_hwnd,
                        ops=_current_mouse_ops(),
                        get_fg_hwnd=get_foreground_hwnd,
                        get_root_at_point=get_root_window_at_point,
                    )
                    if post_blocked is not None:
                        return text_result(
                            _blocked_payload(
                                post_blocked, results=results, total=total, stopped_at=idx
                            )
                        )
                    new_hwnd, int_res = None, None
                elif step.op == "wait_for_ui":
                    step_res, step_stop, int_res = run_wait_for_ui(
                        app,
                        step,
                        idx,
                        eff_mon=eff_mon,
                        eff_hwnd=eff_hwnd,
                        eff_require_change=eff_require_change,
                    )
                    new_hwnd = None
                elif step.op == "wait_for_text":
                    step_res, step_stop, int_res = run_wait_for_text(
                        app,
                        step,
                        idx,
                        eff_mon=eff_mon,
                        eff_hwnd=eff_hwnd,
                        eff_win_only=eff_win_only,
                        eff_require_change=eff_require_change,
                        resolve_rect_fn=resolve_capture_rect,
                        grab_thumb_fn=grab_thumbnail,
                    )
                    new_hwnd = None
                else:
                    step_res, new_hwnd, step_stop, int_res = _run_step(
                        app,
                        step,
                        idx,
                        eff_mon=eff_mon,
                        eff_win_only=eff_win_only,
                        eff_hwnd=eff_hwnd,
                        eff_require_change=eff_require_change,
                    )

                if int_res is not None:
                    return text_result(
                        _interrupt_payload(int_res, results=results, total=total, stopped_at=idx)
                    )
                if new_hwnd is not None:
                    active_hwnd = new_hwnd
                    expected_hwnd = new_hwnd
                if step_stop is not None:
                    results.append(step_res)
                    stop_reason = step_stop
                    stopped_at = idx
                    break

                if need_step_thumb and before_thumb is not None:
                    verify_stop, int_res = _verify_step_change(
                        app,
                        step,
                        step_res,
                        before_thumb=before_thumb,
                        eff_mon=eff_mon,
                        eff_hwnd=eff_hwnd,
                        eff_win_only=eff_win_only,
                    )
                    if int_res is not None:
                        return text_result(
                            _interrupt_payload(int_res, results=results, total=total, stopped_at=idx)
                        )
                    if verify_stop is not None:
                        results.append(step_res)
                        stop_reason = verify_stop
                        stopped_at = idx
                        break

                results.append(step_res)
                last_op = step.op

            if idx < total - 1 and stop_reason is None:
                int_res = _sleep_between_steps(app, step, default_delay_ms)
                if int_res is not None:
                    return text_result(
                        _interrupt_payload(int_res, results=results, total=total, stopped_at=idx + 1)
                    )

    completed_count = sum(1 for r in results if r.get("ok"))
    final_payload: dict[str, Any] = {
        "ok": stop_reason is None,
        "completed_count": completed_count,
        "total_count": total,
        "results": results,
    }
    if stop_reason is not None:
        final_payload["stopped_at"] = stopped_at
        final_payload["stop_reason"] = stop_reason

    final_delay_ms = (
        0 if (stop_reason is not None or last_op in WAIT_OPS) else after_delay_ms
    )
    return format_maybe_screenshot(
        app,
        final_payload,
        screenshot_after=screenshot_after,
        after_delay_ms=final_delay_ms,
        monitor=monitor,
        window_only=window_only,
        hwnd=active_hwnd if window_only else hwnd,
        grid=grid,
        before_thumb=last_before_thumb,
    )


def register_sequence_tools(mcp: MCPServer) -> None:
    @mcp.tool()
    def action_sequence(
        ctx: Context,
        steps: list[ActionStep],
        default_delay_ms: int = 120,
        monitor: str = "active",
        window_only: bool = False,
        hwnd: int | None = None,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        grid: bool = False,
    ) -> CallToolResult:
        """Run a short deterministic batch (1..15 steps) with a flat `op` schema, curved `drag_path`/`move_path` (`spline`, `polyline`, `bezier`, `arc`), guarded `click_ui` (exact, single-match, enabled, focus+occlusion+post-scan checks), read-only `wait_for_ui`/`wait_for_text`, per-step F8/F9/F10/Shift+F10/guide-only guards, op-aware delays, and smart-settle `screenshot_after`."""
        app = get_app(ctx)
        return execute_action_sequence(
            app,
            steps,
            default_delay_ms=default_delay_ms,
            monitor=monitor,
            window_only=window_only,
            hwnd=hwnd,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            grid=grid,
        )
