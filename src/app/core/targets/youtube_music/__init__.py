"""YouTube Music sync target.

Sends matched tracks to a playlist owned by the authenticated YouTube Music
account. Authentication is the same browser-headers payload the YouTube Music
*source* uses (``ytmusic_auth``), so the target is configured by authenticating
the source in Settings → Sources rather than by entering credentials twice.
"""

from __future__ import annotations

from typing import Any, ClassVar

from src.app.constants import TARGET_YOUTUBE_MUSIC
from src.app.core.clients import get_ytmusic_client
from src.app.core.targets.base import BaseTarget
from src.app.core.targets.factory import TargetFactory, target_factory
from src.app.core.targets.youtube_music.playlist import YouTubeMusicPlaylistManager
from src.app.core.targets.youtube_music.search import YouTubeMusicSearchManager


class YouTubeMusicTarget(BaseTarget):
    """YouTube Music sync target."""

    target_id: ClassVar[str] = TARGET_YOUTUBE_MUSIC
    display_name: ClassVar[str] = TARGET_YOUTUBE_MUSIC

    search_strategy: ClassVar[Any] = YouTubeMusicSearchManager.search_strategy

    def __init__(self, client: Any | None = None) -> None:
        # The client is process-wide and self-refreshing when the stored auth
        # changes; constructing a second SDK instance would break its lock.
        self._ytmusic = client or get_ytmusic_client()
        self._playlist_manager = YouTubeMusicPlaylistManager(self._ytmusic)
        self._search_manager = YouTubeMusicSearchManager(self._ytmusic)

    # ── playlist operations ────────────────────────────────────────

    async def client_url(self, playlist_id: str) -> str:
        return await self._playlist_manager.client_url(playlist_id)

    async def search_playlists(self, query: str) -> list[dict[str, Any]]:
        return await self._playlist_manager.search_playlists(query)

    async def get_playlist_details(self, playlist_id: str) -> dict[str, Any] | None:
        return await self._playlist_manager.get_playlist_details(playlist_id)

    async def create_playlist(
        self,
        title: str,
        items: list[dict[str, Any]],
        custom_metadata: dict[str, Any] | None = None,
    ) -> str | None:
        return await self._playlist_manager.create_playlist(title, items, custom_metadata)

    async def update_playlist(self, playlist_id: str, items: list[dict[str, Any]]) -> bool:
        return await self._playlist_manager.update_playlist(playlist_id, items)

    async def delete_playlist(self, playlist_id: str) -> bool:
        return await self._playlist_manager.delete_playlist(playlist_id)

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict[str, Any]]:
        return await self._playlist_manager.get_items_in_playlist(playlist_id)

    async def get_playlist_by_name(self, name: str) -> dict[str, Any] | None:
        return await self._playlist_manager.get_playlist_by_name(name)

    async def get_playlist_by_source_id(self, source_id: str) -> dict[str, Any] | None:
        return await self._playlist_manager.get_playlist_by_source_id(source_id)

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        return await self._playlist_manager.add_items_to_playlist(playlist_id, item_ids)

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        return await self._playlist_manager.remove_items_from_playlist(playlist_id, item_ids)

    # ── library search ─────────────────────────────────────────────

    async def _do_search(self, criteria: Any) -> list[dict[str, Any]]:
        return await self._search_manager._do_search(criteria)

    async def search_library(
        self,
        title: str = "",
        artist: str = "",
        genre: str = "",
        album: str = "",
    ) -> list[dict[str, Any]]:
        return await self._search_manager.search_library(
            title=title, artist=artist, genre=genre, album=album
        )

    async def _search_by_title_artist_album(
        self,
        title: str,
        artist: str,
        album: str = "",
        genre: str = "",
    ) -> list[dict[str, Any]]:
        return await self._search_manager._search_by_title_artist_album(
            title=title, artist=artist, album=album, genre=genre
        )

    async def _search_by_genre(self, genre: str) -> list[dict[str, Any]]:
        return await self._search_manager._search_by_genre(genre)

    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict[str, Any]]:
        return await self._search_manager.search_artist_tracks(artist, genre)

    async def search_title_only(self, title: str) -> list[dict[str, Any]]:
        return await self._search_manager.search_title_only(title)

    # ── connection test & lifecycle ────────────────────────────────

    async def test_connection(self) -> None:
        """Verify the stored credentials can read the account.

        Writes need an authenticated browser-headers payload; an anonymous
        client raises here with ytmusicapi's own "provide authentication"
        message rather than failing later, mid-sync.
        """
        info = await self._ytmusic.get_account_info()
        if not info:
            raise RuntimeError("YouTube Music returned no account information")

    async def close(self) -> None:
        """No-op: the YouTube Music client is shared and cached elsewhere."""


@target_factory(TARGET_YOUTUBE_MUSIC, "YouTube Music")
class YouTubeMusicTargetFactory(TargetFactory):
    REQUIRED_KEYS = ["ytmusic_auth"]
    SENSITIVE_KEYS = {"ytmusic_auth"}
    target_class = YouTubeMusicTarget

    @classmethod
    async def create(cls) -> YouTubeMusicTarget:
        """Build the target, failing clearly when the account is not linked."""
        config = await cls._load_config()
        cls._validate_config(config)
        return cls.target_class()

    @classmethod
    def _build_kwargs(cls, config: dict[str, str]) -> dict[str, Any]:
        # The shared client reads (and decrypts) ytmusic_auth itself.
        return {}
