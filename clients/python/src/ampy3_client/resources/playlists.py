"""Playlist resource: target playlist listing, search and source metadata."""

from __future__ import annotations

from .base import Resource, operation

__all__ = ["PlaylistsResource"]


class PlaylistsResource[T](Resource[T]):
    """Playlist reads."""

    @operation("playlists.list")
    def list(self, *, target_id: str | None = None) -> T:
        """List target playlists (the path keeps its trailing slash)."""
        return self._execute("playlists.list", query={"target_id": target_id})

    @operation("playlists.search")
    def search(self, query: str, *, target_id: str | None = None) -> T:
        """Search target playlists."""
        return self._execute("playlists.search", query={"query": query, "target_id": target_id})

    @operation("playlists.sources")
    def sources(self) -> T:
        """List the registered music sources (id and display name)."""
        return self._execute("playlists.sources")
