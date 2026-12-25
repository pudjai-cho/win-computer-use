"""MCP tool registration entrypoints."""

from mcp.server.mcpserver import MCPServer

from .desktop import register_desktop_tools
from .sequence import register_sequence_tools
from .session import register_session_tools


def register_all_tools(mcp: MCPServer) -> None:
    register_desktop_tools(mcp)
    register_sequence_tools(mcp)
    register_session_tools(mcp)
