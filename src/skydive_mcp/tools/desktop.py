"""Desktop computer-use tools (screen, mouse, keyboard, windows, clipboard, launcher, UIA)."""

from __future__ import annotations

import base64
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from ..app import (
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
    json_response,
)
from ..media import capture_screenshot
from ..win32 import (
    get_clipboard_text,
    get_cursor_pos,
    keyboard_hotkey,
    keyboard_press,
    keyboard_type,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_scroll,
    normalized_to_screen,
    open_target as win32_open_target,
    paste_text,
    resolve_monitor,
    set_clipboard_text,
    window_op,
)


def register_desktop_tools(mcp: MCPServer) -> None:
    @mcp.tool()
    def screenshot(
        ctx: Context,
        monitor: str = "active",
        draw_cursor: bool = True,
        max_width: int = 1280,
        region: list[float] | None = None,
    ) -> CallToolResult:
        """Capture a Windows desktop screenshot (JPEG) with optional zoomed `region=[x, y, width, height]` (0..1000)."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return CallToolResult(
                content=[TextContent(type="text", text=json_response(blocked))]
            )
        ensure_session_active(app)
        effective_max_w = max_width if max_width > 0 else app.config.screenshot_max_width
        detail = "zoom" if region is not None else "screenshot"
        with app.state.track_working(detail, hold_sec=app.config.working_hold_sec):
            jpeg_bytes, meta = capture_screenshot(
                monitor=monitor,
                draw_cursor=draw_cursor,
                max_width=effective_max_w,
                region=region,
            )
        payload: dict[str, Any] = {"ok": True, **meta, "state": app.state.snapshot()}
        cleanup_and_attach_pending(payload, app)
        b64_img = base64.b64encode(jpeg_bytes).decode("ascii")
        return CallToolResult(
            content=[
                ImageContent(type="image", data=b64_img, mime_type="image/jpeg"),
                TextContent(type="text", text=json_response(payload)),
            ]
        )

    @mcp.tool()
    def mouse_action(
        ctx: Context,
        action: Literal["move", "click", "double_click", "right_click", "middle_click", "drag", "scroll"],
        x: float | None = None,
        y: float | None = None,
        x2: float | None = None,
        y2: float | None = None,
        scroll_delta: int = 0,
        scroll_x: int = 0,
        modifiers: list[str] | None = None,
        monitor: str = "active",
        duration_ms: int = 180,
    ) -> str:
        """Perform a DPI-aware mouse action using normalized 0..1000 coords, optional modifiers, and H/V scroll."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action()
        if blocked is not None:
            return json_response(blocked)

        with app.state.track_working(action, hold_sec=app.config.working_hold_sec):
            mon = resolve_monitor(monitor)
            result: dict[str, Any] = {"ok": True, "action": action, "monitor_index": mon["index"]}
            if x is not None and y is not None:
                px, py = normalized_to_screen(x, y, mon)
                mouse_move(px, py)
                result["screen_pos"] = {"x": px, "y": py}
                result["normalized_pos"] = {"x": x, "y": y}
            else:
                px, py = get_cursor_pos()

            if modifiers:
                result["modifiers"] = modifiers

            if action == "move":
                if x is None or y is None:
                    return json_response({"ok": False, "error": "x and y are required for move"})
            elif action == "click":
                mouse_click("left", clicks=1, modifiers=modifiers)
            elif action == "double_click":
                mouse_click("left", clicks=2, modifiers=modifiers)
            elif action == "right_click":
                mouse_click("right", clicks=1, modifiers=modifiers)
            elif action == "middle_click":
                mouse_click("middle", clicks=1, modifiers=modifiers)
            elif action == "drag":
                if x is None or y is None or x2 is None or y2 is None:
                    return json_response({"ok": False, "error": "x, y, x2, y2 are required for drag"})
                px2, py2 = normalized_to_screen(x2, y2, mon)
                mouse_drag(px, py, px2, py2, duration_ms=duration_ms, modifiers=modifiers)
                result["end_screen_pos"] = {"x": px2, "y": py2}
                result["end_normalized_pos"] = {"x": x2, "y": y2}
            elif action == "scroll":
                mouse_scroll(delta_y=scroll_delta, delta_x=scroll_x)
                result["scroll_delta"] = scroll_delta
                result["scroll_x"] = scroll_x
            else:
                return json_response({"ok": False, "error": f"Unknown mouse action: {action!r}"})

        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def keyboard_action(
        ctx: Context,
        action: Literal["type", "press", "hotkey"],
        text: str = "",
        keys: str = "",
        repeat: int = 1,
    ) -> str:
        """Type Unicode text, press a key (with optional repeat 1..50), or trigger paced hotkeys (supports ctrl+-, ctrl++)."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action()
        if blocked is not None:
            return json_response(blocked)

        with app.state.track_working(action, hold_sec=app.config.working_hold_sec):
            if action == "type":
                keyboard_type(text)
                result: dict[str, Any] = {"ok": True, "action": "type", "length": len(text)}
            elif action == "press":
                if not keys:
                    return json_response({"ok": False, "error": "keys is required for press"})
                sent = keyboard_press(
                    keys,
                    repeat=repeat,
                    should_stop=lambda: (
                        app.state.paused
                        or app.state.cancelled_by_user
                        or app.state.recording_mode is not None
                        or app.state.encoding_in_progress
                    ),
                )
                result = {"ok": True, "action": "press", "keys": keys, "repeat_sent": sent}
            elif action == "hotkey":
                if not keys:
                    return json_response({"ok": False, "error": "keys is required for hotkey"})
                keyboard_hotkey(keys)
                result = {"ok": True, "action": "hotkey", "keys": keys}
            else:
                return json_response({"ok": False, "error": f"Unknown keyboard action: {action!r}"})

        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def window_action(
        ctx: Context,
        action: Literal["list", "focus", "minimize", "maximize", "restore", "close"],
        title: str = "",
        hwnd: int | None = None,
    ) -> str:
        """List visible Windows apps or focus/minimize/maximize/restore/close one by title substring or hwnd."""
        app = get_app(ctx)
        if action != "list":
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return json_response(blocked)
            ensure_session_active(app)
            cleanup_read_clips(app)
            blocked = app.state.guard_action()
            if blocked is not None:
                return json_response(blocked)
            with app.state.track_working(f"window {action}", hold_sec=app.config.working_hold_sec):
                result = window_op(action=action, hwnd=hwnd, title=title)
        else:
            result = window_op(action=action, hwnd=hwnd, title=title)
        cleanup_and_attach_pending(result, app)
        return json_response(result)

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
        elif action == "set":
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return json_response(blocked)
            ensure_session_active(app)
            cleanup_read_clips(app)
            blocked = app.state.guard_action()
            if blocked is not None:
                return json_response(blocked)
            with app.state.track_working("clipboard set", hold_sec=app.config.working_hold_sec):
                result = set_clipboard_text(text)
        elif action == "paste":
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return json_response(blocked)
            ensure_session_active(app)
            cleanup_read_clips(app)
            blocked = app.state.guard_action()
            if blocked is not None:
                return json_response(blocked)
            with app.state.track_working("paste", hold_sec=app.config.working_hold_sec):
                result = paste_text(text)
        else:
            result = {"ok": False, "error": f"Unknown clipboard action: {action!r}"}
        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def open_target(ctx: Context, target: str, args: str = "") -> str:
        """Launch an app, file, folder, or URL directly via Windows ShellExecute (faster than Win+R)."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action()
        if blocked is not None:
            return json_response(blocked)
        with app.state.track_working("open", hold_sec=app.config.working_hold_sec):
            result = win32_open_target(target=target, args=args)
        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def inspect_ui(
        ctx: Context,
        monitor: str = "active",
        hwnd: int | None = None,
        max_depth: int = 4,
        max_elements: int = 80,
        interactive_only: bool = True,
    ) -> str:
        """Inspect active window controls via Windows UI Automation, returning normalized 0..1000 boxes."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        with app.state.track_working("inspect UI", hold_sec=app.config.working_hold_sec):
            result = app.uia.inspect(
                monitor=monitor,
                hwnd=hwnd,
                max_depth=max_depth,
                max_elements=max_elements,
                interactive_only=interactive_only,
            )
        cleanup_and_attach_pending(result, app)
        return json_response(result)
