"""Playlist read tools: target playlists, search and source metadata."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.schema import PlaylistQuery, TargetId
from ampy3_mcp.tools._shared import Client, one, payload

__all__ = [
    "do_list_playlist_sources",
    "do_list_playlists",
    "do_search_playlists",
    "list_playlist_sources",
    "list_playlists",
    "search_playlists",
]


@runtime.ampy3_errors
def do_list_playlists(client: Client, target_id: str | None = None) -> Any:
    return payload(client, "playlists.list", query={"target_id": target_id})


@runtime.ampy3_errors
def do_search_playlists(client: Client, query: str, target_id: str | None = None) -> dict[str, Any]:
    return one(client, "playlists.search", query={"query": query, "target_id": target_id})


@runtime.ampy3_errors
def do_list_playlist_sources(client: Client) -> Any:
    return payload(client, "playlists.sources")


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_playlists(target_id: TargetId | None = None) -> Any:
    """List target playlists, optionally for one target id."""
    return do_list_playlists(runtime.get_client(), target_id)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def search_playlists(query: PlaylistQuery, target_id: TargetId | None = None) -> dict[str, Any]:
    """Search target playlists by text, optionally for one target id."""
    return do_search_playlists(runtime.get_client(), query, target_id)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_playlist_sources() -> Any:
    """Registered music sources (id and display name)."""
    return do_list_playlist_sources(runtime.get_client())
