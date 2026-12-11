"""Explore content discovery system.

Plugins source discoverable music content (new releases, charts, moods)
from various platforms. Auto-import ensures ``@register_explore_provider``
decorators fire at startup.
"""

from src.app.core.explore.base import ExploreProvider
from src.app.core.explore.models import ExploreItem, ExploreItemType, MoodCategory
from src.app.core.explore.registry import ExploreRegistry, register_explore_provider
from src.app.core.registry import autoload

autoload(__path__, __name__)

__all__ = [
    "ExploreItem",
    "ExploreItemType",
    "ExploreProvider",
    "ExploreRegistry",
    "MoodCategory",
    "register_explore_provider",
]
