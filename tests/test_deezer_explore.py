"""Deezer Explore provider: playlist-only home rails, moods and charts."""

from src.app.core.clients.deezer import DeezerAPIError
from src.app.core.explore.models import ChartsBundle, ExploreItemType
from src.app.core.explore.providers.deezer import DeezerExploreProvider


def _playlist(playlist_id: int, title: str, *, tracks: int = 50) -> dict:
    return {
        "id": playlist_id,
        "title": title,
        "nb_tracks": tracks,
        "creator": {"name": "Deezer Editor"},
        "picture_xl": f"https://cdn.example.com/{playlist_id}.jpg",
    }


class FakeDeezerClient:
    def __init__(self, *, trending=(), genres=(), charts=None, editorial=None, failing=()):
        self.trending = list(trending)
        self.genres = list(genres)
        self.charts = charts or {}
        self.editorial = editorial or {}
        self.failing = set(failing)
        self.calls: list[tuple[str, tuple]] = []

    async def get_trending_playlists(self, force: bool = False) -> dict:
        self.calls.append(("get_trending_playlists", ()))
        return {"data": self.trending}

    async def get_moods(self, force: bool = False) -> dict:
        self.calls.append(("get_moods", ()))
        return {"data": self.genres}

    async def get_chart_playlists(self, genre_id: str, force: bool = False) -> dict:
        self.calls.append(("get_chart_playlists", (genre_id,)))
        if genre_id in self.failing:
            raise DeezerAPIError(f"chart/{genre_id}/playlists", "upstream boom")
        return {"data": self.charts.get(genre_id, [])}

    async def get_editorial_playlists(self, genre_id: str, force: bool = False) -> list[dict]:
        self.calls.append(("get_editorial_playlists", (genre_id,)))
        return self.editorial.get(genre_id, [])


def _provider(monkeypatch, client) -> DeezerExploreProvider:
    monkeypatch.setattr("src.app.core.explore.providers.deezer.get_deezer_client", lambda: client)
    return DeezerExploreProvider()


async def test_home_builds_trending_and_genre_rails(monkeypatch) -> None:
    client = FakeDeezerClient(
        trending=[_playlist(1, "Indie Party"), _playlist(2, "Calm Piano")],
        genres=[
            {"id": 0, "name": "All"},
            {"id": 132, "name": "Pop"},
            {"id": 116, "name": "Rap/Hip Hop"},
            {"id": 152, "name": "Rock"},
            {"id": 113, "name": "Dance"},
        ],
        charts={
            # 1 already appears in trending, so the genre rail must skip it.
            "132": [_playlist(1, "Indie Party"), _playlist(3, "Soft Pop")],
            "116": [_playlist(4, "Rap Bangers")],
            "152": [_playlist(5, "Rock Essentials")],
            "113": [_playlist(6, "Never used")],
        },
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == [
        "Trending Playlists",
        "Pop playlists",
        "Rap/Hip Hop playlists",
        "Rock playlists",
    ]
    assert [item.id for item in home.sections[0].items] == ["1", "2"]
    assert [item.id for item in home.sections[1].items] == ["3"]
    assert [item.id for item in home.sections[2].items] == ["4"]
    assert [item.id for item in home.sections[3].items] == ["5"]
    assert all(
        item.item_type is ExploreItemType.PLAYLIST
        for section in home.sections
        for item in section.items
    )
    # Only the first three real genres are fetched, and "All" never is.
    assert ("get_chart_playlists", ("113",)) not in client.calls
    assert ("get_chart_playlists", ("0",)) not in client.calls


async def test_home_caps_a_rail_at_twelve_cards(monkeypatch) -> None:
    client = FakeDeezerClient(
        trending=[_playlist(i, f"Trending {i}") for i in range(1, 21)],
        genres=[{"id": 132, "name": "Pop"}],
        charts={"132": [_playlist(100 + i, f"Pop {i}") for i in range(1, 21)]},
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [len(section.items) for section in home.sections] == [12, 12]


async def test_home_skips_a_failing_genre_rail(monkeypatch) -> None:
    client = FakeDeezerClient(
        trending=[_playlist(1, "Indie Party")],
        genres=[
            {"id": 132, "name": "Pop"},
            {"id": 116, "name": "Rap/Hip Hop"},
            {"id": 152, "name": "Rock"},
        ],
        charts={"132": [_playlist(3, "Soft Pop")], "152": [_playlist(5, "Rock Essentials")]},
        failing={"116"},
    )

    home = await _provider(monkeypatch, client).get_home()

    assert [section.title for section in home.sections] == [
        "Trending Playlists",
        "Pop playlists",
        "Rock playlists",
    ]


async def test_moods_parse_the_editorial_payload_without_all(monkeypatch) -> None:
    client = FakeDeezerClient(
        genres=[
            {"id": 0, "name": "All"},
            {"id": 132, "name": "Pop", "nb_playlists": 2455, "picture_medium": "https://x/pop.jpg"},
            {"id": 116, "name": "Rap/Hip Hop"},
        ]
    )

    moods = await _provider(monkeypatch, client).get_moods()

    assert [mood.id for mood in moods] == ["132", "116"]
    assert moods[0].name == "Pop"
    assert moods[0].icon == "https://x/pop.jpg"
    assert moods[0].playlist_count == 2455


async def test_mood_playlists_come_from_the_editorial_bundle(monkeypatch) -> None:
    client = FakeDeezerClient(editorial={"132": [_playlist(3, "Soft Pop")]})

    playlists = await _provider(monkeypatch, client).get_mood_playlists("132")

    assert [item.id for item in playlists] == ["3"]
    assert playlists[0].url == "https://www.deezer.com/playlist/3"
    assert playlists[0].subtitle == "Deezer Editor · 50 tracks"
    assert client.calls == [("get_editorial_playlists", ("132",))]


async def test_charts_are_empty(monkeypatch) -> None:
    charts = await _provider(monkeypatch, FakeDeezerClient()).get_charts()

    assert charts == ChartsBundle()
    assert charts.top_songs == charts.top_artists == charts.top_videos == []
