"""Desktop input and window MCP tools: mouse, keyboard, window, clipboard, and shell launch."""

from __future__ import annotations

import time
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult

from ..app import cleanup_and_attach_pending, get_app, json_response
from ..media import grab_thumbnail, resolve_capture_rect, thumbnail_diff
from ..win32 import (
    get_clipboard_text,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    open_target as win32_open_target,
    paste_text,
    set_clipboard_text,
    window_op,
)
from ._common import (
    execute_mouse_op,
    format_maybe_screenshot,
    guard_tool_call,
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
    @mcp.tool()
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
        x: float | None = None,
        y: float | None = None,
        x2: float | None = None,
        y2: float | None = None,
        points: list[list[float]] | None = None,
        curve: Literal["spline", "polyline", "bezier", "arc"] = "spline",
        closed: bool = False,
        radius: float | None = None,
        radius_y: float | None = None,
        start_angle: float = 0.0,
        end_angle: float = 360.0,
        steps: int | None = None,
        button: Literal["left", "right", "middle"] = "left",
        scroll_delta: int = 0,
        scroll_x: int = 0,
        modifiers: list[str] | None = None,
        monitor: str = "active",
        end_monitor: str | None = None,
        duration_ms: int | None = None,
        detect_change: bool = False,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        window_only: bool = False,
    ) -> CallToolResult:
        """Perform a DPI-aware mouse action (0..1000 coords; `drag_path`/`move_path` support `spline`, `polyline`, `bezier`, `arc`; optional `end_monitor` for cross-monitor drag) with click pulse, change diff, and `screenshot_after`."""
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
                points=points,
                curve=curve,
                closed=closed,
                radius=radius,
                radius_y=radius_y,
                start_angle=start_angle,
                end_angle=end_angle,
                steps=steps,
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
                return text_result({"ok": False, "error": err})

            result: dict[str, Any] = {
                "ok": True,
                "action": action,
                "monitor_index": mon["index"],
                **fields,
            }

            if should_diff and before_thumb is not None and diff_rect is not None:
                if action == "scroll":
                    time.sleep(0.12)
                try:
                    after_thumb = grab_thumbnail(diff_rect)
                    diff_val = thumbnail_diff(before_thumb, after_thumb)
                    result["screen_changed"] = diff_val >= 0.004
                    result["diff_pct"] = round(diff_val * 100.0, 2)
                except Exception:
                    pass

        return format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
            before_thumb=before_thumb,
        )

    @mcp.tool()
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
    ) -> CallToolResult:
        """Type Unicode text, press a key (repeat 1..50), or trigger paced hotkeys; optional `screenshot_after`."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
        if blocked is not None:
            return text_result(blocked)

        before_thumb = None
        with app.state.track_working(
            label_keyboard_action(action, keys=keys, repeat=repeat),
            hold_sec=app.config.working_hold_sec,
        ):
            if screenshot_after and after_delay_ms > 0:
                before_thumb = _try_grab_before_thumb(monitor=monitor, window_only=window_only)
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

        return format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
            before_thumb=before_thumb,
        )

    @mcp.tool()
    def window_action(
        ctx: Context,
        action: Literal["list", "focus", "minimize", "maximize", "restore", "close"],
        title: str = "",
        process: str = "",
        hwnd: int | None = None,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        window_only: bool = False,
    ) -> CallToolResult:
        """List visible apps (with `process_name`/`class_name`) or focus/manage one by `title`, `process`, or `hwnd`."""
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
                before_thumb=before_thumb,
            )

        result = window_op(action=action, hwnd=hwnd, title=title, process=process)
        cleanup_and_attach_pending(result, app)
        return text_result(result)

    @mcp.tool()
    def clipboard_action(
        ctx: Context,
        action: Literal["get", "set", "paste"],
        text: str = "",
        max_chars: int = 20000,
    ) -> str:
        """Read clipboard text for exact context ('get'), write text ('set'), or set + Ctrl+V ('paste')."""
        app = get_app(ctx)
        if action == "get":
            result = get_clipboard_text(max_chars=max_chars)
        elif action in ("set", "paste"):
            blocked = guard_tool_call(app, mutating=True, cleanup_clips=True)
            if blocked is not None:
                return json_response(blocked)
            detail = label_clipboard_action(action)
            with app.state.track_working(detail, hold_sec=app.config.working_hold_sec):
                result = set_clipboard_text(text) if action == "set" else paste_text(text)
        else:
            result = {"ok": False, "error": f"Unknown clipboard action: {action!r}"}
        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def open_target(ctx: Context, target: str, args: str = "") -> str:
        """Launch an app, file, folder, or URL directly via Windows ShellExecute (faster than Win+R)."""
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
