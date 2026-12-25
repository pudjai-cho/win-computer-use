"""Compatibility wrapper registering capture and input desktop tools."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .capture import register_capture_tools
from .input import register_input_tools


def register_desktop_tools(mcp: MCPServer) -> None:
    register_capture_tools(mcp)
    register_input_tools(mcp)
