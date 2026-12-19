"""Plex Media Server sync target."""

from __future__ import annotations

from typing import Any, ClassVar

from src.app.constants import TARGET_PLEX
from src.app.core.targets.base import BaseTarget
from src.app.core.targets.factory import TargetFactory, target_factory
from src.app.core.targets.plex.client import PlexClient
from src.app.core.targets.plex.lookup import PlexPlaylistLookup
from src.app.core.targets.plex.playlist import PlexPlaylistManager
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.core.targets.plex.sections import PlexSectionsManager
from src.app.core.targets.registry import TargetRegistry


class PlexTarget(
    PlexSearchManager,
    PlexPlaylistManager,
    PlexPlaylistLookup,
    PlexSectionsManager,
    BaseTarget,
):
    """Plex Media Server sync target.

    Composes the Plex capability managers as bases instead of re-declaring
    every forwarded method: playlist writes, lookup, sections and search are
    the managers' own implementations, and only Plex-specific wiring stays
    here.
    """

    target_id: ClassVar[str] = TARGET_PLEX
    display_name: ClassVar[str] = TARGET_PLEX

    def __init__(self, token: str, base_url: str) -> None:
        self._plex_client = PlexClient(token, base_url)
        self._init_capabilities(self._plex_client)

    def _init_capabilities(self, plex_client: PlexClient) -> None:
        """Initialise the composed capability managers on this instance."""
        PlexSearchManager.__init__(self, plex_client)
        PlexPlaylistManager.__init__(self, plex_client)
        # The lookup capability resolves identities through this target's
        # own playlist-writing methods.
        PlexPlaylistLookup.__init__(self, plex_client, self)
        PlexSectionsManager.__init__(self, plex_client)

    # Delegate to client
    @property
    def client(self):
        return self._plex_client.client

    @property
    def base_url(self) -> str:
        return self._plex_client.base_url

    # Test support: allow injection of a pre-configured PlexClient for testing
    # This is a cleaner alternative to mocking private attributes
    @classmethod
    def for_test(cls, plex_client: PlexClient) -> PlexTarget:
        """Create a PlexTarget instance with a pre-configured client (for testing)."""
        instance = cls.__new__(cls)
        instance._plex_client = plex_client
        instance._init_capabilities(plex_client)
        return instance

    async def _ensure_machine_id(self) -> str:
        return await self._client._ensure_machine_id()

    def _rating_key(self, item_id: str) -> str:
        return self._client._rating_key(item_id)

    # Connection test
    async def test_connection(self) -> None:
        await self._client.test_connection()

    # Lifecycle
    async def close(self) -> None:
        await self._client.close()


@target_factory(TARGET_PLEX, "Plex Media Server")
class PlexTargetFactory(TargetFactory):
    REQUIRED_KEYS = ["plex_host", "plex_token"]
    SENSITIVE_KEYS = {"plex_token"}
    CONFIG_FIELDS = [
        {
            "key": "plex_host",
            "label": "Host URL",
            "type": "text",
            "placeholder": "http://plex.lan:32400",
        },
        {
            "key": "plex_token",
            "label": "Token",
            "type": "password",
            "placeholder": "Plex API token",
            "hint": "Find your token at plex.tv/api/v2/user",
        },
    ]
    target_class = PlexTarget

    @classmethod
    def _build_kwargs(cls, config: dict[str, str]) -> dict[str, Any]:
        return {"token": config["plex_token"], "base_url": config["plex_host"]}
