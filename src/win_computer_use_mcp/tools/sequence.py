"""Speculative short action-sequence MCP tool with per-step guards and fail-fast assertions."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult
from pydantic import Field

from .._state_payloads import guidance_read_instruction
from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
)
from ..media import grab_thumbnail, resolve_capture_rect
from ..win32 import (
    SendInputError,
    get_clipboard_text,
    get_cursor_pos,
    get_foreground_hwnd,
    get_root_window_at_point,
    get_window_process_name,
    get_window_title,
    is_same_window_or_owned,
    is_window_uipi_blocked,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_path,
    mouse_scroll,
    normalized_to_screen,
    open_target,
    paste_text,
    resolve_monitor,
    set_clipboard_text,
    show_click_pulse,
    window_op,
)
from ._common import (
    DESKTOP_MUTATING_ANNOTATIONS,
    MouseOps,
    build_uipi_error,
    execute_mouse_op,
    format_maybe_screenshot,
    poll_for_change,
    text_result,
)
from ._labels import label_sequence_step
from ._sequence_schema import (
    DEFAULT_SEQUENCE_TIMEOUT_SEC,
    MAX_SEQUENCE_STEPS,
    MAX_SEQUENCE_TIMEOUT_SEC,
    MAX_WAIT_STEP_SEC,
    MIN_SEQUENCE_TIMEOUT_SEC,
    MOUSE_OPS,
    NON_MUTATING_OPS,
    REQUIRE_CHANGE_DEFAULT_OPS,
    WAIT_OPS,
    ActionStep,
    StepOp,
    validate_steps,
)
from ._sequence_targets import (
    run_click_text,
    run_click_ui,
    run_focus_step,
    run_wait_for_text,
    run_wait_for_ui,
)

__all__ = [
    "ActionStep",
    "MAX_SEQUENCE_STEPS",
    "MOUSE_OPS",
    "NON_MUTATING_OPS",
    "REQUIRE_CHANGE_DEFAULT_OPS",
    "StepOp",
    "WAIT_OPS",
    "execute_action_sequence",
    "register_sequence_tools",
    "validate_steps",
]

_OP_DEFAULT_DELAY_MS: dict[str, int] = {
    "type": 50,
    "clipboard_set": 50,
    "clipboard_get": 0,
    "move": 50,
    "move_path": 50,
    "press": 80,
    "paste": 80,
    "scroll": 80,
}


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
        pending_list = wait_res.get("pending_guidance", [])
        if any(item.get("kind") == "text" for item in pending_list):
            message = (
                "User sent guidance during sequence. Remaining steps were skipped; "
                f"{guidance_read_instruction(pending_list)}"
            )
        else:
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


def _check_point_uipi(px: int, py: int) -> dict[str, Any] | None:
    hwnd = int(get_root_window_at_point(px, py) or 0)
    if hwnd and is_window_uipi_blocked(hwnd):
        return build_uipi_error(
            hwnd,
            title=get_window_title(hwnd),
            process_name=get_window_process_name(hwnd),
        )
    return None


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
        check_point_uipi=_check_point_uipi,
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
    seq_deadline: float,
    should_stop_fn: Callable[[], bool],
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
            path=step.to_path_spec(),
            button=step.button,
            scroll_delta=step.scroll_delta,
            scroll_x=step.scroll_x,
            modifiers=step.modifiers,
            duration_ms=step.duration_ms,
            monitor=eff_mon,
            end_monitor=step.end_monitor,
            click_feedback=app.config.click_feedback,
            should_stop=should_stop_fn,
            ops=_current_mouse_ops(),
        )
        step_res.update(fields)
        if err is not None:
            step_res["ok"] = False
            step_res["error"] = err
            if fields.get("uipi_blocked"):
                return step_res, None, "elevated_window_uipi", None
            if fields.get("reason") == "send_input_failed":
                return step_res, None, "send_input_failed", None
            return step_res, None, "step_error", None
        if (
            step_res.get("interrupted")
            and not app.state.should_stop_input()
            and time.monotonic() >= seq_deadline
        ):
            step_res["ok"] = False
            step_res["error"] = "Sequence overall timeout reached"
            return step_res, None, "sequence_timeout", None
        return step_res, None, None, None

    if step.op in ("type", "press", "hotkey", "paste"):
        fg = int(get_foreground_hwnd() or 0)
        if fg and is_window_uipi_blocked(fg):
            uipi_err = build_uipi_error(
                fg,
                title=get_window_title(fg),
                process_name=get_window_process_name(fg),
            )
            step_res["ok"] = False
            step_res["uipi_blocked"] = True
            step_res["hwnd"] = fg
            step_res["error"] = uipi_err["error"]
            return step_res, None, "elevated_window_uipi", None

    try:
        if step.op == "type":
            typed = keyboard_type(step.text, should_stop=should_stop_fn)
            step_res["length"] = len(step.text)
            step_res["typed"] = typed
            expected_chars = len([ch for ch in step.text if ch != "\r"])
            if (
                typed < expected_chars
                and not app.state.should_stop_input()
                and time.monotonic() >= seq_deadline
            ):
                step_res["ok"] = False
                step_res["error"] = "Sequence overall timeout reached"
                return step_res, None, "sequence_timeout", None
        elif step.op == "press":
            sent = keyboard_press(
                step.keys,
                repeat=step.repeat,
                should_stop=should_stop_fn,
            )
            step_res["keys"] = step.keys
            step_res["repeat_sent"] = sent
            expected_repeat = max(1, min(50, int(step.repeat)))
            if (
                sent < expected_repeat
                and not app.state.should_stop_input()
                and time.monotonic() >= seq_deadline
            ):
                step_res["ok"] = False
                step_res["error"] = "Sequence overall timeout reached"
                return step_res, None, "sequence_timeout", None
        elif step.op == "hotkey":
            keyboard_hotkey(step.keys)
            step_res["keys"] = step.keys
        elif step.op == "paste":
            if step.text:
                res = paste_text(step.text)
                step_res.update(res)
                if not res.get("ok"):
                    step_res["ok"] = False
                    if res.get("uipi_blocked"):
                        return step_res, None, "elevated_window_uipi", None
                    if res.get("reason") == "send_input_failed":
                        return step_res, None, "send_input_failed", None
                    return step_res, None, "step_error", None
            else:
                keyboard_hotkey("ctrl+v")
                step_res["action"] = "paste"
                step_res["from_clipboard"] = True
        elif step.op == "clipboard_set":
            res = set_clipboard_text(step.text)
            step_res.update(res)
            if not res.get("ok"):
                step_res["ok"] = False
                return step_res, None, "step_error", None
        elif step.op == "clipboard_get":
            res = get_clipboard_text(max_chars=step.max_chars)
            step_res.update(res)
            if not res.get("ok"):
                step_res["ok"] = False
                return step_res, None, "step_error", None
        elif step.op == "open":
            res = open_target(target=step.target, args=step.args)
            step_res.update(res)
            if not res.get("ok"):
                step_res["ok"] = False
                return step_res, None, "step_error", None
            return step_res, 0, None, None
        elif step.op == "focus":
            return run_focus_step(
                app,
                step,
                idx,
                window_op_fn=window_op,
                max_deadline=seq_deadline,
            )
        elif step.op in ("maximize", "minimize", "restore"):
            has_explicit_target = bool(step.title or step.process or step.hwnd is not None)
            target_hwnd = step.hwnd if has_explicit_target else (eff_hwnd or int(get_foreground_hwnd() or 0) or None)
            if not has_explicit_target and target_hwnd is None:
                step_res["ok"] = False
                step_res["error"] = f"No target window available for {step.op}"
                return step_res, None, "step_error", None
            res = window_op(
                action=step.op,
                hwnd=target_hwnd,
                title=step.title,
                process=step.process,
            )
            step_res.update(res)
            if not res.get("ok"):
                step_res["ok"] = False
                if res.get("uipi_blocked"):
                    return step_res, None, "elevated_window_uipi", None
                return step_res, None, "step_error", None
        elif step.op == "wait":
            req_sec = min(MAX_WAIT_STEP_SEC, max(0.0, float(step.seconds)))
            rem = max(0.0, seq_deadline - time.monotonic())
            wait_sec = min(req_sec, rem)
            wait_res = app.state.interruptible_wait(wait_sec)
            if wait_res.get("status") != "completed":
                return step_res, None, None, wait_res
            step_res["elapsed_sec"] = wait_res.get("elapsed_sec")
            if rem < req_sec:
                step_res["ok"] = False
                step_res["error"] = "Sequence overall timeout reached"
                return step_res, None, "sequence_timeout", None
        elif step.op == "wait_for_change":
            step_timeout = step.timeout_sec if step.timeout_sec is not None else 3.0
            step_start = time.monotonic()
            change_res, int_res = poll_for_change(
                app,
                timeout_sec=step_timeout,
                threshold=step.threshold,
                settle_ms=step.settle_ms,
                monitor=eff_mon,
                hwnd=eff_hwnd,
                window_only=eff_win_only,
                region=step.region,
                max_deadline=seq_deadline,
            )
            if int_res is not None:
                return step_res, None, None, int_res
            step_res["status"] = change_res["status"]
            step_res["changed"] = change_res["changed"]
            step_res["diff_pct"] = change_res["diff_pct"]
            step_res["elapsed_sec"] = change_res["elapsed_sec"]
            if (
                not change_res["changed"]
                and seq_deadline < (step_start + max(0.2, min(30.0, float(step_timeout))))
                and time.monotonic() >= seq_deadline
            ):
                step_res["ok"] = False
                step_res["error"] = "Sequence overall timeout reached"
                return step_res, None, "sequence_timeout", None
            if eff_require_change and not change_res["changed"]:
                step_res["ok"] = False
                return step_res, None, "no_change", None
    except SendInputError as exc:
        step_res["ok"] = False
        step_res["error"] = str(exc)
        step_res["uipi_blocked"] = exc.uipi_blocked
        step_res["winerror"] = exc.winerror
        return step_res, None, ("elevated_window_uipi" if exc.uipi_blocked else "send_input_failed"), None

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
    max_deadline: float | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    step_timeout = step.timeout_sec if step.timeout_sec is not None else 0.8
    step_start = time.monotonic()
    change_res, int_res = poll_for_change(
        app,
        timeout_sec=step_timeout,
        threshold=step.threshold,
        settle_ms=0,
        monitor=eff_mon,
        hwnd=eff_hwnd,
        window_only=eff_win_only,
        region=step.region,
        base_thumb=before_thumb,
        max_deadline=max_deadline,
    )
    if int_res is not None:
        return None, int_res
    step_res["screen_changed"] = change_res["changed"]
    step_res["diff_pct"] = change_res["diff_pct"]
    if not change_res["changed"]:
        step_res["ok"] = False
        if (
            max_deadline is not None
            and max_deadline < (step_start + max(0.15, min(30.0, float(step_timeout))))
            and time.monotonic() >= max_deadline
        ):
            step_res["error"] = "Sequence overall timeout reached"
            return "sequence_timeout", None
        return "no_change", None
    return None, None


def _sleep_between_steps(
    app: AppContext,
    step: ActionStep,
    default_delay_ms: int,
    *,
    max_deadline: float | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Sleep between steps respecting optional overall sequence deadline.

    Returns `(interrupt_res, timed_out)`.
    """
    if step.delay_after_ms is not None:
        delay_ms = max(0, min(5000, int(step.delay_after_ms)))
    elif step.op in WAIT_OPS:
        delay_ms = 0
    elif default_delay_ms == 120:
        delay_ms = _OP_DEFAULT_DELAY_MS.get(step.op, 120)
    else:
        delay_ms = max(0, min(5000, int(default_delay_ms)))

    if delay_ms <= 0:
        if max_deadline is not None and time.monotonic() >= max_deadline:
            return None, True
        return None, False

    delay_sec = delay_ms / 1000.0
    if max_deadline is not None:
        remaining = max_deadline - time.monotonic()
        if remaining <= 0:
            return None, True
        if remaining < delay_sec:
            wait_res = app.state.interruptible_wait(remaining)
            if wait_res.get("status") != "completed":
                return wait_res, False
            return None, True

    if delay_ms >= 50:
        wait_res = app.state.interruptible_wait(delay_sec)
        if wait_res.get("status") != "completed":
            return wait_res, False
    else:
        time.sleep(delay_sec)
    return None, False


def execute_action_sequence(
    app: AppContext,
    steps: list[ActionStep],
    *,
    default_delay_ms: int = 120,
    timeout_sec: float = DEFAULT_SEQUENCE_TIMEOUT_SEC,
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

    eff_timeout = max(
        MIN_SEQUENCE_TIMEOUT_SEC,
        min(MAX_SEQUENCE_TIMEOUT_SEC, float(timeout_sec)),
    )
    seq_start = time.monotonic()
    seq_deadline = seq_start + eff_timeout

    def _should_stop() -> bool:
        return app.state.should_stop_input() or time.monotonic() >= seq_deadline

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
            if time.monotonic() >= seq_deadline:
                stop_reason = "sequence_timeout"
                stopped_at = idx
                break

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
                        is_uipi_blocked_fn=is_window_uipi_blocked,
                        is_same_or_owned_fn=is_same_window_or_owned,
                    )
                    if post_blocked is not None:
                        return text_result(
                            _blocked_payload(
                                post_blocked, results=results, total=total, stopped_at=idx
                            )
                        )
                    new_hwnd, int_res = None, None
                elif step.op == "click_text":
                    step_res, step_stop, post_blocked = run_click_text(
                        app,
                        step,
                        idx,
                        eff_mon=eff_mon,
                        eff_hwnd=eff_hwnd,
                        eff_win_only=eff_win_only,
                        expected_hwnd=expected_hwnd,
                        ops=_current_mouse_ops(),
                        get_fg_hwnd=get_foreground_hwnd,
                        get_root_at_point=get_root_window_at_point,
                        is_uipi_blocked_fn=is_window_uipi_blocked,
                        is_same_or_owned_fn=is_same_window_or_owned,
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
                        max_deadline=seq_deadline,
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
                        max_deadline=seq_deadline,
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
                        seq_deadline=seq_deadline,
                        should_stop_fn=_should_stop,
                    )

                if int_res is not None:
                    return text_result(
                        _interrupt_payload(int_res, results=results, total=total, stopped_at=idx)
                    )
                if new_hwnd == 0:
                    active_hwnd = None
                    expected_hwnd = 0
                elif new_hwnd is not None:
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
                        max_deadline=seq_deadline,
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
                int_res, timed_out = _sleep_between_steps(
                    app, step, default_delay_ms, max_deadline=seq_deadline
                )
                if int_res is not None:
                    return text_result(
                        _interrupt_payload(int_res, results=results, total=total, stopped_at=idx + 1)
                    )
                if timed_out:
                    stop_reason = "sequence_timeout"
                    stopped_at = idx + 1
                    break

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
        if stop_reason == "sequence_timeout":
            final_payload["timeout_sec"] = round(eff_timeout, 3)
            final_payload["elapsed_sec"] = round(time.monotonic() - seq_start, 3)
        elif stop_reason == "elevated_window_uipi":
            final_payload["uipi_blocked"] = True
            final_payload["blocked"] = True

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
    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def action_sequence(
        ctx: Context,
        steps: Annotated[
            list[ActionStep],
            Field(
                description=(
                    "Ordered list of 1..15 flat `op` steps to run in one round-trip. "
                    "Examples: "
                    "[{'op':'open','target':'notepad.exe'},{'op':'focus','process':'notepad.exe','timeout_sec':5},{'op':'maximize'},{'op':'paste','text':'hi'}]; "
                    "[{'op':'click','x':500,'y':80},{'op':'hotkey','keys':'ctrl+a'},{'op':'paste','text':'https://example.com'},{'op':'press','keys':'enter'},{'op':'wait_for_change'}]; "
                    "[{'op':'hotkey','keys':'ctrl+c'},{'op':'clipboard_get'}]."
                )
            ),
        ],
        default_delay_ms: int = 120,
        timeout_sec: Annotated[
            float,
            Field(
                description=(
                    f"Overall cooperative wall-clock timeout for the entire sequence in seconds "
                    f"(default {DEFAULT_SEQUENCE_TIMEOUT_SEC:.0f}s, clamped {MIN_SEQUENCE_TIMEOUT_SEC}..{MAX_SEQUENCE_TIMEOUT_SEC:.0f}s)."
                )
            ),
        ] = DEFAULT_SEQUENCE_TIMEOUT_SEC,
        monitor: str = "active",
        window_only: bool = False,
        hwnd: int | None = None,
        screenshot_after: Annotated[
            bool,
            Field(
                description="Capture a settled screenshot after the final step to avoid a separate follow-up `screenshot` call."
            ),
        ] = False,
        after_delay_ms: int = 350,
        grid: bool = False,
    ) -> CallToolResult:
        """PREFERRED default for any 2..15 consecutive desktop actions — batch deterministic UI flows into ONE call (with `screenshot_after=True`) instead of chaining separate mouse/keyboard/window/open/clipboard/wait calls to cut latency and token usage. Supports `open`, `focus` (optional polling `timeout_sec`), `maximize`/`minimize`/`restore`, mouse/curved `drag_path`/`move_path`, guarded `click_ui`/`click_text`, `type`/`press`/`hotkey`/`paste`/`clipboard_set`/`clipboard_get`, and `wait`/`wait_for_change`/`wait_for_ui`/`wait_for_text` with per-step F8/F9/F10/Shift+F10/guide-only/UIPI guards, op-aware delays, and smart-settle `screenshot_after`. Never bury destructive commits (Delete/Send/Pay/Confirm/Uninstall/UAC) inside a blind sequence."""
        app = get_app(ctx)
        return execute_action_sequence(
            app,
            steps,
            default_delay_ms=default_delay_ms,
            timeout_sec=timeout_sec,
            monitor=monitor,
            window_only=window_only,
            hwnd=hwnd,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            grid=grid,
        )
