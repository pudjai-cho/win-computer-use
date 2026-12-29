"""Desktop input and window MCP tools: mouse, keyboard, window, clipboard, and shell launch."""

from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult
from pydantic import Field

from ..app import cleanup_and_attach_pending, get_app, json_response
from ..media import grab_thumbnail, resolve_capture_rect, thumbnail_diff
from ..win32 import (
    SendInputError,
    get_clipboard_text,
    get_foreground_hwnd,
    get_window_process_name,
    get_window_title,
    is_window_uipi_blocked,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    paste_text,
    set_clipboard_text,
    window_op,
)
from ..win32 import open_target as win32_open_target
from ._common import (
    DESKTOP_MUTATING_ANNOTATIONS,
    PathSpec,
    build_send_input_error,
    build_uipi_error,
    execute_mouse_op,
    format_maybe_screenshot,
    guard_tool_call,
    poll_for_change,
    text_result,
)
from ._labels import (
    label_clipboard_action,
    label_keyboard_action,
    label_mouse_action,
    label_open_target,
    label_window_action,
)


def _try_grab_before_thumb(
    *,
    monitor: str = "active",
    window_only: bool = False,
    hwnd: int | None = None,
) -> Any:
    try:
        _, rect, _ = resolve_capture_rect(monitor=monitor, hwnd=hwnd, window_only=window_only)
        return grab_thumbnail(rect)
    except Exception:
        return None


def register_input_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def mouse_action(
        ctx: Context,
        action: Literal[
            "move",
            "click",
            "double_click",
            "right_click",
            "middle_click",
            "drag",
            "drag_path",
            "move_path",
            "scroll",
        ],
        x: Annotated[float | None, Field(description="Start/target X in 0..1000 monitor-normalized coords (arc center X for curve='arc').")] = None,
        y: Annotated[float | None, Field(description="Start/target Y in 0..1000 monitor-normalized coords (arc center Y for curve='arc').")] = None,
        x2: Annotated[float | None, Field(description="End X for straight drag (0..1000 normalized).")] = None,
        y2: Annotated[float | None, Field(description="End Y for straight drag (0..1000 normalized).")] = None,
        points: Annotated[
            list[list[float]] | None,
            Field(description="List of [x, y] waypoints/control points (0..1000) for drag_path/move_path with spline, polyline, or bezier."),
        ] = None,
        curve: Annotated[
            Literal["spline", "polyline", "bezier", "arc"],
            Field(description="Path curve mode: 'spline' (Catmull-Rom through points), 'polyline', 'bezier', or 'arc' (circle/ellipse)."),
        ] = "spline",
        closed: Annotated[bool, Field(description="Close spline, polyline, or bezier path back to the first point.")] = False,
        radius: Annotated[
            float | None,
            Field(description="Arc horizontal/circle radius in 0..1000 units; when radius_y is omitted, scales by min(width, height) for a round circle."),
        ] = None,
        radius_y: Annotated[
            float | None,
            Field(description="Optional vertical radius (0..1000) to draw an ellipse instead of a circle."),
        ] = None,
        start_angle: Annotated[float, Field(description="Arc start angle in degrees (0=right, 90=down).")] = 0.0,
        end_angle: Annotated[float, Field(description="Arc end angle in degrees (positive sweep is clockwise).")] = 360.0,
        steps: Annotated[int | None, Field(description="Optional sample count (>=2) along the curve; auto-scaled when omitted.")] = None,
        button: Annotated[Literal["left", "right", "middle"], Field(description="Mouse button for drag or drag_path.")] = "left",
        scroll_delta: int = 0,
        scroll_x: int = 0,
        modifiers: list[str] | None = None,
        monitor: Annotated[str, Field(description="Monitor selector ('active', 'primary', 'all', or '1'/'2'/...).")] = "active",
        end_monitor: Annotated[str | None, Field(description="Optional target monitor selector for cross-monitor drag.")] = None,
        duration_ms: Annotated[int | None, Field(description="Stroke duration in ms (defaults: 180 drag, 400 drag_path/move_path).")] = None,
        detect_change: bool = False,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        window_only: bool = False,
        grid: bool = False,
    ) -> CallToolResult:
        """Perform a single DPI-aware mouse action (0..1000 coords; `drag_path`/`move_path` support `spline`, `polyline`, `bezier`, `arc`; optional `end_monitor` for cross-monitor drag) with hover settle, click dwell, click pulse, post-render change diff, `screenshot_after`, and optional `grid`. For 2+ consecutive actions, prefer `action_sequence`."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
        if blocked is not None:
            return text_result(blocked)

        should_diff = bool(detect_change) or action == "scroll"
        want_before_thumb = should_diff or (screenshot_after and after_delay_ms > 0)
        before_thumb = None
        diff_rect: dict[str, int] | None = None

        with app.state.track_working(
            label_mouse_action(action, scroll_delta=scroll_delta, scroll_x=scroll_x, curve=curve),
            hold_sec=app.config.working_hold_sec,
        ):
            if want_before_thumb:
                try:
                    _, diff_rect, _ = resolve_capture_rect(monitor=monitor, window_only=window_only)
                    before_thumb = grab_thumbnail(diff_rect)
                except Exception:
                    before_thumb = None
                    diff_rect = None

            fields, mon, err = execute_mouse_op(
                action,
                x=x,
                y=y,
                x2=x2,
                y2=y2,
                path=PathSpec(
                    points=points,
                    curve=curve,
                    closed=closed,
                    radius=radius,
                    radius_y=radius_y,
                    start_angle=start_angle,
                    end_angle=end_angle,
                    steps=steps,
                ),
                button=button,
                scroll_delta=scroll_delta,
                scroll_x=scroll_x,
                modifiers=modifiers,
                duration_ms=duration_ms,
                monitor=monitor,
                end_monitor=end_monitor,
                click_feedback=app.config.click_feedback,
                should_stop=app.state.should_stop_input,
            )
            if err is not None:
                err_payload: dict[str, Any] = {"ok": False, "error": err}
                for key in ("reason", "uipi_blocked", "hwnd", "title", "process_name", "winerror"):
                    if key in fields:
                        err_payload[key] = fields[key]
                if fields.get("uipi_blocked"):
                    err_payload["blocked"] = True
                cleanup_and_attach_pending(err_payload, app)
                return text_result(err_payload)

            result: dict[str, Any] = {
                "ok": True,
                "action": action,
                "monitor_index": mon["index"],
                **fields,
            }

            defer_diff_to_screenshot = bool(
                should_diff
                and screenshot_after
                and after_delay_ms >= 50
                and before_thumb is not None
            )
            if (
                should_diff
                and before_thumb is not None
                and diff_rect is not None
                and not defer_diff_to_screenshot
            ):
                if action == "scroll":
                    time.sleep(0.12)
                    try:
                        after_thumb = grab_thumbnail(diff_rect)
                        diff_val = thumbnail_diff(before_thumb, after_thumb)
                        result["screen_changed"] = diff_val >= 0.004
                        result["diff_pct"] = round(diff_val * 100.0, 2)
                    except Exception:
                        pass
                else:
                    try:
                        change_res, wait_res = poll_for_change(
                            app,
                            timeout_sec=0.35,
                            threshold=0.004,
                            settle_ms=80,
                            monitor=monitor,
                            window_only=window_only,
                            base_thumb=before_thumb,
                            poll_interval_sec=0.04,
                        )
                        if wait_res is not None:
                            result["after_wait"] = wait_res
                            result["pending_guidance"] = wait_res.get("pending_guidance", [])
                            if wait_res.get("instruction"):
                                result["instruction"] = wait_res["instruction"]
                            return text_result(result)
                        result["screen_changed"] = bool(change_res["changed"])
                        result["diff_pct"] = change_res["diff_pct"]
                    except Exception:
                        pass

        return format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
            grid=grid,
            before_thumb=before_thumb,
            populate_change_fields=defer_diff_to_screenshot,
        )

    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def keyboard_action(
        ctx: Context,
        action: Literal["type", "press", "hotkey"],
        text: str = "",
        keys: str = "",
        repeat: int = 1,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        monitor: str = "active",
        window_only: bool = False,
        grid: bool = False,
    ) -> CallToolResult:
        """Type Unicode text, press a key (repeat 1..50), or trigger paced hotkeys; optional `screenshot_after` and `grid`. For 2+ consecutive actions (e.g. click + type + Enter, or hotkey + paste), prefer `action_sequence`."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
        if blocked is not None:
            return text_result(blocked)

        fg = int(get_foreground_hwnd() or 0)
        if fg and is_window_uipi_blocked(fg):
            uipi_err = build_uipi_error(
                fg,
                title=get_window_title(fg),
                process_name=get_window_process_name(fg),
            )
            cleanup_and_attach_pending(uipi_err, app)
            return text_result(uipi_err)

        before_thumb = None
        with app.state.track_working(
            label_keyboard_action(action, keys=keys, repeat=repeat),
            hold_sec=app.config.working_hold_sec,
        ):
            if screenshot_after and after_delay_ms > 0:
                before_thumb = _try_grab_before_thumb(monitor=monitor, window_only=window_only)
            try:
                if action == "type":
                    typed = keyboard_type(text, should_stop=app.state.should_stop_input)
                    result: dict[str, Any] = {"ok": True, "action": "type", "length": len(text), "typed": typed}
                elif action == "press":
                    if not keys:
                        return text_result({"ok": False, "error": "keys is required for press"})
                    sent = keyboard_press(
                        keys,
                        repeat=repeat,
                        should_stop=app.state.should_stop_input,
                    )
                    result = {"ok": True, "action": "press", "keys": keys, "repeat_sent": sent}
                elif action == "hotkey":
                    if not keys:
                        return text_result({"ok": False, "error": "keys is required for hotkey"})
                    keyboard_hotkey(keys)
                    result = {"ok": True, "action": "hotkey", "keys": keys}
                else:
                    return text_result({"ok": False, "error": f"Unknown keyboard action: {action!r}"})
            except SendInputError as exc:
                send_err = build_send_input_error(exc)
                cleanup_and_attach_pending(send_err, app)
                return text_result(send_err)

        return format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
            grid=grid,
            before_thumb=before_thumb,
        )

    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def window_action(
        ctx: Context,
        action: Literal["list", "focus", "minimize", "maximize", "restore", "close"],
        title: str = "",
        process: str = "",
        hwnd: int | None = None,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        window_only: bool = False,
        grid: bool = False,
    ) -> CallToolResult:
        """List visible apps (with `process_name`/`class_name`) or focus/manage one by `title`, `process`, or `hwnd`; optional `screenshot_after` and `grid`. When chaining `focus`/`maximize`/`minimize`/`restore` with other actions, prefer `action_sequence`."""
        app = get_app(ctx)
        if action != "list":
            blocked = guard_tool_call(app, mutating=(action != "focus"), cleanup_clips=True)
            if blocked is not None:
                return text_result(blocked)
            before_thumb = None
            with app.state.track_working(
                label_window_action(action, title=title, process=process, hwnd=hwnd),
                hold_sec=app.config.working_hold_sec,
            ):
                if screenshot_after and after_delay_ms > 0:
                    before_thumb = _try_grab_before_thumb(
                        monitor="active", window_only=window_only, hwnd=hwnd if window_only else None
                    )
                result = window_op(action=action, hwnd=hwnd, title=title, process=process)
            target_hwnd = (
                int(result["window"]["hwnd"])
                if result.get("ok") and isinstance(result.get("window"), dict) and result["window"].get("hwnd")
                else hwnd
            )
            return format_maybe_screenshot(
                app,
                result,
                screenshot_after=screenshot_after,
                after_delay_ms=after_delay_ms,
                monitor="active",
                window_only=window_only,
                hwnd=target_hwnd if window_only else None,
                grid=grid,
                before_thumb=before_thumb,
            )

        blocked = guard_tool_call(app)
        if blocked is not None:
            return text_result(blocked)
        result = window_op(action=action, hwnd=hwnd, title=title, process=process)
        cleanup_and_attach_pending(result, app)
        return text_result(result)

    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def clipboard_action(
        ctx: Context,
        action: Literal["get", "set", "paste"],
        text: str = "",
        max_chars: int = 20000,
    ) -> str:
        """Read clipboard text for exact context ('get'), write text ('set'), or 'paste' (set + Ctrl+V, or Ctrl+V existing clipboard when text is empty). When chaining copy/paste with other actions, prefer `action_sequence` (`clipboard_get`, `clipboard_set`, `paste`)."""
        app = get_app(ctx)
        if action == "get":
            blocked = guard_tool_call(app, mutating=False)
            if blocked is not None:
                return json_response(blocked)
            result = get_clipboard_text(max_chars=max_chars)
        elif action in ("set", "paste"):
            blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
            if blocked is not None:
                return json_response(blocked)
            if action == "paste":
                fg = int(get_foreground_hwnd() or 0)
                if fg and is_window_uipi_blocked(fg):
                    uipi_err = build_uipi_error(
                        fg,
                        title=get_window_title(fg),
                        process_name=get_window_process_name(fg),
                    )
                    cleanup_and_attach_pending(uipi_err, app)
                    return json_response(uipi_err)
            detail = label_clipboard_action(action)
            with app.state.track_working(detail, hold_sec=app.config.working_hold_sec):
                if action == "set":
                    result = set_clipboard_text(text)
                elif text:
                    result = paste_text(text)
                else:
                    try:
                        keyboard_hotkey("ctrl+v")
                        result = {"ok": True, "action": "paste", "from_clipboard": True}
                    except SendInputError as exc:
                        result = build_send_input_error(exc)
        else:
            result = {"ok": False, "error": f"Unknown clipboard action: {action!r}"}
        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool(annotations=DESKTOP_MUTATING_ANNOTATIONS)
    def open_target(ctx: Context, target: str, args: str = "") -> str:
        """Launch an app, file, folder, or URL directly via Windows ShellExecute (faster than Win+R). When following a launch with focus/maximize/input, prefer `action_sequence` with `op='open'` + `op='focus'` (`timeout_sec`)."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
        if blocked is not None:
            return json_response(blocked)
        with app.state.track_working(
            label_open_target(target),
            hold_sec=app.config.working_hold_sec,
        ):
            result = win32_open_target(target=target, args=args)
        cleanup_and_attach_pending(result, app)
        return json_response(result)
