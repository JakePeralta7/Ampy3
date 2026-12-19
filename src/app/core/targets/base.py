"""Capability protocols composing the sync-target contract.

A sync target is not one fat interface: it writes playlists, searches the
library, resolves playlists by identity and owns a connection lifecycle.
Each capability is a narrow protocol here so callers can depend on the one
they use, and adapters compose implementations instead of re-declaring
every forwarded method.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any, ClassVar, Protocol

from src.app.core.targets.search import SearchBackend, SearchStrategy


class PlaylistWriter(Protocol):
    """Playlist creation, update and item management."""

    @abstractmethod
    async def search_playlists(self, query: str) -> list[dict[str, Any]]:
        """Search for playlists matching *query*.

        Returns a list of dicts with at least ``title``, ``id``,
        ``track_count``.
        """

    @abstractmethod
    async def get_playlist_details(self, playlist_id: str) -> dict[str, Any] | None:
        """Return full details for a single playlist."""

    @abstractmethod
    async def create_playlist(
        self,
        title: str,
        items: list[dict[str, Any]],
        custom_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Create a new playlist with the given *items*.

        Returns the new playlist ID on success, ``None`` on failure.
        """

    @abstractmethod
    async def update_playlist(self, playlist_id: str, items: list[dict[str, Any]]) -> bool:
        """Replace *playlist_id*'s items with *items*.

        Returns ``True`` on success.
        """

    @abstractmethod
    async def delete_playlist(self, playlist_id: str) -> bool:
        """Delete a playlist by ID."""

    @abstractmethod
    async def get_items_in_playlist(self, playlist_id: str) -> list[dict[str, Any]]:
        """Return all track items in a playlist."""

    @abstractmethod
    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Append items to an existing playlist.

        Returns the number of items added.
        """

    @abstractmethod
    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        """Remove items from a playlist.

        Returns the number of items removed.
        """


class PlaylistLookup(Protocol):
    """Resolve a playlist by exact identity."""

    @abstractmethod
    async def get_playlist_by_name(self, name: str) -> dict[str, Any] | None:
        """Find a playlist by exact name.

        Returns the playlist dict or ``None``.
        """

    @abstractmethod
    async def get_playlist_by_source_id(self, source_id: str) -> dict[str, Any] | None:
        """Find a playlist by its source platform ID stored in metadata.

        Returns the playlist dict or ``None``.
        """


class LibrarySearcher(SearchBackend, Protocol):
    """Library search: the narrow SearchBackend plus the entry point."""

    @abstractmethod
    async def search_library(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
        duration_ms: int | None = None,
        provider_ids: dict[str, str] | None = None,
        isrc: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the media library for tracks matching the given criteria.

        ``duration_ms`` is the source track's duration when known; targets
        that pre-select among candidates should use it so same-title
        variants are not chosen duration-blind. ``provider_ids``/``isrc``
        are the source recording identifiers, same precedent: pre-selecting
        targets must run the exact-ID fast path during pre-selection so a
        Guid/ISRC-identical candidate is not discarded by fuzzy scoring.

        Returns a list of dicts with at least ``item_id``/`id`,
        ``title``, ``artist_name``, ``album_name``, ``duration_ms``.
        """


class Lifecycle(Protocol):
    """Connection test and resource cleanup."""

    @abstractmethod
    async def test_connection(self) -> None:
        """Verify connectivity with the target server.

        Raises an exception if the connection fails. Returns ``None`` on success.
        """

    @abstractmethod
    async def close(self) -> None:
        """Release any resources held by this target."""


class BaseTarget(PlaylistWriter, LibrarySearcher, PlaylistLookup, Lifecycle, Protocol):
    """Full sync-target surface, composed from the capability protocols.

    A sync target is the destination where matched playlists are created or
    updated -- e.g. Plex Media Server, Jellyfin, Navidrome, etc.
    """

    target_id: ClassVar[str]
    """Unique identifier, e.g. ``"Plex"``."""

    display_name: ClassVar[str]
    """Human-readable name, e.g. ``"Plex Media Server"``."""

    search_strategy: ClassVar[SearchStrategy]
    """Search strategy used by this target's search_library method."""
