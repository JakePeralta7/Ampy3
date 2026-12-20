"""Music-source read tools."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.tools._shared import Client, payload

__all__ = ["do_list_sources", "list_sources"]


@runtime.ampy3_errors
def do_list_sources(client: Client) -> Any:
    return payload(client, "sources.list")


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_sources() -> Any:
    """Registered music sources and their metadata."""
    return do_list_sources(runtime.get_client())
