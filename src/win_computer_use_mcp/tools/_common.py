"""Shared helpers for desktop, capture, input, session, and sequence tools."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import time
from typing import Any

from mcp.types import CallToolResult, ImageContent, TextContent

from ..app import (
    AppContext,
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    json_response,
)
from ..media import capture_screenshot, grab_thumbnail, resolve_capture_rect, thumbnail_diff
from ..win32 import (
    get_cursor_pos,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_scroll,
    normalized_to_screen,
    resolve_monitor,
    show_click_pulse,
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


@dataclass(frozen=True)
class MouseOps:
    """Injectable mouse primitives so tests can monkeypatch callers cleanly."""

    resolve_monitor: Callable[[str], dict[str, Any]] = resolve_monitor
    normalized_to_screen: Callable[[float, float, dict[str, Any]], tuple[int, int]] = normalized_to_screen
    get_cursor_pos: Callable[[], tuple[int, int]] = get_cursor_pos
    mouse_move: Callable[[int, int], Any] = mouse_move
    mouse_click: Callable[..., Any] = mouse_click
    mouse_drag: Callable[..., Any] = mouse_drag
    mouse_scroll: Callable[..., Any] = mouse_scroll
    show_click_pulse: Callable[..., Any] = show_click_pulse


_DEFAULT_MOUSE_OPS = MouseOps()
_CLICK_SPEC: dict[str, tuple[str, int, str]] = {
    "click": ("left", 1, "left"),
    "double_click": ("left", 2, "left"),
    "right_click": ("right", 1, "right"),
    "middle_click": ("middle", 1, "middle"),
}


def execute_mouse_op(
    action: str,
    *,
    x: float | None = None,
    y: float | None = None,
    x2: float | None = None,
    y2: float | None = None,
    scroll_delta: int = 0,
    scroll_x: int = 0,
    modifiers: Sequence[str] | None = None,
    duration_ms: int = 180,
    monitor: str = "active",
    end_monitor: str | None = None,
    click_feedback: bool = True,
    ops: MouseOps | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Execute one mouse operation and return `(result_fields, monitor_info, error_message)`."""
    m = ops or _DEFAULT_MOUSE_OPS
    mon = m.resolve_monitor(monitor)
    fields: dict[str, Any] = {}

    if x is not None and y is not None:
        px, py = m.normalized_to_screen(x, y, mon)
        if action != "drag":
            m.mouse_move(px, py)
        fields["screen_pos"] = {"x": px, "y": py}
        fields["normalized_pos"] = {"x": x, "y": y}
    else:
        px, py = m.get_cursor_pos()

    if modifiers:
        fields["modifiers"] = list(modifiers)

    if action == "move":
        if x is None or y is None:
            return fields, mon, "x and y are required for move"
    elif action in _CLICK_SPEC:
        btn, clicks, pulse_btn = _CLICK_SPEC[action]
        if click_feedback:
            m.show_click_pulse(px, py, button=pulse_btn)
        m.mouse_click(btn, clicks=clicks, modifiers=modifiers)
    elif action == "drag":
        if x is None or y is None or x2 is None or y2 is None:
            return fields, mon, "x, y, x2, y2 are required for drag"
        end_mon = (
            m.resolve_monitor(end_monitor)
            if (end_monitor and end_monitor.strip())
            else mon
        )
        px2, py2 = m.normalized_to_screen(x2, y2, end_mon)
        m.mouse_drag(px, py, px2, py2, duration_ms=duration_ms, modifiers=modifiers)
        fields["end_screen_pos"] = {"x": px2, "y": py2}
        fields["end_normalized_pos"] = {"x": x2, "y": y2}
        if end_mon.get("index") != mon.get("index"):
            fields["end_monitor_index"] = end_mon["index"]
    elif action == "scroll":
        m.mouse_scroll(delta_y=scroll_delta, delta_x=scroll_x)
        fields["scroll_delta"] = scroll_delta
        fields["scroll_x"] = scroll_x
    else:
        return fields, mon, f"Unknown mouse action: {action!r}"

    return fields, mon, None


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
) -> CallToolResult:
    if not screenshot_after:
        cleanup_and_attach_pending(payload, app)
        return text_result(payload)
    delay_sec = max(0.0, min(5.0, float(after_delay_ms) / 1000.0))
    if delay_sec >= 0.05 and before_thumb is not None:
        _change_res, wait_res = poll_for_change(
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
    max_settle_ext = min(0.3, settle_sec)

    while True:
        now = time.monotonic()
        if now >= deadline:
            if not (
                changed
                and last_change_at > 0.0
                and (now - last_change_at) < settle_sec
                and now < (deadline + max_settle_ext)
            ):
                break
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
