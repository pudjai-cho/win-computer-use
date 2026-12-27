"""MCP tool registration entrypoints."""

from mcp.server.mcpserver import MCPServer

from .capture import register_capture_tools
from .input import register_input_tools
from .sequence import register_sequence_tools
from .session import register_session_tools


def register_all_tools(mcp: MCPServer) -> None:
    register_capture_tools(mcp)
    register_input_tools(mcp)
    register_sequence_tools(mcp)
    register_session_tools(mcp)
