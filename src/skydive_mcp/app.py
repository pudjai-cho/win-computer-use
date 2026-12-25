"""Shared AppContext and response formatting helpers for MCP tool handlers."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from mcp.server.mcpserver import Context

from .config import SkydiveConfig
from .media import HotkeyManager, MediaRecorder, WindowsTTS
from .state import SkydiveState
from .win32 import WindowsUIA


@dataclass
class AppContext:
    config: SkydiveConfig
    state: SkydiveState
    recorder: MediaRecorder
    hotkeys: HotkeyManager
    tts: WindowsTTS
    uia: WindowsUIA


def get_app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context  # type: ignore[return-value]


def json_response(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def attach_pending(payload: dict[str, Any], state: SkydiveState) -> dict[str, Any]:
    pending = state.drain_pending()
    if pending:
        payload["pending_guidance"] = pending
        payload["instruction"] = (
            "New user guidance arrived. Call read_file on each path in "
            "pending_guidance before taking your next action."
        )
    else:
        payload["pending_guidance"] = []
    return payload
