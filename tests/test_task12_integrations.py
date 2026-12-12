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


class _DeezerResp:
    def __init__(self, payload):  # noqa: ANN001
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_deezer_fetch_retries_quota_payload_then_succeeds(monkeypatch):
    import src.app.core.clients.deezer as deezer_mod

    calls = {"n": 0}

    def fake_get(url, params=None, timeout=None):  # noqa: ANN001, ARG001
        calls["n"] += 1
        if calls["n"] < 3:
            return _DeezerResp({"error": {"message": "Quota exceeded", "code": 400}})
        return _DeezerResp({"ok": True})

    monkeypatch.setattr(deezer_mod.httpx, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)

    result = DeezerClient()._fetch_sync("playlist/1")

    assert result == {"ok": True}
    assert calls["n"] == 3


def test_deezer_fetch_does_not_retry_data_errors(monkeypatch):
    import src.app.core.clients.deezer as deezer_mod

    calls = {"n": 0}

    def fake_get(url, params=None, timeout=None):  # noqa: ANN001, ARG001
        calls["n"] += 1
        return _DeezerResp({"error": {"message": "Album not found", "code": 800}})

    monkeypatch.setattr(deezer_mod.httpx, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)

    with pytest.raises(DeezerAPIError):
        DeezerClient()._fetch_sync("album/1")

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
