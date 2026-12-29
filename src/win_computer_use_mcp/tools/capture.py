"""Screen capture and observation MCP tools: screenshot, OCR, UIA inspection, and change polling."""

from __future__ import annotations

import base64
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from ..app import cleanup_and_attach_pending, get_app, json_response
from ..media import capture_screenshot
from ._common import (
    READ_ONLY_ANNOTATIONS,
    format_maybe_screenshot,
    guard_tool_call,
    poll_for_change,
    text_result,
)
from ._labels import label_capture_action


def register_capture_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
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
        blocked = guard_tool_call(app)
        if blocked is not None:
            return text_result(blocked)
        effective_max_w = max_width if max_width > 0 else app.config.screenshot_max_width
        detail = label_capture_action(
            "screenshot",
            window_only=window_only,
            hwnd=hwnd,
            region=region,
        )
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

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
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
        blocked = guard_tool_call(app)
        if blocked is not None:
            return json_response(blocked)
        with app.state.track_working(
            label_capture_action("ocr", query=query),
            hold_sec=app.config.working_hold_sec,
        ):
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

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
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
        blocked = guard_tool_call(app)
        if blocked is not None:
            return json_response(blocked)
        with app.state.track_working(
            label_capture_action("uia", query=query),
            hold_sec=app.config.working_hold_sec,
        ):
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

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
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
        """Poll for a visual change in monitor/window/region and wait until settled; wakes immediately on pause/stop/guidance. When following an action, prefer `action_sequence` with a `wait_for_change` step instead of a separate call."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, cleanup_clips=True)
        if blocked is not None:
            return text_result(blocked)

        with app.state.track_working(
            label_capture_action("wait_for_change"),
            hold_sec=app.config.working_hold_sec,
        ):
            payload, wait_res = poll_for_change(
                app,
                timeout_sec=timeout_sec,
                threshold=threshold,
                settle_ms=settle_ms,
                monitor=monitor,
                hwnd=hwnd,
                window_only=window_only,
                region=region,
                poll_interval_sec=0.1,
            )
            if wait_res is not None:
                return text_result(wait_res)

        return format_maybe_screenshot(
            app,
            payload,
            screenshot_after=screenshot_after,
            after_delay_ms=0,
            monitor=monitor,
            window_only=window_only,
            hwnd=hwnd,
        )
