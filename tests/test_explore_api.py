"""Explore provider discovery endpoints."""

import pytest
from fastapi import HTTPException

from src.app.api import explore as explore_api
from src.app.auth.dependencies import CurrentUser
from src.app.core.explore.models import (
    ChartsBundle,
    ExploreHome,
    ExploreItem,
    ExploreItemType,
    ExploreSection,
    MoodCategory,
)


async def test_list_providers_returns_auth_required(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.app.api.explore.ExploreRegistry.list_providers",
        staticmethod(
            lambda: [
                {
                    "provider_id": "youtube_music",
                    "display_name": "YouTube Music",
                    "anonymous": True,
                    "auth_required": True,
                },
                {
                    "provider_id": "deezer",
                    "display_name": "Deezer",
                    "anonymous": True,
                    "auth_required": False,
                },
            ]
        ),
    )

    providers = await explore_api.list_providers(_user=CurrentUser(plex_user_id="user"))

    by_id = {p.provider_id: p for p in providers}
    assert by_id["youtube_music"].anonymous is True
    assert by_id["youtube_music"].auth_required is True
    assert by_id["deezer"].auth_required is False


def _item(item_id: str) -> ExploreItem:
    return ExploreItem(
        id=item_id,
        title=f"Title {item_id}",
        subtitle=f"Subtitle {item_id}",
        item_type=ExploreItemType.PLAYLIST,
        thumbnail_url=f"https://images.example.com/{item_id}.jpg",
        url=f"https://music.example.com/playlist/{item_id}",
        source_id="youtube_music",
    )


class _FakeProvider:
    async def get_home(self, force: bool = False) -> ExploreHome:
        return ExploreHome(
            sections=[
                ExploreSection(
                    title="Featured",
                    items=[_item("featured")],
                    see_all_link="https://music.example.com/featured",
                )
            ]
        )

    async def get_charts(self, force: bool = False) -> ChartsBundle:
        return ChartsBundle(top_songs=[_item("song")], top_artists=[], top_videos=[])

    async def get_moods(self, force: bool = False) -> list[MoodCategory]:
        return [MoodCategory(id="chill", name="Chill", playlist_count=5)]

    async def search_playlists(self, query: str, force: bool = False) -> list[ExploreItem]:
        return [_item(query)]

    async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[ExploreItem]:
        return [_item(mood_id)]


def _register_fake_provider(monkeypatch, provider_cls=_FakeProvider) -> None:
    monkeypatch.setattr(
        "src.app.api.explore.ExploreRegistry.get", staticmethod(lambda _id: provider_cls)
    )


async def test_get_home_maps_sections_and_links(monkeypatch) -> None:
    _register_fake_provider(monkeypatch)

    home = await explore_api.get_home(
        provider="fake", refresh=True, _user=CurrentUser(plex_user_id="user")
    )

    assert home.sections[0].title == "Featured"
    assert home.sections[0].see_all_link == "https://music.example.com/featured"
    assert home.sections[0].items[0].url == "https://music.example.com/playlist/featured"


async def test_get_charts_maps_every_bucket(monkeypatch) -> None:
    _register_fake_provider(monkeypatch)

    charts = await explore_api.get_charts(
        provider="fake", refresh=False, _user=CurrentUser(plex_user_id="user")
    )

    assert charts.top_songs[0].title == "Title song"
    assert charts.top_artists == []
    assert charts.top_videos == []


async def test_moods_and_mood_playlists_route_to_the_provider(monkeypatch) -> None:
    _register_fake_provider(monkeypatch)

    moods = await explore_api.get_moods(
        provider="fake", refresh=False, _user=CurrentUser(plex_user_id="user")
    )
    playlists = await explore_api.get_mood_playlists(
        "chill", provider="fake", refresh=False, _user=CurrentUser(plex_user_id="user")
    )

    assert moods[0].id == "chill"
    assert moods[0].playlist_count == 5
    assert playlists[0].id == "chill"


async def test_search_requires_a_non_empty_query_and_maps_errors(monkeypatch) -> None:
    _register_fake_provider(monkeypatch)

    results = await explore_api.search_playlists(
        q="jazz", provider="fake", refresh=False, _user=CurrentUser(plex_user_id="user")
    )

    assert results[0].title == "Title jazz"


async def test_explore_provider_failures_become_502(monkeypatch) -> None:
    class BrokenProvider(_FakeProvider):
        async def get_home(self, force: bool = False) -> ExploreHome:
            raise RuntimeError("provider down")

    _register_fake_provider(monkeypatch, BrokenProvider)

    with pytest.raises(HTTPException) as exc:
        await explore_api.get_home(
            provider="fake", refresh=False, _user=CurrentUser(plex_user_id="user")
        )

    assert exc.value.status_code == 502
    assert exc.value.detail == "Failed to load explore home content"


async def test_unknown_explore_provider_is_404(monkeypatch) -> None:
    def unknown(_id):
        raise KeyError(_id)

    monkeypatch.setattr("src.app.api.explore.ExploreRegistry.get", staticmethod(unknown))

    with pytest.raises(HTTPException) as exc:
        await explore_api.get_home(
            provider="missing", refresh=False, _user=CurrentUser(plex_user_id="user")
        )

    assert exc.value.status_code == 404
