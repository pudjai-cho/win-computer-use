"""Thin MCPServer wiring module; stays dormant until a session starts."""

from __future__ import annotations

import atexit
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from mcp.server.mcpserver import MCPServer

from .app import AppContext, ensure_session_active, stop_session, sweep_orphaned_recordings
from .config import ComputerUseConfig
from .media import HotkeyManager, MediaRecorder, WindowsTTS
from .state import SessionState
from .tools import register_all_tools
from .tts_history import estimate_muted_subtitle_sec
from .win32 import (
    HighlightManager,
    StatusBorderOverlay,
    TextInputPopup,
    WindowsOCR,
    WindowsUIA,
    set_default_exclude_from_capture,
)

# Never write logs to stdout; MCP stdio framing owns stdout.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(_server: MCPServer) -> AsyncIterator[AppContext]:
    config = ComputerUseConfig.from_env()
    set_default_exclude_from_capture(config.border_exclude_capture, apply_existing=False)
    state = SessionState(overlay_exclude_capture=config.border_exclude_capture)
    recorder = MediaRecorder(config=config, state=state)
    app_ref: list[AppContext] = []

    def _on_exit_hotkey() -> None:
        if app_ref:
            stop_session(app_ref[0], cleanup_clips=True, ended_by_user=True)

    def _on_speech_start(req_id: int, text: str) -> None:
        state.record_tts_history(text, muted=False)
        if config.subtitles_enabled:
            state.set_subtitle(text, token=req_id, speaking=True)

    def _on_speech_muted(req_id: int, text: str) -> None:
        state.record_tts_history(text, muted=True)
        if config.subtitles_enabled:
            state.set_subtitle(
                text,
                token=req_id,
                speaking=False,
                max_sec=estimate_muted_subtitle_sec(
                    text, linger_sec=config.subtitle_linger_sec
                ),
            )

    def _on_speech_end(req_id: int, cancelled: bool) -> None:
        if cancelled:
            state.clear_subtitle(token=req_id)
        else:
            state.finish_subtitle(token=req_id, linger_sec=config.subtitle_linger_sec)

    tts = WindowsTTS(
        config=config,
        on_speech_start=_on_speech_start,
        on_speech_end=_on_speech_end,
        on_speech_muted=_on_speech_muted,
    )

    def _cancel_speech() -> None:
        tts.stop()
        state.clear_subtitle()

    text_input = TextInputPopup(state=state, config=config)

    def _on_stop_hotkey() -> None:
        _cancel_speech()
        text_input.close()

    def _on_text_toggle() -> None:
        if state.text_input_open:
            text_input.close()
        else:
            text_input.open()

    def _on_mute_toggle(muted: bool) -> None:
        tts.set_muted(muted)

    def _on_share_toggle(local_only: bool) -> None:
        set_default_exclude_from_capture(local_only, apply_existing=True)

    hotkeys = HotkeyManager(
        recorder=recorder,
        state=state,
        config=config,
        on_stop=_on_stop_hotkey,
        on_exit=_on_exit_hotkey,
        on_record_start=_cancel_speech,
        on_text_toggle=_on_text_toggle,
        on_mute_toggle=_on_mute_toggle,
        on_share_toggle=_on_share_toggle,
    )
    uia = WindowsUIA()
    ocr = WindowsOCR()
    highlights = HighlightManager()
    border: StatusBorderOverlay | None = None

    if config.border_enabled:
        border = StatusBorderOverlay(state=state, config=config)
        state.add_listener(border.notify_state_changed)

    app = AppContext(
        config=config,
        state=state,
        recorder=recorder,
        hotkeys=hotkeys,
        tts=tts,
        uia=uia,
        ocr=ocr,
        highlights=highlights,
        border=border,
        text_input=text_input,
    )
    app_ref.append(app)
    swept = sweep_orphaned_recordings(app, include_temp=True)
    if swept:
        logger.info("Swept %d orphaned recording(s) on startup", len(swept))
    if config.auto_start_on_boot:
        ensure_session_active(app)
    else:
        logger.info("win-computer-use MCP ready (dormant until start_session or active tool call)")

    def _atexit_cleanup() -> None:
        with suppress(Exception):
            stop_session(app, cleanup_clips=False)

    atexit.register(_atexit_cleanup)
    try:
        yield app
    finally:
        atexit.unregister(_atexit_cleanup)
        stop_session(app, cleanup_clips=True)
        highlights.clear()
        ocr.close()
        tts.close()
        uia.close()


SERVER_INSTRUCTIONS = """Windows 11 live computer-use server.

1. Batch by default (`action_sequence`): For any 2..15 deterministic consecutive desktop actions (launch + focus(timeout_sec) + maximize + type/paste + Enter, focus + hotkey + paste + Enter + wait_for_change, form filling with Tab, copy + clipboard_get, click_ui/click_text + wait_for_ui/wait_for_text, or multi-stroke drawing), combine them into ONE `action_sequence(..., screenshot_after=True)` call to reduce latency and token usage.
2. Single-step tools: Use `mouse_action`, `keyboard_action`, `window_action`, `clipboard_action`, `open_target`, `wait`, and `wait_for_change` only for genuinely single unknown-outcome actions (and pass `screenshot_after=True` to avoid a separate `screenshot` call).
3. Safety boundary: Never bury destructive or irreversible commits (Delete, Send, Pay, Confirm, Uninstall, UAC/security prompts) or clicks on unseen dynamic UI inside a blind `action_sequence`.
4. Mandatory steering: Whenever `pending_guidance` is non-empty in any tool response, STOP acting. For inline `kind: "text"` entries (from F7), read the `text` field directly (no `read_file` or `ack_guidance()` needed). For audio/video entries (F8/F9), call `read_file` on every clip `path`, then call `ack_guidance()`."""

mcp = MCPServer("win-computer-use", instructions=SERVER_INSTRUCTIONS, lifespan=_lifespan)
register_all_tools(mcp)


def run_server() -> None:
    mcp.run(transport="stdio")
