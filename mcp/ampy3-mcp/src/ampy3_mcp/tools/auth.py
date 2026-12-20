"""Whoami read tool (the one auth-lifecycle route a bearer may read)."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.tools._shared import Client, one

__all__ = ["do_get_me", "get_me"]


@runtime.ampy3_errors
def do_get_me(client: Client) -> dict[str, Any]:
    return one(client, "auth.me")


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_me() -> dict[str, Any]:
    """Whoami: the authenticated caller's identity and require_auth flag."""
    return do_get_me(runtime.get_client())
