"""Thin MCPServer wiring module; stays dormant until a session starts."""

from __future__ import annotations

import atexit
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import sys

from mcp.server.mcpserver import MCPServer

from .app import AppContext, ensure_session_active, stop_session, sweep_orphaned_recordings
from .config import ComputerUseConfig
from .media import HotkeyManager, MediaRecorder, WindowsTTS
from .state import SessionState
from .tools import register_all_tools
from .win32 import HighlightManager, StatusBorderOverlay, WindowsOCR, WindowsUIA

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
    state = SessionState()
    recorder = MediaRecorder(config=config, state=state)
    app_ref: list[AppContext] = []

    def _on_exit_hotkey() -> None:
        if app_ref:
            stop_session(app_ref[0], cleanup_clips=True, ended_by_user=True)

    hotkeys = HotkeyManager(
        recorder=recorder, state=state, config=config, on_exit=_on_exit_hotkey
    )
    tts = WindowsTTS()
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
        try:
            stop_session(app, cleanup_clips=False)
        except Exception:
            pass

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


mcp = MCPServer("win-computer-use", lifespan=_lifespan)
register_all_tools(mcp)


def run_server() -> None:
    mcp.run(transport="stdio")
