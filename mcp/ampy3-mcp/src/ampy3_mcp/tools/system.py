"""System read tools."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.tools._shared import Client, one

__all__ = ["do_get_version", "get_version"]


@runtime.ampy3_errors
def do_get_version(client: Client) -> dict[str, Any]:
    return one(client, "system.version")


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_version() -> dict[str, Any]:
    """Running Ampy3 version and its public repository URL."""
    return do_get_version(runtime.get_client())
