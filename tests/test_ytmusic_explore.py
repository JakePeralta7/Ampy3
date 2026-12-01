"""YouTube Music Explore provider: playlist-only feeds, rails and charts."""

from src.app.core.explore.models import ChartsBundle, ExploreItemType
from src.app.core.explore.providers.ytmusic import (
    MOOD_RAIL_COUNT,
    SECTION_SIZE,
    YTMusicExploreProvider,
)

MOOD_CATEGORIES = {
    "Moods": [
        {"title": "Chill", "params": "mood-chill", "playlistCount": 40},
        {"title": "Commute", "params": "mood-commute", "playlistCount": 20},
        {"title": "Energize", "params": "mood-energize", "playlistCount": 25},
        {"title": "Focus", "params": "mood-focus", "playlistCount": 30},
    ]
}


def _playlist(playlist_id: str, title: str) -> dict:
    return {
        "title": title,
        "playlistId": playlist_id,
        "thumbnails": [{"url": f"https://x/{playlist_id}.jpg"}],
    }


class FakeYTMusicClient:
    def __init__(self, home=None, home_error=None, categories=None, playlists=None, authed=False):
        self.home = home
        self.home_error = home_error
        self.categories = categories if categories is not None else MOOD_CATEGORIES
        self.playlists = playlists or {}
        self.authed = authed
        self.charts_calls = 0
        self.home_calls = 0
        self.mood_playlist_calls: list[str] = []

    async def has_auth(self) -> bool:
        return self.authed

    async def get_home(self, force: bool = False) -> dict:
        self.home_calls += 1
        if self.home_error is not None:
            raise self.home_error
        return self.home or {}

    async def get_charts(self, force: bool = False) -> dict:
        self.charts_calls += 1
        return {"global": {"top_songs": [{"title": "Song", "videoId": "v1"}]}}

    async def get_mood_categories(self, force: bool = False) -> dict:
        return self.categories

    async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[dict]:
        self.mood_playlist_calls.append(mood_id)
        return self.playlists.get(mood_id, [])


def _provider(monkeypatch, client) -> YTMusicExploreProvider:
    monkeypatch.setattr("src.app.core.explore.providers.ytmusic.get_ytmusic_client", lambda: client)
    return YTMusicExploreProvider()


async def test_home_keeps_only_playlists_when_authenticated(monkeypatch) -> None:
    client = FakeYTMusicClient(
        authed=True,
        home={
            "Trending": [
                {"title": "Mix", "playlistId": "PL1", "thumbnails": [{"url": "https://x/1.jpg"}]},
                {"title": "Song", "videoId": "v1", "artists": [{"name": "Artist"}]},
                {"title": "Album", "browseId": "MPRE1"},
            ],
            "Empty After Filtering": [{"title": "Another song", "videoId": "v2"}],
        },
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == ["Trending"]
    assert [item.title for item in home.sections[0].items] == ["Mix"]
    item = home.sections[0].items[0]
    assert item.item_type is ExploreItemType.PLAYLIST
    assert item.url == "https://music.youtube.com/playlist?list=PL1"
    assert client.mood_playlist_calls == []


async def test_home_falls_back_to_mood_rails_without_auth(monkeypatch) -> None:
    client = FakeYTMusicClient(
        home_error=RuntimeError("Please provide authentication"),
        playlists={
            "mood-chill": [_playlist("PL1", "Chill Mix"), _playlist("PL2", "Chill Two")],
            "mood-commute": [
                # PL1 repeats across rails and must only appear once.
                _playlist("PL1", "Chill Mix"),
                _playlist("PL3", "Commute Mix"),
            ],
            "mood-energize": [_playlist(f"PL{100 + i}", f"Energize {i}") for i in range(20)],
            "mood-focus": [_playlist("PL9", "Never used")],
        },
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == [
        "Chill playlists",
        "Commute playlists",
        "Energize playlists",
    ]
    assert [item.id for item in home.sections[0].items] == ["PL1", "PL2"]
    assert [item.id for item in home.sections[1].items] == ["PL3"]
    assert len(home.sections[2].items) == SECTION_SIZE
    assert client.mood_playlist_calls == ["mood-chill", "mood-commute", "mood-energize"]
    # Without an account the feed is never attempted (it costs seconds to fail).
    assert client.home_calls == 0
    assert all(
        item.item_type is ExploreItemType.PLAYLIST
        for section in home.sections
        for item in section.items
    )


async def test_home_falls_back_on_upstream_failure(monkeypatch) -> None:
    client = FakeYTMusicClient(
        authed=True,
        home_error=RuntimeError("upstream exploded"),
        playlists={"mood-chill": [_playlist("PL1", "Chill Mix")]},
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == ["Chill playlists"]
    assert client.home_calls == 1


async def test_home_falls_back_when_stored_credentials_go_stale(monkeypatch) -> None:
    client = FakeYTMusicClient(
        authed=True,
        home_error=RuntimeError("Please provide authentication"),
        playlists={"mood-chill": [_playlist("PL1", "Chill Mix")]},
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == ["Chill playlists"]


async def test_home_is_empty_without_feed_or_moods(monkeypatch) -> None:
    client = FakeYTMusicClient(
        home_error=RuntimeError("Please provide authentication"), categories={}
    )

    home = await _provider(monkeypatch, client).get_home()

    assert home.sections == []
    assert client.mood_playlist_calls == []


async def test_one_failing_mood_rail_does_not_blank_the_page(monkeypatch) -> None:
    class PartialClient(FakeYTMusicClient):
        async def get_mood_playlists(self, mood_id: str, force: bool = False) -> list[dict]:
            if mood_id == "mood-commute":
                raise RuntimeError("browse failed")
            return await super().get_mood_playlists(mood_id, force=force)

    client = PartialClient(
        home_error=RuntimeError("Please provide authentication"),
        playlists={
            "mood-chill": [_playlist("PL1", "Chill Mix")],
            "mood-energize": [_playlist("PL4", "Energize Mix")],
        },
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == [
        "Chill playlists",
        "Energize playlists",
    ]


def test_rail_settings_match_the_deezer_page() -> None:
    assert MOOD_RAIL_COUNT == 3
    assert SECTION_SIZE == 12


async def test_charts_are_empty_without_calling_the_api(monkeypatch) -> None:
    client = FakeYTMusicClient()

    charts = await _provider(monkeypatch, client).get_charts()

    assert charts == ChartsBundle()
    assert client.charts_calls == 0
