"""Regression tests for target search-strategy dispatch.

The strategy interface takes ``(target, SearchCriteria)`` and returns
``TrackCandidate`` objects. The Plex/Jellyfin search managers previously
called the old kwargs-based interface (``search(self, title=..., ...)``),
which raised ``TypeError`` on every sync.
"""

import asyncio

import pytest

from src.app.core.matching.candidate import TrackCandidate
from src.app.core.targets.jellyfin.search import JellyfinSearchManager
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.core.targets.search import SearchCriteria


class _RecordingStrategy:
    """Strategy double that records how it was invoked."""

    def __init__(self):
        self.calls = []

    async def search(self, target, criteria):
        self.calls.append((target, criteria))
        return [
            TrackCandidate(
                item_id="42",
                title="Song",
                artist_name="Artist",
                album_name="Album",
                duration_ms=1234,
            )
        ]


@pytest.mark.parametrize("manager_cls", [PlexSearchManager, JellyfinSearchManager])
def test_search_library_passes_criteria_to_strategy(manager_cls):
    manager = manager_cls(client=None)
    strategy = _RecordingStrategy()
    manager.search_strategy = strategy

    results = asyncio.run(
        manager.search_library(title="Song", artist="Artist", album="Album", genre="Rock")
    )

    target, criteria = strategy.calls[0]
    assert target is manager
    assert criteria == SearchCriteria(title="Song", artist="Artist", album="Album", genre="Rock")
    assert results[0]["item_id"] == "42"
    assert results[0]["title"] == "Song"
    assert results[0]["artist_name"] == "Artist"
