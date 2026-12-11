"""Phase-0 shape characterizations (fixture-based, no live servers).

- Jellyfin ``POST /Playlists``: current code sends *query params* only
  (``Name``/``UserId``/``MediaType``/``Ids``), no JSON body. The current
  Jellyfin spec expects a JSON ``CreatePlaylistDto`` body (Task 12 migration);
  whether a live server still accepts the query-param form is unverified.
- Plex ``<Guid>`` elements: no Track parser reads them (grep-verified absence
  in ``src/app/core/targets/plex/``); parsed dicts contain attribute-derived
  fields only (Task 12 parses ``<Guid>`` opportunistically).
- Deezer playlist read: single ``GET playlist/{id}``; any ``tracks.next`` /
  ``tracks.total`` pagination fields in the payload are ignored by both the
  client and the source parser (Task 12 paginates only if truncation is
  probe-confirmed — live truncation is unverified here).

All tests are green characterizations of current behaviour.
"""

import xml.etree.ElementTree as ET

import pytest

from src.app.core.clients.deezer import DeezerClient
from src.app.core.sources.deezer import DeezerSource
from src.app.core.targets.jellyfin.playlist import JellyfinPlaylistManager
from src.app.core.targets.plex.playlist import PlexPlaylistManager
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.services.valkey import ValkeyService

# ── Jellyfin: POST /Playlists sends query params, no JSON body ─────


class _FakeResp:
    def __init__(self, payload=None):
        self._payload = payload or {}

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _RecordingHttp:
    """Records POST calls; the sentinel distinguishes 'no json kwarg passed'."""

    _UNSET = object()

    def __init__(self, payload):
        self._payload = payload
        self.posts: list[tuple] = []

    async def post(self, url, params=None, json=_UNSET):  # noqa: ANN001
        self.posts.append((url, params, json))
        return _FakeResp(self._payload)


class _FakeJellyfinClient:
    user_id = "user-1"

    def __init__(self, http):
        self.client = http


class _JellyfinManager(JellyfinPlaylistManager):
    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [{"item_id": "id-a"}, {"item_id": "id-b"}]


async def test_jellyfin_create_playlist_sends_query_params_without_json_body():
    http = _RecordingHttp({"Id": "jf-1"})
    manager = _JellyfinManager(_FakeJellyfinClient(http))

    result = await manager.create_playlist("Mix", [{"item_id": "id-a"}, {"item_id": "id-b"}])

    assert result == "jf-1"
    assert len(http.posts) == 1
    url, params, json_body = http.posts[0]
    assert url == "/Playlists"
    assert params == {
        "Name": "Mix",
        "UserId": "user-1",
        "MediaType": "Audio",
        "Ids": "id-a,id-b",
    }
    # Characterization: no JSON body is sent (current-spec CreatePlaylistDto
    # would be JSON). The kwarg is never passed by the current code.
    assert json_body is _RecordingHttp._UNSET


# ── Plex: <Guid> elements are not parsed ───────────────────────────

_GUID_XML_TRACK = (
    '<Track key="/library/metadata/10" title="Song" grandparentTitle="Artist" '
    'parentTitle="Album" duration="180000" index="3">'
    '<Guid id="mbid://12345678-1234-1234-1234-1234567890ab"/>'
    '<Guid id="local://9999"/>'
    "</Track>"
)


class _FakeXmlResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakePlexHttp:
    def __init__(self, xml: str) -> None:
        self._xml = xml

    async def get(self, url: str, params=None):  # noqa: ANN001
        return _FakeXmlResponse(self._xml)


class _FakePlexClient:
    def __init__(self, http) -> None:  # noqa: ANN001
        self.client = http

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_plex_search_tracks_ignore_guid_elements():
    xml = f'<MediaContainer size="1">{_GUID_XML_TRACK}</MediaContainer>'
    manager = PlexSearchManager(_FakePlexClient(_FakePlexHttp(xml)))

    results = await manager.search_title_only("Song")

    assert results == [
        {
            "item_id": "/library/metadata/10",
            "title": "Song",
            "artist_name": "Artist",
            "album_name": "Album",
            "duration_ms": 180000,
            "track_number": 3,
        }
    ]
    assert "12345678" not in str(results)
    assert "mbid://" not in str(results)


async def test_plex_playlist_items_ignore_guid_elements():
    xml = f'<MediaContainer size="1">{_GUID_XML_TRACK}</MediaContainer>'
    manager = PlexPlaylistManager(_FakePlexClient(_FakePlexHttp(xml)))

    items = await manager.get_items_in_playlist("55")

    assert items == [
        {
            "item_id": "/library/metadata/10",
            "playlist_item_id": None,
            "title": "Song",
            "artist_name": "Artist",
            "album_name": "Album",
            "duration": 180,
        }
    ]
    assert "mbid://" not in str(items)


async def test_plex_artist_expansion_ignores_guid_elements():
    leaves_xml = f'<MediaContainer size="1">{_GUID_XML_TRACK}</MediaContainer>'
    manager = PlexSearchManager(_FakePlexClient(_FakePlexHttp(leaves_xml)))
    directory = ET.fromstring(
        '<Directory type="artist" title="Artist" key="/library/artists/1/children"/>'
    )

    results = await manager._expand_artists([directory])

    assert results == [
        {
            "item_id": "/library/metadata/10",
            "title": "Song",
            "artist_name": "Artist",
            "album_name": "Album",
            "duration_ms": 180000,
            "track_number": 3,
            "genre": None,
        }
    ]
    assert "mbid://" not in str(results)


# ── Deezer: single-page playlist read, pagination fields ignored ───


class _FakeCache:
    def __init__(self):
        self.store: dict[str, tuple[int, str]] = {}

    def get(self, key):
        entry = self.store.get(key)
        return entry[1] if entry else None

    def setex(self, key, ttl, value):
        self.store[key] = (ttl, value)


@pytest.fixture
def deezer_cache(monkeypatch):
    instance = _FakeCache()
    monkeypatch.setattr(ValkeyService, "get_sync_instance", classmethod(lambda cls: instance))
    return instance


_DEEZER_PAGED_PAYLOAD = {
    "id": 123,
    "title": "Mix",
    "tracks": {
        "data": [
            {
                "id": 1,
                "title": "One",
                "artist": {"name": "Artist"},
                "album": {"title": "Album"},
                "duration": 10,
            }
        ],
        "total": 3,
        "next": "https://api.deezer.com/playlist/123/tracks?index=1",
    },
}


async def test_deezer_client_reads_a_single_playlist_page(deezer_cache, monkeypatch):
    client = DeezerClient()
    calls: list[tuple] = []

    async def fake_get(endpoint, params=None):
        calls.append((endpoint, params))
        return _DEEZER_PAGED_PAYLOAD

    monkeypatch.setattr(client, "_get", fake_get)

    result = await client.get_playlist("123")

    # Characterization: exactly one request, no params, `next` never followed.
    assert calls == [("playlist/123", None)]
    assert result == _DEEZER_PAGED_PAYLOAD


def test_deezer_source_parser_ignores_tracks_pagination():
    playlist = DeezerSource._parse_playlist_data("123", _DEEZER_PAGED_PAYLOAD)

    assert [track.title for track in playlist.tracks] == ["One"]
