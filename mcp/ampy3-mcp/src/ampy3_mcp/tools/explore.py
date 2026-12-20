"""Explore read tools: home, charts, moods, providers and search."""

from __future__ import annotations

from typing import Any

from ampy3_mcp import runtime
from ampy3_mcp.schema import MoodId, PlaylistQuery, ProviderFilter, Refresh
from ampy3_mcp.tools._shared import Client, payload

__all__ = [
    "do_get_explore_charts",
    "do_get_explore_home",
    "do_list_explore_moods",
    "do_list_explore_providers",
    "do_list_mood_playlists",
    "do_search_explore",
    "get_explore_charts",
    "get_explore_home",
    "list_explore_moods",
    "list_explore_providers",
    "list_mood_playlists",
    "search_explore",
]


@runtime.ampy3_errors
def do_get_explore_home(
    client: Client, provider: str | None = None, refresh: bool | None = None
) -> Any:
    return payload(client, "explore.home", query={"provider": provider, "refresh": refresh})


@runtime.ampy3_errors
def do_get_explore_charts(
    client: Client, provider: str | None = None, refresh: bool | None = None
) -> Any:
    return payload(client, "explore.charts", query={"provider": provider, "refresh": refresh})


@runtime.ampy3_errors
def do_list_explore_moods(
    client: Client, provider: str | None = None, refresh: bool | None = None
) -> Any:
    return payload(client, "explore.moods", query={"provider": provider, "refresh": refresh})


@runtime.ampy3_errors
def do_list_mood_playlists(
    client: Client,
    mood_id: str,
    provider: str | None = None,
    refresh: bool | None = None,
) -> Any:
    return payload(
        client,
        "explore.mood_playlists",
        path_params={"mood_id": mood_id},
        query={"provider": provider, "refresh": refresh},
    )


@runtime.ampy3_errors
def do_list_explore_providers(client: Client) -> Any:
    return payload(client, "explore.providers")


@runtime.ampy3_errors
def do_search_explore(
    client: Client, q: str, provider: str | None = None, refresh: bool | None = None
) -> Any:
    return payload(
        client, "explore.search", query={"q": q, "provider": provider, "refresh": refresh}
    )


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_explore_home(provider: ProviderFilter = None, refresh: Refresh = None) -> Any:
    """Explore home sections (optional provider; refresh bypasses caches)."""
    return do_get_explore_home(runtime.get_client(), provider, refresh)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def get_explore_charts(provider: ProviderFilter = None, refresh: Refresh = None) -> Any:
    """Provider charts bundle (optional provider; refresh bypasses caches)."""
    return do_get_explore_charts(runtime.get_client(), provider, refresh)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_explore_moods(provider: ProviderFilter = None, refresh: Refresh = None) -> Any:
    """Mood categories (optional provider; refresh bypasses caches)."""
    return do_list_explore_moods(runtime.get_client(), provider, refresh)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_mood_playlists(
    mood_id: MoodId, provider: ProviderFilter = None, refresh: Refresh = None
) -> Any:
    """Playlists for one mood id (optional provider; refresh bypasses caches)."""
    return do_list_mood_playlists(runtime.get_client(), mood_id, provider, refresh)


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def list_explore_providers() -> Any:
    """Registered Explore providers."""
    return do_list_explore_providers(runtime.get_client())


@runtime.mcp.tool(annotations=runtime.READ_ONLY)
def search_explore(
    q: PlaylistQuery, provider: ProviderFilter = None, refresh: Refresh = None
) -> Any:
    """Search provider playlists by text (optional provider; refresh bypasses caches)."""
    return do_search_explore(runtime.get_client(), q, provider, refresh)
