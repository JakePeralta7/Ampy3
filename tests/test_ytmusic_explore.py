"""YouTube Music Explore provider: home rails and charts are playlists only."""

from src.app.core.explore.models import ChartsBundle, ExploreItemType
from src.app.core.explore.providers.ytmusic import YTMusicExploreProvider


class FakeYTMusicClient:
    def __init__(self, home: dict):
        self.home = home
        self.charts_calls = 0

    async def get_home(self, force: bool = False) -> dict:
        return self.home

    async def get_charts(self, force: bool = False) -> dict:
        self.charts_calls += 1
        return {"global": {"top_songs": [{"title": "Song", "videoId": "v1"}]}}


def _provider(monkeypatch, client) -> YTMusicExploreProvider:
    monkeypatch.setattr("src.app.core.explore.providers.ytmusic.get_ytmusic_client", lambda: client)
    return YTMusicExploreProvider()


async def test_home_keeps_only_playlists(monkeypatch) -> None:
    client = FakeYTMusicClient(
        {
            "Trending": [
                {"title": "Mix", "playlistId": "PL1", "thumbnails": [{"url": "https://x/1.jpg"}]},
                {"title": "Song", "videoId": "v1", "artists": [{"name": "Artist"}]},
                {"title": "Album", "browseId": "MPRE1"},
            ],
            "Empty After Filtering": [{"title": "Another song", "videoId": "v2"}],
        }
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == ["Trending"]
    assert [item.title for item in home.sections[0].items] == ["Mix"]
    item = home.sections[0].items[0]
    assert item.item_type is ExploreItemType.PLAYLIST
    assert item.url == "https://music.youtube.com/playlist?list=PL1"


async def test_home_degrades_to_empty_when_auth_is_required(monkeypatch) -> None:
    class AuthRequiredClient:
        async def get_home(self, force: bool = False) -> dict:
            raise RuntimeError("Please provide authentication")

    home = await _provider(monkeypatch, AuthRequiredClient()).get_home()

    assert home.sections == []


async def test_charts_are_empty_without_calling_the_api(monkeypatch) -> None:
    client = FakeYTMusicClient({"Trending": []})

    charts = await _provider(monkeypatch, client).get_charts()

    assert charts == ChartsBundle()
    assert client.charts_calls == 0
