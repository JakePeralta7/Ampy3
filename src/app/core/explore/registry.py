"""Explore provider plugin registry.

Follows the same decorator-based pattern as the other domain registries
(``SourceRegistry``, ``TargetRegistry``, ``NodeRegistry``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.explore.base import ExploreProvider


class ExploreRegistry(TypeRegistry["ExploreProvider"]):
    """Central registry of Explore content providers.

    Providers self-register via the ``@register_explore_provider`` decorator,
    enabling dynamic lookup by ID and enumeration of available sources.
    """

    label = "explore provider"

    @classmethod
    def list_providers(cls) -> list[dict[str, str | bool]]:
        """Return metadata for all registered providers."""
        return [
            {
                "provider_id": provider_class.provider_id,
                "display_name": provider_class.display_name,
                "anonymous": provider_class.anonymous,
                "auth_required": provider_class.auth_required,
            }
            for provider_class in cls.classes()
        ]


def register_explore_provider(
    provider_id: str,
) -> Callable[[type[ExploreProvider]], type[ExploreProvider]]:
    """Decorator to register an Explore provider class.

    Usage::

        @register_explore_provider("youtube_music")
        class YTMusicExploreProvider(ExploreProvider):
            provider_id = "youtube_music"
            display_name = "YouTube Music"
            ...
    """

    def decorator(cls: type[ExploreProvider]) -> type[ExploreProvider]:
        bind_id(cls, provider_id, "provider_id")
        ExploreRegistry.register(provider_id, cls)
        return cls

    return decorator
