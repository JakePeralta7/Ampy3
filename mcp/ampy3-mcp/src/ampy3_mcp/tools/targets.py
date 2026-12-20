"""Sync-target read tools."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.tools._shared import Client, payload

__all__ = [
    "do_list_configured_targets",
    "do_list_targets",
    "list_configured_targets",
    "list_targets",
]


@runtime.ampy3_errors
def do_list_targets(client: Client) -> Any:
    return payload(client, "targets.list")


@runtime.ampy3_errors
def do_list_configured_targets(client: Client) -> Any:
    return payload(client, "targets.configured")


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_targets() -> Any:
    """Registered sync targets and their metadata."""
    return do_list_targets(runtime.get_client())


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_configured_targets() -> Any:
    """Ids of the configured sync targets."""
    return do_list_configured_targets(runtime.get_client())
