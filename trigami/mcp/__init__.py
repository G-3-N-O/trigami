"""MCP tool connections (ARCHITECTURE 1.25). Standard library only; off until a server is added,
enabled and its launch command approved."""

from .manager import McpManager, McpTool, Snapshot
from .store import McpConfigError, McpStore, Server

__all__ = ["McpConfigError", "McpManager", "McpStore", "McpTool", "Server", "Snapshot"]
