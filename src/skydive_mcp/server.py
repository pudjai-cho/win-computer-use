"""Thin MCPServer wiring module with lifespan management and stderr-only logging."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import sys

from mcp.server.mcpserver import MCPServer

from .app import AppContext, cleanup_read_clips
from .config import SkydiveConfig
from .media import HotkeyManager, MediaRecorder, WindowsTTS
from .state import SkydiveState
from .tools import register_all_tools
from .win32 import WindowsUIA

# Never write logs to stdout; MCP stdio framing owns stdout.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(_server: MCPServer) -> AsyncIterator[AppContext]:
    config = SkydiveConfig.from_env()
    state = SkydiveState()
    recorder = MediaRecorder(config=config, state=state)
    hotkeys = HotkeyManager(recorder=recorder, state=state, config=config)
    tts = WindowsTTS()
    uia = WindowsUIA()

    if not config.disable_hotkeys:
        if not hotkeys.start():
            logger.warning("Hotkeys did not start: %s", hotkeys.startup_error)
    else:
        logger.info("Global hotkeys disabled via SKYDIVE_DISABLE_HOTKEYS=1")

    app = AppContext(
        config=config,
        state=state,
        recorder=recorder,
        hotkeys=hotkeys,
        tts=tts,
        uia=uia,
    )
    try:
        yield app
    finally:
        cleanup_read_clips(app, min_age_sec=0.0)
        hotkeys.stop()
        recorder.abort()
        tts.close()
        uia.close()


mcp = MCPServer("skydive-at-home", lifespan=_lifespan)
register_all_tools(mcp)


def run_server() -> None:
    mcp.run(transport="stdio")
