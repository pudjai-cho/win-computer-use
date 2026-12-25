"""Shared helpers for desktop and sequence tools."""

from __future__ import annotations

import base64
import time
from typing import Any

from mcp.types import CallToolResult, ImageContent, TextContent

from ..app import AppContext, cleanup_and_attach_pending, json_response
from ..media import capture_screenshot, grab_thumbnail, resolve_capture_rect, thumbnail_diff


def format_maybe_screenshot(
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


def poll_for_change(
    app: AppContext,
    *,
    timeout_sec: float = 3.0,
    threshold: float = 0.005,
    settle_ms: int = 250,
    monitor: str = "active",
    hwnd: int | None = None,
    window_only: bool = False,
    region: list[float] | None = None,
    base_thumb: Any = None,
    poll_interval_sec: float = 0.08,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Poll for a visual change and wait until settled; return (result, interrupt_res)."""
    start = time.monotonic()
    min_timeout = 0.15 if base_thumb is not None else 0.2
    deadline = start + max(min_timeout, min(30.0, float(timeout_sec)))
    thresh = max(0.0005, float(threshold))
    settle_sec = max(0.0, min(3.0, float(settle_ms) / 1000.0))

    _, rect, _ = resolve_capture_rect(
        monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
    )
    if base_thumb is None:
        base_thumb = grab_thumbnail(rect)
    last_thumb = base_thumb
    changed = False
    max_diff = 0.0
    last_change_at = 0.0

    while time.monotonic() < deadline:
        wait_res = app.state.interruptible_wait(poll_interval_sec)
        if wait_res.get("status") != "completed":
            wait_res["changed"] = changed
            wait_res["diff_pct"] = round(max_diff * 100.0, 2)
            return (
                {
                    "ok": False,
                    "status": wait_res.get("status", "interrupted"),
                    "changed": changed,
                    "diff_pct": round(max_diff * 100.0, 2),
                    "elapsed_sec": round(time.monotonic() - start, 3),
                },
                wait_res,
            )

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

    return (
        {
            "ok": True,
            "status": "changed" if changed else "timeout",
            "changed": changed,
            "diff_pct": round(max_diff * 100.0, 2),
            "elapsed_sec": round(time.monotonic() - start, 3),
        },
        None,
    )
