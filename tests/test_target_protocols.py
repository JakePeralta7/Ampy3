"""Conformance guards for the target/search protocols (OOP-02).

The target surface is composed from narrow capability protocols, strategies
only see the four-method ``SearchBackend``, and dispatch has exactly one
implementation. These tests pin those properties so a future adapter cannot
quietly reintroduce signature probing or a duplicated dispatch copy.
"""

from __future__ import annotations

from pathlib import Path
from typing import get_protocol_members

import pytest

from src.app.core.targets.base import (
    BaseTarget,
    LibrarySearcher,
    Lifecycle,
    PlaylistLookup,
    PlaylistWriter,
)
from src.app.core.targets.jellyfin import JellyfinTarget
from src.app.core.targets.jellyfin.search import JellyfinSearchManager
from src.app.core.targets.plex import PlexTarget
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.core.targets.search import SearchBackend

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ROOT / "src" / "app" / "core" / "targets"


def _target_sources() -> list[Path]:
    return sorted(p for p in TARGETS.rglob("*.py") if "__pycache__" not in p.parts)


def test_search_backend_is_the_narrow_four_method_protocol():
    assert get_protocol_members(SearchBackend) == {
        "search_artist_tracks",
        "search_title_only",
        "search_title_artist_album",
        "search_by_genre",
    }


@pytest.mark.parametrize(
    "backend",
    [PlexSearchManager(client=None), JellyfinSearchManager(client=None)],
    ids=["plex", "jellyfin"],
)
def test_search_managers_implement_search_backend(backend):
    assert isinstance(backend, SearchBackend)


@pytest.mark.parametrize(
    "target",
    [
        PlexTarget(token="tok", base_url="http://plex.local:32400"),
        JellyfinTarget(api_key="key", base_url="http://jellyfin.local:8096", user_id="user"),
    ],
    ids=["plex", "jellyfin"],
)
def test_targets_compose_the_capability_protocols(target):
    assert isinstance(target, SearchBackend)
    for protocol in (PlaylistWriter, PlaylistLookup, Lifecycle):
        for member in get_protocol_members(protocol):
            assert hasattr(target, member)


def test_base_target_is_composed_from_the_four_capability_protocols():
    assert {PlaylistWriter, LibrarySearcher, PlaylistLookup, Lifecycle} <= set(BaseTarget.__bases__)


FORWARDED_METHODS = {
    "search_library",
    "search_artist_tracks",
    "search_title_only",
    "search_title_artist_album",
    "search_by_genre",
    "search_playlists",
    "get_playlist_details",
    "create_playlist",
    "update_playlist",
    "delete_playlist",
    "get_items_in_playlist",
    "add_items_to_playlist",
    "remove_items_from_playlist",
}


@pytest.mark.parametrize("target_cls", [PlexTarget, JellyfinTarget], ids=["plex", "jellyfin"])
def test_target_classes_do_not_redeclare_forwarded_methods(target_cls):
    assert not FORWARDED_METHODS & set(vars(target_cls))


def test_no_runtime_signature_probing_in_target_or_search_code():
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in _target_sources()
        if "inspect.signature" in path.read_text(encoding="utf-8")
    ]
    assert not offenders


def test_single_search_dispatch_implementation():
    text = "\n".join(path.read_text(encoding="utf-8") for path in _target_sources())
    assert text.count("async def dispatch_search(") == 1
    assert "def _search_via_strategy" not in text
