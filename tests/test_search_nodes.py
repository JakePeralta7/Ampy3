"""Legacy search node contracts (deprecation path)."""

import logging

from src.app.core.models import TrackMetadata
from src.app.core.nodes import search as search_module


async def test_plex_search_logs_deprecation_once(monkeypatch, caplog):
    """The legacy node warns once per process, not once per track."""
    monkeypatch.setattr(search_module, "_deprecated_plex_search_warned", False)
    monkeypatch.setattr(search_module, "get_current_target", lambda: object())

    async def fake_title_only(target, title):
        return []

    monkeypatch.setattr(search_module, "_cached_title_only", fake_title_only)

    node = search_module.PlexSearchNode({"search_type": "title_only"})
    track = TrackMetadata(title="Song")

    with caplog.at_level(logging.WARNING, logger=search_module.__name__):
        await node.execute(track, {"in": {"title": "Song"}})
        await node.execute(track, {"in": {"title": "Song"}})

    warnings = [record for record in caplog.records if "deprecated" in record.getMessage()]
    assert len(warnings) == 1
