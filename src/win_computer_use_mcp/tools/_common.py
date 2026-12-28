"""Shared helpers for desktop, capture, input, session, and sequence tools."""

from __future__ import annotations

import base64
import time
from typing import Any

from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    json_response,
)
from ..media import capture_screenshot, grab_thumbnail, resolve_capture_rect, thumbnail_diff
from ..win32 import SendInputError
from ._mouse_exec import MouseOps, PathSpec, execute_mouse_op, validate_path_params

__all__ = [
    "DESKTOP_MUTATING_ANNOTATIONS",
    "MouseOps",
    "NON_DESTRUCTIVE_EFFECT_ANNOTATIONS",
    "PathSpec",
    "READ_ONLY_ANNOTATIONS",
    "SESSION_CONTROL_ANNOTATIONS",
    "build_send_input_error",
    "build_uipi_error",
    "execute_mouse_op",
    "format_maybe_screenshot",
    "guard_tool_call",
    "poll_for_change",
    "text_result",
    "validate_path_params",
]


def build_uipi_error(
    hwnd: int,
    *,
    title: str = "",
    process_name: str = "",
) -> dict[str, Any]:
    """Build a consistent structured error payload for UIPI-protected elevated windows."""
    label = title or process_name or f"hwnd={hwnd}"
    return {
        "ok": False,
        "blocked": True,
        "reason": "elevated_window_uipi",
        "uipi_blocked": True,
        "hwnd": int(hwnd),
        "title": title,
        "process_name": process_name,
        "error": (
            f"Target window {label!r} is running elevated (Administrator); "
            "Windows UIPI blocks input from this non-elevated MCP server. "
            "Ask the user to interact with it or restart the host elevated."
        ),
    }


def build_send_input_error(exc: SendInputError) -> dict[str, Any]:
    """Build a structured error payload from a Win32 SendInputError."""
    payload: dict[str, Any] = {
        "ok": False,
        "error": str(exc),
        "reason": "elevated_window_uipi" if exc.uipi_blocked else "send_input_failed",
        "uipi_blocked": exc.uipi_blocked,
        "winerror": exc.winerror,
    }
    if exc.uipi_blocked:
        payload["blocked"] = True
    return payload

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
SESSION_CONTROL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
NON_DESTRUCTIVE_EFFECT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
DESKTOP_MUTATING_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)


def text_result(payload: dict[str, Any]) -> CallToolResult:
    """Wrap a JSON-serializable dict payload in a single-text CallToolResult."""
    return CallToolResult(
        content=[TextContent(type="text", text=json_response(payload))]
    )


def guard_tool_call(
    app: AppContext,
    *,
    mutating: bool | None = None,
    cleanup_clips: bool = False,
    check_guidance: bool = True,
) -> dict[str, Any] | None:
    """Run the standard cancel check, session activation, optional clip cleanup, and action/guidance guard."""
    blocked = app.state.cancel_blocker()
    if blocked is not None:
        return blocked
    ensure_session_active(app)
    if cleanup_clips:
        cleanup_read_clips(app)
    if mutating is not None:
        return app.state.guard_action(mutating=mutating)
    if check_guidance:
        return app.state.guard_guidance_only()
    return None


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
    before_thumb: Any = None,
    settle_ms: int = 120,
    populate_change_fields: bool = False,
) -> CallToolResult:
    if not screenshot_after:
        cleanup_and_attach_pending(payload, app)
        return text_result(payload)
    delay_sec = max(0.0, min(5.0, float(after_delay_ms) / 1000.0))
    if delay_sec >= 0.05 and before_thumb is not None:
        change_res, wait_res = poll_for_change(
            app,
            timeout_sec=max(0.15, min(1.5, float(after_delay_ms) / 1000.0)),
            threshold=0.004,
            settle_ms=settle_ms,
            monitor=monitor,
            hwnd=hwnd,
            window_only=window_only,
            base_thumb=before_thumb,
            poll_interval_sec=0.05,
        )
        if wait_res is not None:
            payload["after_wait"] = wait_res
            payload["pending_guidance"] = wait_res.get("pending_guidance", [])
            if wait_res.get("instruction"):
                payload["instruction"] = wait_res["instruction"]
            return text_result(payload)
        if populate_change_fields:
            payload["screen_changed"] = bool(change_res["changed"])
            payload["diff_pct"] = change_res["diff_pct"]
    elif delay_sec >= 0.05:
        wait_res = app.state.interruptible_wait(delay_sec)
        if wait_res.get("status") != "completed":
            payload["after_wait"] = wait_res
            payload["pending_guidance"] = wait_res.get("pending_guidance", [])
            if wait_res.get("instruction"):
                payload["instruction"] = wait_res["instruction"]
            return text_result(payload)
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
    max_deadline: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Poll for a visual change and wait until settled; return (result, interrupt_res)."""
    start = time.monotonic()
    min_timeout = 0.15 if base_thumb is not None else 0.2
    deadline = start + max(min_timeout, min(30.0, float(timeout_sec)))
    if max_deadline is not None:
        deadline = min(deadline, max_deadline)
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
    max_settle_ext = 0.0 if max_deadline is not None else min(0.3, settle_sec)

    while True:
        now = time.monotonic()
        if now >= deadline and not (
            changed
            and last_change_at > 0.0
            and (now - last_change_at) < settle_sec
            and now < (deadline + max_settle_ext)
        ):
            break
        wait_slice = poll_interval_sec
        if max_deadline is not None:
            remaining = deadline - now
            if remaining <= 0:
                break
            wait_slice = min(wait_slice, remaining)
        wait_res = app.state.interruptible_wait(wait_slice)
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
