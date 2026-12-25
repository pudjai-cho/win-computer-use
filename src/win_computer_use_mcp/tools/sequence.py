"""Speculative short action-sequence MCP tool with per-step guards and fail-fast assertions."""

from __future__ import annotations

import time
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict

from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
    json_response,
)
from ..media import grab_thumbnail, resolve_capture_rect
from ..win32 import (
    get_cursor_pos,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_scroll,
    normalized_to_screen,
    paste_text,
    resolve_monitor,
    set_clipboard_text,
    show_click_pulse,
    window_op,
)
from ._common import format_maybe_screenshot, poll_for_change

MAX_SEQUENCE_STEPS = 15
NON_MUTATING_OPS = frozenset({"focus", "wait", "wait_for_change"})

StepOp = Literal[
    "click",
    "double_click",
    "right_click",
    "middle_click",
    "move",
    "drag",
    "scroll",
    "type",
    "press",
    "hotkey",
    "paste",
    "clipboard_set",
    "focus",
    "wait",
    "wait_for_change",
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
    scroll_delta: int = 0
    scroll_x: int = 0
    modifiers: list[str] | None = None
    duration_ms: int = 180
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
        elif step.op in ("click", "double_click", "right_click", "middle_click"):
            if (step.x is None) != (step.y is None):
                return f"step {idx} ({step.op}): both x and y must be provided together"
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
    if status == "cancelled_by_user":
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
    if reason == "cancelled_by_user":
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
    return payload


def _should_stop_keys(app: AppContext) -> bool:
    return (
        app.state.paused
        or app.state.cancelled_by_user
        or app.state.recording_mode is not None
        or app.state.encoding_in_progress
    )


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
        return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])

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
        return CallToolResult(content=[TextContent(type="text", text=json_response(payload))])

    ensure_session_active(app)
    cleanup_read_clips(app)

    total = len(steps)
    results: list[dict[str, Any]] = []
    active_hwnd = hwnd
    stop_reason: str | None = None
    stopped_at: int | None = None
    last_op = ""

    with app.state.track_working(f"sequence 1/{total}", hold_sec=app.config.working_hold_sec):
        for idx, step in enumerate(steps):
            is_mutating = step.op not in NON_MUTATING_OPS
            blocked = app.state.guard_action(mutating=is_mutating)
            if blocked is not None:
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=json_response(
                                _blocked_payload(
                                    blocked,
                                    results=results,
                                    total=total,
                                    stopped_at=idx,
                                )
                            ),
                        )
                    ]
                )

            with app.state.track_working(
                f"step {idx + 1}/{total}: {step.op}",
                hold_sec=app.config.working_hold_sec,
            ):
                eff_mon = step.monitor or monitor
                eff_win_only = window_only if step.window_only is None else step.window_only
                eff_hwnd = step.hwnd if step.hwnd is not None else active_hwnd
                eff_require_change = (
                    (step.op == "wait_for_change")
                    if step.require_change is None
                    else bool(step.require_change)
                )

                before_thumb = None
                if eff_require_change and step.op != "wait_for_change":
                    try:
                        _, rect, _ = resolve_capture_rect(
                            monitor=eff_mon,
                            hwnd=eff_hwnd,
                            window_only=eff_win_only,
                            region=step.region,
                        )
                        before_thumb = grab_thumbnail(rect)
                    except Exception:
                        before_thumb = None

                step_res: dict[str, Any] = {"index": idx, "op": step.op, "ok": True}

                if step.op in (
                    "move",
                    "click",
                    "double_click",
                    "right_click",
                    "middle_click",
                    "drag",
                    "scroll",
                ):
                    mon = resolve_monitor(eff_mon)
                    if step.x is not None and step.y is not None:
                        px, py = normalized_to_screen(step.x, step.y, mon)
                        mouse_move(px, py)
                        step_res["screen_pos"] = {"x": px, "y": py}
                        step_res["normalized_pos"] = {"x": step.x, "y": step.y}
                    else:
                        px, py = get_cursor_pos()

                    if step.modifiers:
                        step_res["modifiers"] = step.modifiers

                    if step.op == "click":
                        if app.config.click_feedback:
                            show_click_pulse(px, py, button="left")
                        mouse_click("left", clicks=1, modifiers=step.modifiers)
                    elif step.op == "double_click":
                        if app.config.click_feedback:
                            show_click_pulse(px, py, button="left")
                        mouse_click("left", clicks=2, modifiers=step.modifiers)
                    elif step.op == "right_click":
                        if app.config.click_feedback:
                            show_click_pulse(px, py, button="right")
                        mouse_click("right", clicks=1, modifiers=step.modifiers)
                    elif step.op == "middle_click":
                        if app.config.click_feedback:
                            show_click_pulse(px, py, button="middle")
                        mouse_click("middle", clicks=1, modifiers=step.modifiers)
                    elif step.op == "drag":
                        assert step.x2 is not None and step.y2 is not None
                        px2, py2 = normalized_to_screen(step.x2, step.y2, mon)
                        mouse_drag(
                            px, py, px2, py2,
                            duration_ms=step.duration_ms,
                            modifiers=step.modifiers,
                        )
                        step_res["end_screen_pos"] = {"x": px2, "y": py2}
                        step_res["end_normalized_pos"] = {"x": step.x2, "y": step.y2}
                    elif step.op == "scroll":
                        mouse_scroll(delta_y=step.scroll_delta, delta_x=step.scroll_x)
                        step_res["scroll_delta"] = step.scroll_delta
                        step_res["scroll_x"] = step.scroll_x

                elif step.op == "type":
                    keyboard_type(step.text)
                    step_res["length"] = len(step.text)

                elif step.op == "press":
                    sent = keyboard_press(
                        step.keys,
                        repeat=step.repeat,
                        should_stop=lambda: _should_stop_keys(app),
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
                        results.append(step_res)
                        stop_reason = "step_error"
                        stopped_at = idx
                        break

                elif step.op == "clipboard_set":
                    res = set_clipboard_text(step.text)
                    step_res.update(res)
                    if not res.get("ok"):
                        step_res["ok"] = False
                        results.append(step_res)
                        stop_reason = "step_error"
                        stopped_at = idx
                        break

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
                        results.append(step_res)
                        stop_reason = "step_error"
                        stopped_at = idx
                        break
                    win_info = res.get("window")
                    if isinstance(win_info, dict) and win_info.get("hwnd"):
                        active_hwnd = int(win_info["hwnd"])

                elif step.op == "wait":
                    wait_res = app.state.interruptible_wait(step.seconds)
                    if wait_res.get("status") != "completed":
                        return CallToolResult(
                            content=[
                                TextContent(
                                    type="text",
                                    text=json_response(
                                        _interrupt_payload(
                                            wait_res,
                                            results=results,
                                            total=total,
                                            stopped_at=idx,
                                        )
                                    ),
                                )
                            ]
                        )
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
                        return CallToolResult(
                            content=[
                                TextContent(
                                    type="text",
                                    text=json_response(
                                        _interrupt_payload(
                                            int_res,
                                            results=results,
                                            total=total,
                                            stopped_at=idx,
                                        )
                                    ),
                                )
                            ]
                        )
                    step_res["status"] = change_res["status"]
                    step_res["changed"] = change_res["changed"]
                    step_res["diff_pct"] = change_res["diff_pct"]
                    step_res["elapsed_sec"] = change_res["elapsed_sec"]
                    if eff_require_change and not change_res["changed"]:
                        step_res["ok"] = False
                        results.append(step_res)
                        stop_reason = "no_change"
                        stopped_at = idx
                        break

                if eff_require_change and step.op != "wait_for_change" and before_thumb is not None:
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
                        return CallToolResult(
                            content=[
                                TextContent(
                                    type="text",
                                    text=json_response(
                                        _interrupt_payload(
                                            int_res,
                                            results=results,
                                            total=total,
                                            stopped_at=idx,
                                        )
                                    ),
                                )
                            ]
                        )
                    step_res["screen_changed"] = change_res["changed"]
                    step_res["diff_pct"] = change_res["diff_pct"]
                    if not change_res["changed"]:
                        step_res["ok"] = False
                        results.append(step_res)
                        stop_reason = "no_change"
                        stopped_at = idx
                        break

                results.append(step_res)
                last_op = step.op

            if idx < total - 1 and stop_reason is None:
                if step.delay_after_ms is not None:
                    delay_ms = max(0, min(5000, int(step.delay_after_ms)))
                elif step.op in ("wait", "wait_for_change"):
                    delay_ms = 0
                else:
                    delay_ms = max(0, min(5000, int(default_delay_ms)))

                if delay_ms >= 50:
                    wait_res = app.state.interruptible_wait(delay_ms / 1000.0)
                    if wait_res.get("status") != "completed":
                        return CallToolResult(
                            content=[
                                TextContent(
                                    type="text",
                                    text=json_response(
                                        _interrupt_payload(
                                            wait_res,
                                            results=results,
                                            total=total,
                                            stopped_at=idx + 1,
                                        )
                                    ),
                                )
                            ]
                        )
                elif delay_ms > 0:
                    time.sleep(delay_ms / 1000.0)

    completed_count = sum(1 for r in results if r.get("ok"))
    if stop_reason is None:
        final_payload: dict[str, Any] = {
            "ok": True,
            "completed_count": completed_count,
            "total_count": total,
            "results": results,
        }
    else:
        final_payload = {
            "ok": False,
            "completed_count": completed_count,
            "total_count": total,
            "stopped_at": stopped_at,
            "stop_reason": stop_reason,
            "results": results,
        }

    final_delay_ms = (
        0 if (stop_reason is not None or last_op in ("wait", "wait_for_change")) else after_delay_ms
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
        """Run a short deterministic batch (1..15 steps) with a flat `op` schema, per-step F8/F9/F10/Shift+F10/guide-only guards, fail-fast stop on error/no_change (`require_change` defaults true on `wait_for_change`, false on input ops), and optional final `screenshot_after`."""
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
