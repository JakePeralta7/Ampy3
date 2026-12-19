"""Jellyfin sync target."""

from __future__ import annotations

from typing import Any, ClassVar

from src.app.constants import TARGET_JELLYFIN
from src.app.core.targets.base import BaseTarget
from src.app.core.targets.factory import TargetFactory, target_factory
from src.app.core.targets.jellyfin.client import JellyfinClient
from src.app.core.targets.jellyfin.playlist import JellyfinPlaylistManager
from src.app.core.targets.jellyfin.search import JellyfinSearchManager
from src.app.core.targets.playlist_lookup import (
    find_playlist_by_name,
    find_playlist_by_source_id,
)


class JellyfinTarget(JellyfinSearchManager, JellyfinPlaylistManager, BaseTarget):
    """Jellyfin sync target.

    Composes the Jellyfin capability managers as bases instead of
    re-declaring every forwarded method; identity lookup and the connection
    lifecycle are Jellyfin-specific and stay here.
    """

    target_id: ClassVar[str] = TARGET_JELLYFIN
    display_name: ClassVar[str] = TARGET_JELLYFIN

    def __init__(self, api_key: str, base_url: str, user_id: str) -> None:
        self._jellyfin_client = JellyfinClient(api_key, base_url, user_id)
        self._init_capabilities(self._jellyfin_client)

    def _init_capabilities(self, jellyfin_client: JellyfinClient) -> None:
        """Initialise the composed capability managers on this instance."""
        JellyfinSearchManager.__init__(self, jellyfin_client)
        JellyfinPlaylistManager.__init__(self, jellyfin_client)

    # Delegate to client
    @property
    def client(self):
        return self._jellyfin_client.client

    @property
    def base_url(self) -> str:
        return self._jellyfin_client.base_url

    @property
    def user_id(self) -> str:
        return self._jellyfin_client.user_id

    # Test support: allow injection of a pre-configured JellyfinClient for testing
    # This is a cleaner alternative to mocking private attributes
    @classmethod
    def for_test(cls, jellyfin_client: JellyfinClient) -> JellyfinTarget:
        """Create a JellyfinTarget instance with a pre-configured client (for testing)."""
        instance = cls.__new__(cls)
        instance._jellyfin_client = jellyfin_client
        instance._init_capabilities(jellyfin_client)
        return instance

    async def get_playlist_by_name(self, name: str) -> dict[str, Any] | None:
        """Find a playlist by exact name."""
        return find_playlist_by_name(await self.search_playlists(name), name)

    async def get_playlist_by_source_id(self, source_id: str) -> dict[str, Any] | None:
        """Find a playlist by the exact source id stored in its metadata.

        Every Ampy3-created playlist stores ``{"source_url": ...,
        "sync_id": ...}`` (and, going forward, ``source_id``) as a JSON
        ``Overview`` string. We compare exact values rather than substring
        matching so one id can never match a foreign playlist's metadata.
        """
        return find_playlist_by_source_id(await self.search_playlists(""), source_id)

    # Connection test
    async def test_connection(self) -> None:
        await self._jellyfin_client.test_connection()

    # Lifecycle
    async def close(self) -> None:
        await self._jellyfin_client.close()


@target_factory(TARGET_JELLYFIN, "Jellyfin")
class JellyfinTargetFactory(TargetFactory):
    REQUIRED_KEYS = ["jellyfin_server_url", "jellyfin_api_key", "jellyfin_user_id"]
    SENSITIVE_KEYS = {"jellyfin_api_key"}
    CONFIG_FIELDS = [
        {
            "key": "jellyfin_server_url",
            "label": "Server URL",
            "type": "url",
            "placeholder": "http://jellyfin.lan:8096",
        },
        {
            "key": "jellyfin_api_key",
            "label": "API Key",
            "type": "password",
            "placeholder": "API key or access token",
        },
        {
            "key": "jellyfin_user_id",
            "label": "User ID",
            "type": "text",
            "placeholder": "Jellyfin user ID",
            "hint": "Leave empty to use the API key's associated user",
            "required": False,
        },
    ]
    target_class = JellyfinTarget

    @classmethod
    def _build_kwargs(cls, config: dict[str, str]) -> dict[str, Any]:
        return {
            "api_key": config["jellyfin_api_key"],
            "base_url": config["jellyfin_server_url"],
            "user_id": config["jellyfin_user_id"],
        }
