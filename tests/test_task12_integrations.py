"""Task 12: integration modernization and exact-ID matching.

- Jellyfin playlist creation sends a JSON ``CreatePlaylistDto`` body (no
  deprecated query params), keeps its Overview follow-up write and its
  read-back/discard safeguard, and keeps explicit-429/5xx-only retry.
- Jellyfin ``ProviderIds`` reach ``TrackCandidate`` (``_track_out`` no
  longer drops the requested field).
- Plex sends stable client-identifier headers and parses ``<Guid>``
  elements into candidate metadata.
- Deezer retains ISRC, throttles to 5 req/s, and retries only
  quota/busy/429/5xx signals.
- The matcher's exact-ID fast path beats any fuzzy competitor, with
  deterministic tie-breaks; asymmetric version tokens discount
  containment scores.
"""

import httpx
import pytest

from src.app.core.clients.deezer import (
    DeezerAPIError,
    DeezerClient,
    _is_retryable_deezer_error,
    _TokenBucket,
)
from src.app.core.matching import VERSION_TOKENS
from src.app.core.matching.candidate import TrackCandidate
from src.app.core.matching.legacy import _best_match, _match_titles
from src.app.core.matching.strategies import FuzzyTitleArtistMatch
from src.app.core.models import TrackMetadata
from src.app.core.sources.deezer import DeezerSource
from src.app.core.targets.jellyfin.client import JellyfinClient
from src.app.core.targets.jellyfin.playlist import JellyfinPlaylistManager
from src.app.core.targets.plex.client import PlexClient
from src.app.core.targets.search import _to_candidate

# ── Jellyfin: JSON create body, no deprecated query params ─────────


class _FakeResp:
    def __init__(self, payload=None, *, status_error=None):  # noqa: ANN001
        self._payload = payload or {}
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error is not None:
            raise self._status_error
        return None

    def json(self):
        return self._payload


def _http_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://jellyfin.test/Playlists")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("server error", request=request, response=response)


class _RecordingHttp:
    _UNSET = object()

    def __init__(self, payload=None, failures=()):  # noqa: ANN001
        self._payload = payload or {"Id": "jf-1"}
        self._failures = list(failures)
        self.posts: list[tuple] = []

    async def post(self, url, params=None, json=_UNSET):  # noqa: ANN001
        self.posts.append((url, params, json))
        if self._failures:
            failure = self._failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure
            return _FakeResp(self._payload, status_error=failure)
        return _FakeResp(self._payload)


class _FakeJellyfinClient:
    user_id = "user-1"

    def __init__(self, http):  # noqa: ANN001
        self.client = http

    def _track_out(self, item):  # noqa: ANN001
        return item


class _Manager(JellyfinPlaylistManager):
    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [{"item_id": "id-a"}, {"item_id": "id-b"}]


async def test_jellyfin_create_sends_json_dto_body_without_query_params():
    http = _RecordingHttp()
    manager = _Manager(_FakeJellyfinClient(http))

    result = await manager.create_playlist("Mix", [{"item_id": "id-a"}, {"item_id": "id-b"}])

    assert result == "jf-1"
    assert len(http.posts) == 1
    url, params, json_body = http.posts[0]
    assert url == "/Playlists"
    assert params is None
    assert json_body == {
        "Name": "Mix",
        "UserId": "user-1",
        "MediaType": "Audio",
        "Ids": ["id-a", "id-b"],
    }


async def test_jellyfin_create_keeps_overview_follow_up_write():
    http = _RecordingHttp()
    manager = _Manager(_FakeJellyfinClient(http))

    result = await manager.create_playlist(
        "Mix",
        [{"item_id": "id-a"}],
        custom_metadata={"source_id": "abc"},
    )

    assert result == "jf-1"
    # Create DTO has no Overview field: metadata goes through the
    # follow-up item update, unchanged from the query-param era.
    assert http.posts[1][0] == "/Items/jf-1"
    assert http.posts[1][2] == {"Overview": '{"source_id": "abc"}'}


async def test_jellyfin_create_transport_failure_is_not_retried():
    # Non-idempotent create keeps explicit-429/5xx-only retry semantics:
    # a transport failure may already have created the playlist.
    http = _RecordingHttp(failures=[httpx.ConnectError("boom")])
    manager = _Manager(_FakeJellyfinClient(http))

    result = await manager.create_playlist("Mix", [{"item_id": "id-a"}])

    assert result is None
    assert len(http.posts) == 1


async def test_jellyfin_create_retries_explicit_503_then_succeeds():
    http = _RecordingHttp(failures=[_http_status_error(503)])
    manager = _Manager(_FakeJellyfinClient(http))

    result = await manager.create_playlist("Mix", [{"item_id": "id-a"}, {"item_id": "id-b"}])

    assert result == "jf-1"
    assert len(http.posts) == 2


# ── Jellyfin: ProviderIds threading ─────────────────────────────────


def test_jellyfin_track_out_carries_provider_ids_and_isrc():
    client = JellyfinClient.__new__(JellyfinClient)
    out = client._track_out(
        {
            "Id": "jf-track-1",
            "Name": "Song",
            "Artists": ["Artist"],
            "Album": "Album",
            "RunTimeTicks": 180_000_0000,
            "ProviderIds": {
                "MusicBrainzTrack": "11111111-2222-3333-4444-555555555555",
                "ISRC": "DEZ032400001",
            },
        }
    )

    assert out["provider_ids"] == {
        "MusicBrainzTrack": "11111111-2222-3333-4444-555555555555",
        "ISRC": "DEZ032400001",
    }
    assert out["isrc"] == "DEZ032400001"


def test_provider_ids_reach_track_candidate():
    raw = {
        "item_id": "jf-track-1",
        "title": "Song",
        "artist_name": "Artist",
        "album_name": "Album",
        "duration_ms": 180000,
        "provider_ids": {"ISRC": "DEZ032400001"},
        "isrc": "DEZ032400001",
    }

    via_from_dict = TrackCandidate.from_dict(raw)
    via_search = _to_candidate(raw)

    for candidate in (via_from_dict, via_search):
        assert candidate is not None
        assert candidate.provider_ids == {"ISRC": "DEZ032400001"}
        assert candidate.isrc == "DEZ032400001"


def test_candidate_from_dict_derives_isrc_from_provider_ids():
    candidate = TrackCandidate.from_dict(
        {
            "item_id": "1",
            "title": "Song",
            "provider_ids": {"ISRC": "DEZ032400001"},
        }
    )

    assert candidate is not None
    assert candidate.isrc == "DEZ032400001"


# ── Plex: stable client-identifier headers ──────────────────────────


def test_plex_client_sends_stable_identifier_headers():
    first = PlexClient("token-a", "http://plex.test:32400")
    second = PlexClient("token-a", "http://plex.test:32400")
    other_token = PlexClient("token-b", "http://plex.test:32400")

    headers = first.client.headers

    assert headers["X-Plex-Client-Identifier"]
    assert headers["X-Plex-Product"] == "Ampy3"
    assert headers["X-Plex-Version"]
    # Stable for the same server+credential across instances; the
    # identifier itself never embeds the raw token.
    assert second.client_identifier == first.client_identifier
    assert other_token.client_identifier != first.client_identifier
    assert "token-a" not in first.client_identifier


# ── Deezer: ISRC retention, throttle, retry predicate ───────────────


def test_deezer_parser_retains_isrc():
    playlist = DeezerSource._parse_playlist_data(
        "12345",
        {
            "title": "My Mix",
            "tracks": {
                "data": [
                    {
                        "id": 999,
                        "title": "Song",
                        "artist": {"name": "Artist"},
                        "album": {"title": "Album"},
                        "duration": 180,
                        "isrc": "DEZ032400001",
                    }
                ]
            },
        },
    )

    assert playlist.tracks[0].isrc == "DEZ032400001"


def test_token_bucket_caps_rate_at_five_per_second():
    bucket = _TokenBucket(rate_per_second=5.0, capacity=5)

    # Burst of 5 is immediate; the 6th waits a full refill interval.
    assert [bucket.acquire_at(0.0) for _ in range(5)] == [0.0] * 5
    assert bucket.acquire_at(0.0) == pytest.approx(0.2)
    # After 0.2s exactly one token has refilled.
    assert bucket.acquire_at(0.2) == 0.0
    assert bucket.acquire_at(0.2) == pytest.approx(0.2)
    # Refill is capped at capacity (no unbounded banking).
    assert bucket.acquire_at(100.0) == 0.0


def test_deezer_retry_predicate_only_quota_busy_429_5xx():
    assert _is_retryable_deezer_error(DeezerAPIError("x", "quota exceeded", code=400))
    assert _is_retryable_deezer_error(DeezerAPIError("x", "whatever", code=429))
    assert _is_retryable_deezer_error(DeezerAPIError("x", "server busy, try again later"))
    assert _is_retryable_deezer_error(_http_status_error(429))
    assert _is_retryable_deezer_error(_http_status_error(503))

    assert not _is_retryable_deezer_error(DeezerAPIError("x", "Album not found", code=800))
    assert not _is_retryable_deezer_error(_http_status_error(404))
    assert not _is_retryable_deezer_error(httpx.ConnectError("boom"))


def _deezer_client_with_transport(handler) -> DeezerClient:  # noqa: ANN001
    """DeezerClient whose pooled AsyncClient is backed by a mock transport."""
    client = DeezerClient()
    transport_client = httpx.AsyncClient(
        base_url="https://api.deezer.com",
        transport=httpx.MockTransport(handler),
    )
    client._get_http_client = lambda: transport_client  # type: ignore[method-assign]
    return client


async def test_deezer_fetch_retries_quota_payload_then_succeeds(monkeypatch):
    import asyncio

    calls = {"n": 0}

    def handler(request):  # noqa: ANN001
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(200, json={"error": {"message": "Quota exceeded", "code": 400}})
        return httpx.Response(200, json={"ok": True})

    async def _no_sleep(_seconds):  # noqa: ANN001
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    client = _deezer_client_with_transport(handler)

    result = await client._fetch("playlist/1")

    assert result == {"ok": True}
    assert calls["n"] == 3


async def test_deezer_fetch_does_not_retry_data_errors(monkeypatch):
    import asyncio

    calls = {"n": 0}

    def handler(request):  # noqa: ANN001
        calls["n"] += 1
        return httpx.Response(200, json={"error": {"message": "Album not found", "code": 800}})

    async def _no_sleep(_seconds):  # noqa: ANN001
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    client = _deezer_client_with_transport(handler)

    with pytest.raises(DeezerAPIError):
        await client._fetch("album/1")

    assert calls["n"] == 1


# ── Exact-ID fast path ──────────────────────────────────────────────


def _candidate(**overrides):  # noqa: ANN001
    base = {
        "item_id": "fuzzy-1",
        "title": "Blue Monday",
        "artist_name": "New Order",
        "duration_ms": 200_000,
    }
    return {**base, **overrides}


def test_exact_isrc_beats_higher_fuzzy_competitor():
    exact_candidate = _candidate(
        item_id="exact-1",
        title="Monday (Totally Different Words)",
        artist_name="Someone Else",
        provider_ids={"ISRC": "DEZ032400001"},
    )

    match = _best_match(
        "Blue Monday",
        [_candidate(), exact_candidate],
        search_artist="New Order",
        search_isrc="DE-Z03-24-00001",  # hyphenated form normalizes equal
    )

    assert match is not None
    assert match["item_id"] == "exact-1"
    assert match["score"] == 1.0


def test_exact_provider_id_beats_higher_fuzzy_competitor():
    exact_candidate = _candidate(
        item_id="exact-mb",
        title="Unrelated Title",
        artist_name="Unrelated Artist",
        provider_ids={"MusicBrainzTrack": "11111111-2222-3333-4444-555555555555"},
    )

    match = _best_match(
        "Blue Monday",
        [_candidate(), exact_candidate],
        search_artist="New Order",
        search_provider_ids={"MusicBrainzTrack": "11111111-2222-3333-4444-555555555555"},
    )

    assert match is not None
    assert match["item_id"] == "exact-mb"


def test_plex_mbid_guid_matches_musicbraintrack_provider_id():
    # Source side uses the Jellyfin-shaped key; the Plex candidate carries
    # the same UUID under its Guid scheme. The alias canonicalises both.
    plex_candidate = _candidate(
        item_id="plex-1",
        title="Unrelated Title",
        guids={"mbid": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"},
    )

    match = _best_match(
        "Blue Monday",
        [_candidate(), plex_candidate],
        search_artist="New Order",
        search_provider_ids={"MusicBrainzTrack": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
    )

    assert match is not None
    assert match["item_id"] == "plex-1"


def test_exact_id_tie_break_is_deterministic():
    # Duplicate library entries sharing the ISRC: lowest item_id wins,
    # regardless of input order.
    later = _candidate(item_id="jf-b", provider_ids={"ISRC": "DEZ032400001"})
    earlier = _candidate(item_id="jf-a", provider_ids={"ISRC": "DEZ032400001"})

    for candidates in ([later, earlier], [earlier, later]):
        match = _best_match(
            "Blue Monday",
            candidates,
            search_artist="New Order",
            search_isrc="DEZ032400001",
        )
        assert match is not None
        assert match["item_id"] == "jf-a"


def test_isrc_match_outranks_musicbrainz_match():
    by_mbid = _candidate(
        item_id="by-mbid",
        provider_ids={"MusicBrainzTrack": "11111111-2222-3333-4444-555555555555"},
    )
    by_isrc = _candidate(item_id="by-isrc", provider_ids={"ISRC": "DEZ032400001"})

    match = _best_match(
        "Blue Monday",
        [by_mbid, by_isrc],
        search_artist="New Order",
        search_isrc="DEZ032400001",
        search_provider_ids={"MusicBrainzTrack": "11111111-2222-3333-4444-555555555555"},
    )

    assert match is not None
    assert match["item_id"] == "by-isrc"


async def test_fuzzy_strategy_exact_id_fast_path():
    track = TrackMetadata(
        title="Blue Monday",
        artist_name="New Order",
        duration_ms=200_000,
        isrc="DEZ032400001",
    )
    fuzzy_perfect = TrackCandidate(
        item_id="fuzzy-1",
        title="Blue Monday",
        artist_name="New Order",
        duration_ms=200_000,
    )
    exact = TrackCandidate(
        item_id="exact-1",
        title="Blue Monday (2012 Remaster)",
        artist_name="New Order",
        duration_ms=200_000,
        provider_ids={"ISRC": "DEZ032400001"},
        isrc="DEZ032400001",
    )

    match = await FuzzyTitleArtistMatch().match(track, [fuzzy_perfect, exact])

    assert match is not None
    assert match.item_id == "exact-1"
    assert match.score == 1.0


def test_no_shared_identifier_keeps_fuzzy_behaviour():
    match = _best_match(
        "Blue Monday",
        [_candidate()],
        search_artist="New Order",
        search_isrc="ZZZZ999999999",
    )

    assert match is not None
    assert match["item_id"] == "fuzzy-1"


# ── Version-token penalty ───────────────────────────────────────────


@pytest.mark.parametrize("token", sorted(VERSION_TOKENS))
def test_asymmetric_version_marker_discounts_containment(token):
    assert _match_titles("Song", f"Song ({token})") == pytest.approx(0.85 * 0.75)


def test_symmetric_version_marker_is_not_discounted():
    assert _match_titles("Song (Live)", "Song (Live)") == 1.0
    assert _match_titles("Song (Live)", "Song") == pytest.approx(0.85 * 0.75)


def test_studio_original_beats_live_cut_for_studio_search():
    studio = _candidate(item_id="studio", title="Song", artist_name="The Band")
    live = _candidate(item_id="live", title="Song (Live)", artist_name="The Band")

    match = _best_match("Song", [live, studio], search_artist="The Band")

    assert match is not None
    assert match["item_id"] == "studio"


def test_live_cut_beats_studio_for_live_search():
    studio = _candidate(item_id="studio", title="Song", artist_name="The Band")
    live = _candidate(item_id="live", title="Song (Live)", artist_name="The Band")

    match = _best_match("Song (Live)", [studio, live], search_artist="The Band")

    assert match is not None
    assert match["item_id"] == "live"
    assert match["score"] == pytest.approx(1.0)


# ── Fix round 1B: non-recording providers never exact-match ─────────

_ALBUM_MBID = "22222222-3333-4444-5555-666666666666"
_OTHER_RECORDING_MBID = "33333333-4444-5555-6666-777777777777"


def test_shared_musicbrainz_album_does_not_exact_match():
    # Controller ruling: MusicBrainzAlbum identifies the album, which every
    # track on it shares. A same-album candidate with a DIFFERENT recording
    # id must not win via the exact path; fuzzy decides instead.
    album_sharer = _candidate(
        item_id="album-sharer",
        title="Completely Different",
        artist_name="Someone Else",
        provider_ids={
            "MusicBrainzAlbum": _ALBUM_MBID,
            "MusicBrainzTrack": _OTHER_RECORDING_MBID,
        },
    )

    match = _best_match(
        "Blue Monday",
        [album_sharer, _candidate()],
        search_artist="New Order",
        search_provider_ids={"MusicBrainzAlbum": _ALBUM_MBID},
    )

    # Falls through to fuzzy: the perfect fuzzy candidate wins, not the
    # album-sharer (which the pre-whitelist code would have exact-matched).
    assert match is not None
    assert match["item_id"] == "fuzzy-1"


def test_shared_musicbrainz_album_alone_does_not_match():
    album_sharer = _candidate(
        item_id="album-sharer",
        title="Completely Different",
        artist_name="Someone Else",
        provider_ids={"MusicBrainzAlbum": _ALBUM_MBID},
    )

    match = _best_match(
        "Blue Monday",
        [album_sharer],
        search_artist="New Order",
        search_provider_ids={"MusicBrainzAlbum": _ALBUM_MBID},
    )

    assert match is None


def test_shared_local_guid_does_not_exact_match():
    local_sharer = _candidate(
        item_id="local-sharer",
        title="Completely Different",
        artist_name="Someone Else",
        guids={"local": "9999"},
    )

    match = _best_match(
        "Blue Monday",
        [local_sharer],
        search_artist="New Order",
        search_provider_ids={"local": "9999"},
    )

    assert match is None


# ── Fix round 1A: Plex Guid-exact wins integrated pre-selection ─────

_PLEX_MBID = "11111111-2222-3333-4444-555555555555"
_PLEX_SEARCH_XML = (
    '<MediaContainer size="1">'
    '<Directory type="artist" title="Metallica" key="/library/artists/1/children"/>'
    "</MediaContainer>"
)
# Fuzzy winner (exact title, no Guid, album "Metallica") vs Guid-exact
# candidate (unrelated title, different album tag, mbid Guid).
_PLEX_LEAVES_XML = (
    '<MediaContainer size="2">'
    '<Track key="/library/metadata/10" title="Enter Sandman" grandparentTitle="Metallica"'
    ' parentTitle="Metallica" duration="331000" index="1"/>'
    '<Track key="/library/metadata/11" title="Completely Different Song"'
    ' grandparentTitle="Metallica" parentTitle="Other Album" duration="200000" index="2">'
    f'<Guid id="mbid://{_PLEX_MBID}"/></Track>'
    "</MediaContainer>"
)
# No fuzzy-viable title at all: every candidate scores ~0 fuzzy.
_PLEX_LEAVES_NO_FUZZY_XML = (
    '<MediaContainer size="2">'
    '<Track key="/library/metadata/20" title="Zebra Crossing" grandparentTitle="Metallica"'
    ' parentTitle="Metallica" duration="100000" index="1"/>'
    '<Track key="/library/metadata/21" title="Quantum Potato"'
    ' grandparentTitle="Metallica" parentTitle="Other" duration="120000" index="2">'
    f'<Guid id="mbid://{_PLEX_MBID}"/></Track>'
    "</MediaContainer>"
)


class _FakePlexResp:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakePlexHttp:
    def __init__(self, leaves_xml: str) -> None:
        self._leaves_xml = leaves_xml

    async def get(self, url: str, params=None):  # noqa: ANN001
        return _FakePlexResp(_PLEX_SEARCH_XML if url == "/search" else self._leaves_xml)


class _FakePlexClient:
    def __init__(self, http) -> None:  # noqa: ANN001
        self.client = http

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_plex_guid_exact_candidate_wins_despite_losing_fuzzy_and_album():
    from src.app.core.targets.plex.search import PlexSearchManager

    manager = PlexSearchManager(_FakePlexClient(_FakePlexHttp(_PLEX_LEAVES_XML)))

    # Through the full strategy dispatch (SearchCriteria -> guard ->
    # _search_by_title_artist_album): the Guid-exact track loses fuzzy
    # pre-selection (unrelated title, wrong album) but must still win.
    results = await manager.search_library(
        title="Enter Sandman",
        artist="Metallica",
        album="Metallica",
        provider_ids={"MusicBrainzTrack": _PLEX_MBID},
    )

    assert [r["item_id"] for r in results] == ["/library/metadata/11"]
    assert results[0]["guids"] == {"mbid": _PLEX_MBID}


async def test_plex_guid_exact_candidate_wins_when_fuzzy_returns_none():
    from src.app.core.targets.plex.search import PlexSearchManager

    manager = PlexSearchManager(_FakePlexClient(_FakePlexHttp(_PLEX_LEAVES_NO_FUZZY_XML)))

    results = await manager._search_by_title_artist_album(
        title="Enter Sandman",
        artist="Metallica",
        provider_ids={"MusicBrainzTrack": _PLEX_MBID},
    )

    assert [r["item_id"] for r in results] == ["/library/metadata/21"]


async def test_plex_without_source_ids_keeps_fuzzy_preselection():
    from src.app.core.targets.plex.search import PlexSearchManager

    manager = PlexSearchManager(_FakePlexClient(_FakePlexHttp(_PLEX_LEAVES_XML)))

    results = await manager._search_by_title_artist_album(title="Enter Sandman", artist="Metallica")

    assert [r["item_id"] for r in results] == ["/library/metadata/10"]


async def test_call_search_library_threads_ids_with_signature_guard():
    from src.app.core.nodes.search import _call_search_library

    seen: dict = {}

    class _NewTarget:
        async def search_library(self, title="", duration_ms=None, provider_ids=None, isrc=None):
            seen.update(title=title, duration_ms=duration_ms, provider_ids=provider_ids, isrc=isrc)
            return []

    class _OldTarget:
        async def search_library(self, title="", duration_ms=None):
            seen.update(title=title, duration_ms=duration_ms)
            return []

    await _call_search_library(
        _NewTarget(), 123, {"MusicBrainzTrack": "x"}, "DEZ032400001", title="Song"
    )
    assert seen == {
        "title": "Song",
        "duration_ms": 123,
        "provider_ids": {"MusicBrainzTrack": "x"},
        "isrc": "DEZ032400001",
    }

    seen.clear()
    # Older signature: ids are omitted by the guard, no TypeError.
    await _call_search_library(
        _OldTarget(), 123, {"MusicBrainzTrack": "x"}, "DEZ032400001", title="Song"
    )
    assert seen == {"title": "Song", "duration_ms": 123}


@pytest.mark.parametrize("manager_cls", ["plex", "jellyfin"])
async def test_search_criteria_carries_source_ids(manager_cls):
    if manager_cls == "plex":
        from src.app.core.targets.plex.search import PlexSearchManager as Manager
    else:
        from src.app.core.targets.jellyfin.search import JellyfinSearchManager as Manager

    manager = Manager(client=None)
    seen: dict = {}

    class _RecordingStrategy:
        async def search(self, target, criteria):
            seen["criteria"] = criteria
            return []

    manager.search_strategy = _RecordingStrategy()

    await manager.search_library(
        title="Song",
        artist="Artist",
        provider_ids={"MusicBrainzTrack": _PLEX_MBID},
        isrc="DEZ032400001",
    )

    assert seen["criteria"].provider_ids == {"MusicBrainzTrack": _PLEX_MBID}
    assert seen["criteria"].isrc == "DEZ032400001"
