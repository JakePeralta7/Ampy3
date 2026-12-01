"""Unit tests for the YouTube Music sync target.

The target talks to ytmusicapi through the shared cached client; these tests
drive it with an in-memory fake so every write is observable without network
access, a database, or Valkey.
"""

import json

import pytest

from src.app.core.errors import TargetNotConfiguredError
from src.app.core.targets.youtube_music import YouTubeMusicTarget, YouTubeMusicTargetFactory


class FakeYTMusicClient:
    """Minimal in-memory stand-in for the shared YouTube Music client."""

    def __init__(self) -> None:
        self.playlists: dict[str, dict] = {}
        self.calls: list[tuple[str, tuple, dict]] = []
        self.search_results: list[dict] = []
        self.drop_on_create = False
        self.fail_add = False
        self.fail_reads = False
        self.account: dict | None = {"accountName": "someone"}

    # ── reads ───────────────────────────────────────────────────────
    async def search_songs(self, query: str, limit: int = 20) -> list[dict]:
        self.calls.append(("search_songs", (query, limit), {}))
        return list(self.search_results)

    async def get_library_playlists(self) -> list[dict]:
        self.calls.append(("get_library_playlists", (), {}))
        return [
            {
                "playlistId": pid,
                "title": data["title"],
                "count": str(len(data["tracks"])),
                "owned": data.get("owned", True),
            }
            for pid, data in self.playlists.items()
        ]

    async def get_playlist(self, playlist_id: str, limit=None, force: bool = False) -> dict:
        self.calls.append(("get_playlist", (playlist_id, limit, force), {}))
        if self.fail_reads:
            raise RuntimeError("upstream unavailable")
        data = self.playlists.get(playlist_id)
        if data is None:
            raise KeyError(playlist_id)
        return {
            "title": data["title"],
            "description": data.get("description", ""),
            "owned": data.get("owned", True),
            "tracks": [dict(track) for track in data["tracks"]],
        }

    async def get_account_info(self) -> dict | None:
        self.calls.append(("get_account_info", (), {}))
        return self.account

    # ── writes ──────────────────────────────────────────────────────
    async def create_playlist(
        self,
        title: str,
        description: str,
        video_ids: list[str] | None,
        privacy_status: str = "PRIVATE",
    ) -> str | None:
        self.calls.append(("create_playlist", (title, description, video_ids), {}))
        new_id = "PLnew"
        stored = [] if self.drop_on_create else list(video_ids or [])
        self.playlists[new_id] = {
            "title": title,
            "description": description,
            "tracks": [{"videoId": vid, "setVideoId": f"sv-{vid}"} for vid in stored],
        }
        return new_id

    async def add_playlist_items(self, playlist_id: str, video_ids: list[str]) -> bool:
        self.calls.append(("add_playlist_items", (playlist_id, list(video_ids)), {}))
        if self.fail_add:
            return False
        data = self.playlists[playlist_id]
        known = {track["videoId"] for track in data["tracks"]}
        for vid in video_ids:
            if vid not in known:
                data["tracks"].append({"videoId": vid, "setVideoId": f"sv-{vid}"})
                known.add(vid)
        return True

    async def remove_playlist_items(self, playlist_id: str, videos: list[dict]) -> bool:
        self.calls.append(("remove_playlist_items", (playlist_id, list(videos)), {}))
        remove = {v["setVideoId"] for v in videos}
        data = self.playlists[playlist_id]
        data["tracks"] = [t for t in data["tracks"] if t["setVideoId"] not in remove]
        return True

    async def delete_playlist(self, playlist_id: str) -> bool:
        self.calls.append(("delete_playlist", (playlist_id,), {}))
        self.playlists.pop(playlist_id, None)
        return True


def _target(client: FakeYTMusicClient) -> YouTubeMusicTarget:
    return YouTubeMusicTarget(client=client)


def _song(video_id: str, title: str, artist: str, album: str = "", seconds: int = 200) -> dict:
    return {
        "videoId": video_id,
        "title": title,
        "artists": [{"name": artist}],
        "album": {"name": album} if album else None,
        "duration_seconds": seconds,
    }


# ── matching ────────────────────────────────────────────────────────


async def test_search_library_maps_results_to_track_dicts():
    client = FakeYTMusicClient()
    client.search_results = [_song("v1", "Intro", "The Band", "Album", 201)]
    target = _target(client)

    results = await target.search_library(title="Intro", artist="The Band")

    assert results[0]["item_id"] == "v1"
    assert results[0]["title"] == "Intro"
    assert results[0]["artist_name"] == "The Band"
    assert results[0]["album_name"] == "Album"
    assert results[0]["duration_ms"] == 201_000


async def test_search_library_drops_results_that_do_not_match_the_artist():
    client = FakeYTMusicClient()
    client.search_results = [
        _song("v1", "Intro", "A Different Artist"),
        _song("v2", "Intro", "The Band"),
    ]
    target = _target(client)

    results = await target.search_library(title="Intro", artist="The Band")

    assert [r["item_id"] for r in results] == ["v2"]


async def test_search_ignores_empty_criteria_without_calling_upstream():
    client = FakeYTMusicClient()
    target = _target(client)

    assert await target.search_library() == []
    assert client.calls == []


async def test_genre_only_search_never_hits_the_catalogue():
    client = FakeYTMusicClient()
    client.search_results = [_song("v1", "Anything", "Someone")]
    target = _target(client)

    assert await target._search_by_genre("rock") == []
    assert client.calls == []


# ── playlist writes ─────────────────────────────────────────────────


async def test_create_playlist_stores_source_metadata_in_the_description():
    client = FakeYTMusicClient()
    target = _target(client)

    playlist_id = await target.create_playlist(
        "My Mix",
        [{"item_id": "v1"}, {"item_id": "v2"}],
        {"source_url": "https://music.youtube.com/playlist?list=PLabc", "source_id": "PLabc"},
    )

    assert playlist_id == "PLnew"
    description = client.playlists["PLnew"]["description"]
    assert json.loads(description)["source_id"] == "PLabc"
    assert [t["videoId"] for t in client.playlists["PLnew"]["tracks"]] == ["v1", "v2"]


async def test_create_playlist_discards_a_playlist_that_lost_tracks():
    client = FakeYTMusicClient()
    client.drop_on_create = True
    target = _target(client)

    playlist_id = await target.create_playlist("My Mix", [{"item_id": "v1"}], None)

    assert playlist_id is None
    assert "PLnew" not in client.playlists


async def test_create_playlist_keeps_the_playlist_when_verification_fails():
    # A failed read is not evidence that tracks were dropped: deleting on a
    # transient error would throw away a playlist that was created correctly.
    client = FakeYTMusicClient()
    client.fail_reads = True
    target = _target(client)

    playlist_id = await target.create_playlist("My Mix", [{"item_id": "v1"}], None)

    assert playlist_id == "PLnew"
    assert "PLnew" in client.playlists


async def test_update_playlist_replaces_contents_and_preserves_the_id():
    client = FakeYTMusicClient()
    client.playlists["PLold"] = {
        "title": "Old",
        "tracks": [
            {"videoId": "a", "setVideoId": "sv-a"},
            {"videoId": "b", "setVideoId": "sv-b"},
        ],
    }
    target = _target(client)

    assert await target.update_playlist("PLold", [{"item_id": "c"}, {"item_id": "d"}])

    assert [t["videoId"] for t in client.playlists["PLold"]["tracks"]] == ["c", "d"]
    removed = [c for c in client.calls if c[0] == "remove_playlist_items"]
    assert {v["videoId"] for v in removed[0][1][1]} == {"a", "b"}


async def test_update_playlist_fails_when_add_does_not_confirm():
    client = FakeYTMusicClient()
    client.fail_add = True
    client.playlists["PLold"] = {"title": "Old", "tracks": []}
    target = _target(client)

    assert await target.update_playlist("PLold", [{"item_id": "c"}]) is False


async def test_update_playlist_never_appends_when_the_current_read_fails():
    # Treating a failed read as "empty" would add a second copy of every track
    # on top of the existing ones instead of replacing them.
    client = FakeYTMusicClient()
    client.playlists["PLold"] = {
        "title": "Old",
        "tracks": [{"videoId": "a", "setVideoId": "sv-a"}],
    }
    client.fail_reads = True
    target = _target(client)

    assert await target.update_playlist("PLold", [{"item_id": "c"}]) is False
    assert [t["videoId"] for t in client.playlists["PLold"]["tracks"]] == ["a"]


async def test_update_playlist_refuses_foreign_playlists():
    client = FakeYTMusicClient()
    client.playlists["PLother"] = {
        "title": "Someone else's",
        "owned": False,
        "tracks": [{"videoId": "a"}],  # no setVideoId: not owned
    }
    target = _target(client)

    assert await target.update_playlist("PLother", [{"item_id": "c"}]) is False


async def test_get_items_in_playlist_reads_fresh_data():
    client = FakeYTMusicClient()
    client.playlists["PL1"] = {"title": "Mix", "tracks": [{"videoId": "a", "setVideoId": "s"}]}
    target = _target(client)

    items = await target.get_items_in_playlist("PL1")

    assert items[0]["item_id"] == "a"
    # The freshness flag matters: a stale read would make an update skip work.
    assert client.calls[-1][1][2] is True


# ── identity ────────────────────────────────────────────────────────


async def test_playlist_is_recovered_from_the_description():
    client = FakeYTMusicClient()
    client.playlists["PL1"] = {
        "title": "My Mix",
        "description": json.dumps({"source_id": "PLabc", "sync_id": 4}),
        "tracks": [],
    }
    target = _target(client)

    found = await target.get_playlist_by_source_id("PLabc")

    assert found is not None
    assert found["playlist_id"] == "PL1"


async def test_playlist_recovery_skips_foreign_playlists():
    client = FakeYTMusicClient()
    client.playlists["PL1"] = {
        "title": "Not mine",
        "owned": False,
        "description": json.dumps({"source_id": "PLabc"}),
        "tracks": [],
    }
    target = _target(client)

    assert await target.get_playlist_by_source_id("PLabc") is None


async def test_client_url_points_at_the_playlist():
    target = _target(FakeYTMusicClient())

    assert await target.client_url("PLabc") == "https://music.youtube.com/playlist?list=PLabc"


# ── connection ──────────────────────────────────────────────────────


async def test_test_connection_reads_the_account():
    client = FakeYTMusicClient()
    target = _target(client)

    await target.test_connection()

    assert ("get_account_info", (), {}) in client.calls


async def test_test_connection_fails_without_an_account():
    client = FakeYTMusicClient()
    client.account = None

    with pytest.raises(RuntimeError, match="no account information"):
        await _target(client).test_connection()


def test_factory_requires_a_linked_youtube_music_account():
    with pytest.raises(TargetNotConfiguredError, match="ytmusic_auth"):
        YouTubeMusicTargetFactory._validate_config({})


def test_factory_ignores_the_config_value_it_validates():
    # The shared client resolves (and decrypts) the auth payload itself.
    assert YouTubeMusicTargetFactory._build_kwargs({"ytmusic_auth": "x"}) == {}
