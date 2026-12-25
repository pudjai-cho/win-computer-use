"""Shared AppContext, response formatting, and post-read clip cleanup helpers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
from typing import Any

from mcp.server.mcpserver import Context

from .config import SkydiveConfig
from .media import HotkeyManager, MediaRecorder, WindowsTTS, delete_recording_files
from .state import SkydiveState
from .win32 import StatusBorderOverlay, WindowsUIA


@dataclass
class AppContext:
    config: SkydiveConfig
    state: SkydiveState
    recorder: MediaRecorder
    hotkeys: HotkeyManager
    tts: WindowsTTS
    uia: WindowsUIA
    border: StatusBorderOverlay | None = None


def get_app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context  # type: ignore[return-value]


def json_response(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def cleanup_read_clips(
    app: AppContext,
    targets: Sequence[str] | None = None,
    min_age_sec: float | None = None,
    force: bool = False,
) -> list[str]:
    """Delete previously delivered guidance clips safely inside recordings_dir."""
    if not force and not targets and not app.config.auto_delete_after_read:
        return []
    age = (
        0.0
        if targets
        else (app.config.auto_delete_grace_sec if min_age_sec is None else min_age_sec)
    )
    popped = app.state.pop_delivered_for_cleanup(targets=targets, min_age_sec=age)
    if not popped:
        return []
    return delete_recording_files([c.path for c in popped], app.config.recordings_dir)


def attach_pending(payload: dict[str, Any], state: SkydiveState) -> dict[str, Any]:
    pending = state.drain_pending()
    if pending:
        payload["pending_guidance"] = pending
        payload["instruction"] = (
            "New user guidance arrived. Call read_file on each path in "
            "pending_guidance, then call ack_guidance() to delete those clips "
            "immediately once read."
        )
    else:
        payload["pending_guidance"] = []
    return payload


def cleanup_and_attach_pending(payload: dict[str, Any], app: AppContext) -> dict[str, Any]:
    """Auto-clean expired delivered clips before draining newly pending guidance."""
    cleanup_read_clips(app)
    return attach_pending(payload, app.state)
