"""Desktop control tools: screenshot, OCR, mouse, keyboard, windows, clipboard, launch, UIA, change detection."""

from __future__ import annotations

import base64
import time
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
    json_response,
)
from ..media import capture_screenshot, grab_thumbnail, resolve_capture_rect, thumbnail_diff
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
    show_click_pulse,
    window_op,
)


def _format_maybe_screenshot(
    app: AppContext,
    payload: dict[str, Any],
    *,
    screenshot_after: bool,
    after_delay_ms: int,
    monitor: str,
    window_only: bool = False,
    hwnd: int | None = None,
    grid: bool = False,
) -> CallToolResult:
    if not screenshot_after:
        cleanup_and_attach_pending(payload, app)
        return CallToolResult(
            content=[TextContent(type="text", text=json_response(payload))]
        )
    delay_sec = max(0.0, min(5.0, float(after_delay_ms) / 1000.0))
    if delay_sec >= 0.05:
        wait_res = app.state.interruptible_wait(delay_sec)
        if wait_res.get("status") != "completed":
            payload["after_wait"] = wait_res
            payload["pending_guidance"] = wait_res.get("pending_guidance", [])
            if wait_res.get("instruction"):
                payload["instruction"] = wait_res["instruction"]
            return CallToolResult(
                content=[TextContent(type="text", text=json_response(payload))]
            )
    jpeg_bytes, meta = capture_screenshot(
        monitor=monitor,
        max_width=app.config.screenshot_max_width,
        hwnd=hwnd,
        window_only=window_only,
        grid=grid,
    )
    payload["screenshot_after"] = meta
    cleanup_and_attach_pending(payload, app)
    b64_img = base64.b64encode(jpeg_bytes).decode("ascii")
    return CallToolResult(
        content=[
            ImageContent(type="image", data=b64_img, mime_type="image/jpeg"),
            TextContent(type="text", text=json_response(payload)),
        ]
    )


def register_desktop_tools(mcp: MCPServer) -> None:
    @mcp.tool()
    def screenshot(
        ctx: Context,
        monitor: str = "active",
        draw_cursor: bool = True,
        max_width: int = 1280,
        region: list[float] | None = None,
        hwnd: int | None = None,
        window_only: bool = False,
        grid: bool = False,
    ) -> CallToolResult:
        """Capture monitor, window (`window_only=True` or `hwnd`), or zoomed `region=[x, y, w, h]` JPEG; optional `0..1000` `grid`."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return CallToolResult(
                content=[TextContent(type="text", text=json_response(blocked))]
            )
        ensure_session_active(app)
        effective_max_w = max_width if max_width > 0 else app.config.screenshot_max_width
        detail = "zoom" if region is not None else ("window shot" if (window_only or hwnd) else "screenshot")
        with app.state.track_working(detail, hold_sec=app.config.working_hold_sec):
            jpeg_bytes, meta = capture_screenshot(
                monitor=monitor,
                draw_cursor=draw_cursor,
                max_width=effective_max_w,
                region=region,
                hwnd=hwnd,
                window_only=window_only,
                grid=grid,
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
    def ocr_screen(
        ctx: Context,
        query: str = "",
        monitor: str = "active",
        hwnd: int | None = None,
        window_only: bool = False,
        region: list[float] | None = None,
        max_results: int = 100,
    ) -> str:
        """Run offline Windows 11 WinRT OCR on screen/window/region and return normalized `0..1000` text boxes (or tight `query` matches)."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        with app.state.track_working("ocr", hold_sec=app.config.working_hold_sec):
            result = app.ocr.ocr_capture(
                monitor=monitor,
                hwnd=hwnd,
                window_only=window_only,
                region=region,
                query=query,
                max_results=max_results,
            )
        cleanup_and_attach_pending(result, app)
        return json_response(result)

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
        detect_change: bool = False,
        screenshot_after: bool = False,
        after_delay_ms: int = 350,
        window_only: bool = False,
    ) -> CallToolResult:
        """Perform a DPI-aware mouse action (0..1000 coords) with optional click pulse, change diff, and `screenshot_after`."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action(mutating=True)
        if blocked is not None:
            return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])

        should_diff = bool(detect_change) or action == "scroll"
        before_thumb = None
        diff_rect: dict[str, int] | None = None

        with app.state.track_working(action, hold_sec=app.config.working_hold_sec):
            mon = resolve_monitor(monitor)
            if should_diff:
                _, diff_rect, _ = resolve_capture_rect(monitor=monitor, window_only=window_only)
                try:
                    before_thumb = grab_thumbnail(diff_rect)
                except Exception:
                    before_thumb = None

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
                    return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": "x and y are required for move"}))])
            elif action == "click":
                if app.config.click_feedback:
                    show_click_pulse(px, py, button="left")
                mouse_click("left", clicks=1, modifiers=modifiers)
            elif action == "double_click":
                if app.config.click_feedback:
                    show_click_pulse(px, py, button="left")
                mouse_click("left", clicks=2, modifiers=modifiers)
            elif action == "right_click":
                if app.config.click_feedback:
                    show_click_pulse(px, py, button="right")
                mouse_click("right", clicks=1, modifiers=modifiers)
            elif action == "middle_click":
                if app.config.click_feedback:
                    show_click_pulse(px, py, button="middle")
                mouse_click("middle", clicks=1, modifiers=modifiers)
            elif action == "drag":
                if x is None or y is None or x2 is None or y2 is None:
                    return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": "x, y, x2, y2 are required for drag"}))])
                px2, py2 = normalized_to_screen(x2, y2, mon)
                mouse_drag(px, py, px2, py2, duration_ms=duration_ms, modifiers=modifiers)
                result["end_screen_pos"] = {"x": px2, "y": py2}
                result["end_normalized_pos"] = {"x": x2, "y": y2}
            elif action == "scroll":
                mouse_scroll(delta_y=scroll_delta, delta_x=scroll_x)
                result["scroll_delta"] = scroll_delta
                result["scroll_x"] = scroll_x
            else:
                return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": f"Unknown mouse action: {action!r}"}))])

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

        return _format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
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
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action(mutating=True)
        if blocked is not None:
            return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])

        with app.state.track_working(action, hold_sec=app.config.working_hold_sec):
            if action == "type":
                keyboard_type(text)
                result: dict[str, Any] = {"ok": True, "action": "type", "length": len(text)}
            elif action == "press":
                if not keys:
                    return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": "keys is required for press"}))])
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
                    return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": "keys is required for hotkey"}))])
                keyboard_hotkey(keys)
                result = {"ok": True, "action": "hotkey", "keys": keys}
            else:
                return CallToolResult(content=[TextContent(type="text", text=json_response({"ok": False, "error": f"Unknown keyboard action: {action!r}"}))])

        return _format_maybe_screenshot(
            app,
            result,
            screenshot_after=screenshot_after,
            after_delay_ms=after_delay_ms,
            monitor=monitor,
            window_only=window_only,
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
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])
            ensure_session_active(app)
            cleanup_read_clips(app)
            blocked = app.state.guard_action(mutating=(action != "focus"))
            if blocked is not None:
                return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])
            with app.state.track_working(f"window {action}", hold_sec=app.config.working_hold_sec):
                result = window_op(action=action, hwnd=hwnd, title=title, process=process)
            target_hwnd = (
                int(result["window"]["hwnd"])
                if result.get("ok") and isinstance(result.get("window"), dict) and result["window"].get("hwnd")
                else hwnd
            )
            return _format_maybe_screenshot(
                app,
                result,
                screenshot_after=screenshot_after,
                after_delay_ms=after_delay_ms,
                monitor="active",
                window_only=window_only,
                hwnd=target_hwnd if window_only else None,
            )

        result = window_op(action=action, hwnd=hwnd, title=title, process=process)
        cleanup_and_attach_pending(result, app)
        return CallToolResult(content=[TextContent(type="text", text=json_response(result))])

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
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return json_response(blocked)
            ensure_session_active(app)
            cleanup_read_clips(app)
            blocked = app.state.guard_action(mutating=True)
            if blocked is not None:
                return json_response(blocked)
            detail = "clipboard set" if action == "set" else "paste"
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
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        cleanup_read_clips(app)
        blocked = app.state.guard_action(mutating=True)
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
        max_depth: int = 8,
        max_elements: int = 80,
        interactive_only: bool = True,
        query: str = "",
    ) -> str:
        """Inspect active window controls via wrapper-aware Windows UI Automation (0..1000 boxes); supports `query` filter."""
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
                query=query,
            )
        cleanup_and_attach_pending(result, app)
        return json_response(result)

    @mcp.tool()
    def wait_for_change(
        ctx: Context,
        timeout_sec: float = 3.0,
        threshold: float = 0.005,
        settle_ms: int = 250,
        monitor: str = "active",
        hwnd: int | None = None,
        window_only: bool = False,
        region: list[float] | None = None,
        screenshot_after: bool = False,
    ) -> CallToolResult:
        """Poll for a visual change in monitor/window/region and wait until settled; wakes immediately on pause/stop/guidance."""
        app = get_app(ctx)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return CallToolResult(content=[TextContent(type="text", text=json_response(blocked))])
        ensure_session_active(app)
        cleanup_read_clips(app)

        start = time.monotonic()
        deadline = start + max(0.2, min(30.0, float(timeout_sec)))
        thresh = max(0.0005, float(threshold))
        settle_sec = max(0.0, min(3.0, float(settle_ms) / 1000.0))

        with app.state.track_working("waiting for change", hold_sec=app.config.working_hold_sec):
            _, rect, _ = resolve_capture_rect(
                monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
            )
            base_thumb = grab_thumbnail(rect)
            last_thumb = base_thumb
            changed = False
            max_diff = 0.0
            last_change_at = 0.0

            while time.monotonic() < deadline:
                wait_res = app.state.interruptible_wait(0.1)
                if wait_res.get("status") != "completed":
                    wait_res["changed"] = changed
                    wait_res["diff_pct"] = round(max_diff * 100.0, 2)
                    return CallToolResult(content=[TextContent(type="text", text=json_response(wait_res))])

                cur = grab_thumbnail(rect)
                diff_base = thumbnail_diff(base_thumb, cur)
                diff_step = thumbnail_diff(last_thumb, cur)
                last_thumb = cur
                now = time.monotonic()

                if diff_base >= thresh:
                    changed = True
                    max_diff = max(max_diff, diff_base)
                    if last_change_at == 0.0 or diff_step >= (thresh * 0.5):
                        last_change_at = now
                    if (now - last_change_at) >= settle_sec:
                        break

        payload: dict[str, Any] = {
            "ok": True,
            "status": "changed" if changed else "timeout",
            "changed": changed,
            "diff_pct": round(max_diff * 100.0, 2),
            "elapsed_sec": round(time.monotonic() - start, 3),
        }
        return _format_maybe_screenshot(
            app,
            payload,
            screenshot_after=screenshot_after,
            after_delay_ms=0,
            monitor=monitor,
            window_only=window_only,
            hwnd=hwnd,
        )
