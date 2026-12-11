"""Source adapter registry with plugin-style registration."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.models import IPlatformSource

_TSource = TypeVar("_TSource", bound="IPlatformSource")


class SourceRegistry(TypeRegistry["IPlatformSource"]):
    """Central registry of platform source adapters.

    Sources self-register via the ``@register_source`` decorator, enabling
    dynamic lookup by source ID.
    """

    label = "source"

    @classmethod
    def list_sources(cls) -> list[dict[str, str]]:
        """Return metadata for all registered sources."""
        return [
            {
                "id": source_class.source_id,
                "name": source_class.display_name,
            }
            for source_class in cls.classes()
        ]


def register_source(
    source_id: str,
) -> Callable[[type[_TSource]], type[_TSource]]:
    """Decorator to register a source adapter class.

    Usage::

        @register_source("youtube_music")
        class YouTubeMusicSource(IPlatformSource):
            source_id = "youtube_music"
            display_name = "YouTube Music"
            ...
    """

    def decorator(cls: type[_TSource]) -> type[_TSource]:
        bind_id(cls, source_id, "source_id")
        SourceRegistry.register(source_id, cls)
        return cls

    return decorator
