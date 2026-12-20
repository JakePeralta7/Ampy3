"""ampy3-mcp: an MCP server (stdio) for the Ampy3 sync API."""

from __future__ import annotations

from ampy3_mcp._version import __version__
from ampy3_mcp.server import main

__all__ = ["__version__", "main"]
