"""Task 8 transport tests: shared retry, infra-error propagation, factory
validation, multiset playlist updates with snapshot-restore, Jellyfin
paginated search.  All HTTP is faked; no live servers."""

from collections import Counter
from types import SimpleNamespace

import httpx
import pytest

from src.app.core.errors import (
    TargetNotConfiguredError,
    UnknownTargetError,
    UpstreamUnavailableError,
)
from src.app.core.targets.jellyfin.client import JellyfinClient
from src.app.core.targets.jellyfin.playlist import JellyfinPlaylistManager
from src.app.core.targets.jellyfin.search import JellyfinSearchManager
from src.app.core.targets.plex.playlist import PlexPlaylistManager
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.core.targets.retry import (
    call_with_retry,
    is_explicit_transient_http_error,
    is_transient_http_error,
    parse_retry_after,
)


def _http_error(status: int, headers: dict | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://target.test/x")
    response = httpx.Response(status, headers=headers or {}, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


async def _no_sleep(_delay: float) -> None:
    return None


# ── Shared retry helper ───────────────────────────────────────────


async def test_retry_recovers_and_honours_retry_after():
    calls = 0
    sleeps: list[float] = []

    async def _op():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _http_error(503, {"Retry-After": "2"})
        return "ok"

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)

    assert await call_with_retry(_op, sleep=_sleep) == "ok"
    assert calls == 2
    assert sleeps == [2.0]


async def test_retry_is_bounded_and_does_not_retry_permanent_errors():
    calls = 0

    async def _always_down():
        nonlocal calls
        calls += 1
        raise _http_error(500, {"Retry-After": "0"})

    with pytest.raises(httpx.HTTPStatusError):
        await call_with_retry(_always_down, sleep=_no_sleep)
    assert calls == 4  # first attempt + max 3 retries

    calls = 0

    async def _auth_error():
        nonlocal calls
        calls += 1
        raise _http_error(401)

    with pytest.raises(httpx.HTTPStatusError):
        await call_with_retry(_auth_error, sleep=_no_sleep)
    assert calls == 1


def test_parse_retry_after_seconds_date_and_garbage():
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after(0) == 0.0
    assert parse_retry_after("not a date") is None
    assert parse_retry_after(None) is None
    assert parse_retry_after("9999") == 60.0  # capped


def _connect_error() -> httpx.ConnectError:
    return httpx.ConnectError("boom", request=httpx.Request("POST", "http://target.test/x"))


def test_explicit_predicate_only_retries_429_and_5xx_responses():
    # Transport errors are transient-wide for reads, but ambiguous for
    # non-idempotent writes: the explicit predicate must reject them.
    assert is_transient_http_error(_connect_error()) is True
    assert is_explicit_transient_http_error(_connect_error()) is False
    timeout = httpx.ReadTimeout("boom", request=httpx.Request("POST", "http://target.test/x"))
    assert is_explicit_transient_http_error(timeout) is False
    # Server answered and rejected: safe to retry, bounded by caller.
    assert is_explicit_transient_http_error(_http_error(429)) is True
    assert is_explicit_transient_http_error(_http_error(503)) is True
    assert is_explicit_transient_http_error(_http_error(500)) is True
    # 408 and ordinary 4xx are not in the 429/5xx ruling.
    assert is_explicit_transient_http_error(_http_error(408)) is False
    assert is_explicit_transient_http_error(_http_error(401)) is False
    assert is_explicit_transient_http_error(_http_error(404)) is False


async def test_explicit_predicate_transport_error_single_attempt():
    calls = 0

    async def _op():
        nonlocal calls
        calls += 1
        raise _connect_error()

    with pytest.raises(httpx.ConnectError):
        await call_with_retry(_op, is_transient=is_explicit_transient_http_error, sleep=_no_sleep)
    assert calls == 1


async def test_explicit_predicate_503_retried_bounded():
    calls = 0

    async def _op():
        nonlocal calls
        calls += 1
        raise _http_error(503, {"Retry-After": "0"})

    with pytest.raises(httpx.HTTPStatusError):
        await call_with_retry(_op, is_transient=is_explicit_transient_http_error, sleep=_no_sleep)
    assert calls == 4  # first attempt + max 3 retries


# ── Plex infra-error propagation ──────────────────────────────────


class _FailingHttp:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def get(self, url: str, params=None):  # noqa: ANN001
        self.calls += 1
        raise self.error


class _FakePlexClient:
    def __init__(self, http) -> None:  # noqa: ANN001
        self.client = http

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_plex_search_5xx_raises_upstream_not_empty():
    # Retry-After: 0 keeps the real backoff sleep at zero in this test.
    http = _FailingHttp(_http_error(503, {"Retry-After": "0"}))
    manager = PlexSearchManager(_FakePlexClient(http))

    with pytest.raises(UpstreamUnavailableError):
        await manager.search_title_only("Song")
    assert http.calls == 4  # bounded transport retry, then loud failure


async def test_plex_playlist_search_404_is_genuinely_empty():
    http = _FailingHttp(_http_error(404))
    manager = PlexPlaylistManager(_FakePlexClient(http))
    assert await manager.search_playlists("") == []
    assert http.calls == 1  # 404 is not retried


async def test_plex_playlist_search_5xx_raises_upstream():
    http = _FailingHttp(_http_error(500, {"Retry-After": "0"}))
    manager = PlexPlaylistManager(_FakePlexClient(http))
    with pytest.raises(UpstreamUnavailableError):
        await manager.search_playlists("")


async def test_plex_get_items_5xx_raises_not_empty_playlist():
    http = _FailingHttp(_http_error(500, {"Retry-After": "0"}))
    manager = PlexPlaylistManager(_FakePlexClient(http))
    with pytest.raises(UpstreamUnavailableError):
        await manager.get_items_in_playlist("55")


async def test_plex_combined_search_propagates_upstream():
    http = _FailingHttp(_http_error(502, {"Retry-After": "0"}))
    manager = PlexSearchManager(_FakePlexClient(http))
    with pytest.raises(UpstreamUnavailableError):
        await manager._search_by_title_artist_album(title="Song", artist="Artist")


# ── Jellyfin infra-error propagation + pagination ─────────────────


class _FakeJellyfinHttp:
    """Paged Items endpoint with a 250-item server-side page cap."""

    def __init__(self, *, total: int = 450, fail_status: int | None = None) -> None:
        self.total = total
        self.fail_status = fail_status
        self.calls: list[dict] = []

    async def get(self, url: str, params=None):  # noqa: ANN001
        params = params or {}
        self.calls.append(dict(params))
        if self.fail_status is not None:
            raise _http_error(self.fail_status, {"Retry-After": "0"})
        start = int(params.get("StartIndex", 0))
        page = [
            {
                "Id": str(i),
                "Name": f"Song {i}",
                "Artists": ["Artist"],
                "Album": "Album",
                "RunTimeTicks": 200_000_0000,
            }
            for i in range(start, min(start + 250, self.total))
        ]
        total = self.total

        class _Resp:
            status_code = 200

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"Items": page, "TotalRecordCount": total}

        return _Resp()


def _jellyfin_client(http) -> JellyfinClient:  # noqa: ANN001
    client = JellyfinClient("key", "http://jellyfin.test", "user-1")
    client._client = http
    return client


async def test_jellyfin_search_paginates_beyond_first_200():
    http = _FakeJellyfinHttp(total=450)
    manager = JellyfinSearchManager(_jellyfin_client(http))

    results = await manager.search_title_only("Song")

    assert len(results) == 450
    assert len(http.calls) >= 2  # followed StartIndex paging


async def test_jellyfin_search_5xx_raises_upstream_not_empty():
    http = _FakeJellyfinHttp(fail_status=500)
    manager = JellyfinSearchManager(_jellyfin_client(http))
    with pytest.raises(UpstreamUnavailableError):
        await manager.search_title_only("Song")


async def test_jellyfin_get_items_5xx_raises_not_empty():
    http = _FakeJellyfinHttp(fail_status=503)
    manager = JellyfinPlaylistManager(_jellyfin_client(http))
    with pytest.raises(UpstreamUnavailableError):
        await manager.get_items_in_playlist("pl-1")


# ── Factory validation / shared loader ────────────────────────────


class _FakeAsyncResult:
    def __init__(self, rows) -> None:  # noqa: ANN001
        self._rows = rows

    def scalars(self):
        return SimpleNamespace(all=lambda: self._rows)


class _FakeAsyncSession:
    def __init__(self, rows) -> None:  # noqa: ANN001
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def execute(self, _stmt):
        return _FakeAsyncResult(self._rows)


def _patch_config_rows(monkeypatch, rows) -> None:  # noqa: ANN001
    monkeypatch.setattr("src.app.db.AsyncSessionLocal", lambda: _FakeAsyncSession(rows))


def _row(key: str, value: str):
    return SimpleNamespace(key=key, value=value)


async def test_factory_create_missing_config_is_not_configured_not_keyerror(monkeypatch):
    _patch_config_rows(monkeypatch, [])
    from src.app.core.targets.plex import PlexTargetFactory

    with pytest.raises(TargetNotConfiguredError):
        await PlexTargetFactory.create()


async def test_factory_decrypt_failure_maps_to_not_configured(monkeypatch):
    _patch_config_rows(
        monkeypatch,
        [_row("plex_host", "http://plex.test"), _row("plex_token", "not-encrypted")],
    )
    from src.app.core.targets.plex import PlexTargetFactory

    with pytest.raises(TargetNotConfiguredError, match="cannot be decrypted"):
        await PlexTargetFactory.create()


async def test_test_target_connection_decrypt_failure_returns_false_not_500(monkeypatch):
    _patch_config_rows(
        monkeypatch,
        [_row("plex_host", "http://plex.test"), _row("plex_token", "not-encrypted")],
    )
    from src.app.services.target import TargetService

    ok, error = await TargetService.test_target_connection("Plex", {})
    assert ok is False
    assert "cannot be decrypted" in (error or "")


async def test_test_target_connection_unknown_target(monkeypatch):
    _patch_config_rows(monkeypatch, [])
    from src.app.services.target import TargetService

    ok, error = await TargetService.test_target_connection("Nope", {})
    assert ok is False
    assert "Unknown target" in (error or "")


async def test_get_sync_target_unknown_is_422_and_unconfigured_is_409(monkeypatch):
    _patch_config_rows(monkeypatch, [])
    from src.app.services import get_sync_target
    from src.app.services.target import TargetService

    TargetService._instances.pop("Plex", None)
    try:
        with pytest.raises(UnknownTargetError) as unknown:
            await get_sync_target("Nope")
        assert unknown.value.status_code == 422

        with pytest.raises(TargetNotConfiguredError) as unconfigured:
            await get_sync_target("Plex")
        assert unconfigured.value.status_code == 409
    finally:
        TargetService._instances.pop("Plex", None)


# ── Plex multiset update + restore (primitive-level fake) ─────────


class _PlexUpdateManager(PlexPlaylistManager):
    def __init__(self, initial: list[str]) -> None:
        super().__init__(None)  # type: ignore[arg-type]
        self.state = list(initial)
        self.remove_calls: list[list[str]] = []
        self.add_calls: list[list[str]] = []
        self.fail_next_add = False
        # 1-based call numbers on which to simulate per-item failures that
        # the primitives swallow (short counts, partial state change).
        self.partial_remove_on_call: int | None = None
        self.partial_add_on_call: int | None = None

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [{"item_id": item} for item in self.state]

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        self.remove_calls.append(list(item_ids))
        if self.partial_remove_on_call == len(self.remove_calls):
            # Partial clear: a 1-item demand removes nothing; a larger
            # demand removes only the first copy.  Either way the returned
            # count is short of len(item_ids).
            if len(item_ids) > 1 and item_ids[0] in self.state:
                self.state.remove(item_ids[0])
                return 1
            return 0
        demand = Counter(item_ids)
        kept = []
        for item in self.state:
            if demand[item] > 0:
                demand[item] -= 1
            else:
                kept.append(item)
        removed = len(self.state) - len(kept)
        self.state = kept
        return removed

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        self.add_calls.append(list(item_ids))
        if self.partial_add_on_call == len(self.add_calls):
            if item_ids:
                self.state.append(item_ids[0])
                return 1
            return 0
        if self.fail_next_add:
            self.fail_next_add = False
            return 0
        self.state.extend(item_ids)
        return len(item_ids)


async def test_plex_update_uses_multiset_diff_for_duplicates():
    manager = _PlexUpdateManager(["A", "A", "B"])
    ok = await manager.update_playlist("pl", [{"item_id": "A"}, {"item_id": "C"}])
    assert ok is True
    assert manager.remove_calls == [["A", "B"]]
    assert manager.add_calls == [["C"]]
    assert manager.state == ["A", "C"]


async def test_plex_update_reorder_only_rebuilds_in_order():
    manager = _PlexUpdateManager(["A", "B"])
    ok = await manager.update_playlist("pl", [{"item_id": "B"}, {"item_id": "A"}])
    assert ok is True
    assert manager.state == ["B", "A"]


async def test_plex_update_mid_reorder_failure_restores_snapshot():
    manager = _PlexUpdateManager(["A", "B"])
    manager.fail_next_add = True
    ok = await manager.update_playlist("pl", [{"item_id": "B"}, {"item_id": "A"}])
    assert ok is False
    assert manager.state == ["A", "B"]


async def test_plex_update_failed_append_restores_snapshot():
    manager = _PlexUpdateManager(["A"])
    manager.fail_next_add = True
    ok = await manager.update_playlist("pl", [{"item_id": "A"}, {"item_id": "B"}])
    assert ok is False
    assert manager.state == ["A"]


async def test_plex_restore_partial_clear_does_not_append_snapshot():
    # Reorder B,A: rebuild removes [A,B] (call 1, ok), adds only [B]
    # (call 1, short) -> restore reads [B], its clear (remove call 2)
    # removes nothing.  Restore must NOT append the snapshot on top of
    # the remnant (old behaviour left [B, A, B]).
    manager = _PlexUpdateManager(["A", "B"])
    manager.partial_add_on_call = 1
    manager.partial_remove_on_call = 2
    ok = await manager.update_playlist("pl", [{"item_id": "B"}, {"item_id": "A"}])
    assert ok is False
    assert manager.remove_calls == [["A", "B"], ["B"]]
    assert manager.add_calls == [["B", "A"]]  # no snapshot append in restore
    assert manager.state == ["B"]  # remnant untouched, not worsened


async def test_plex_restore_partial_clear_direct():
    # Direct helper check with a multi-item remnant: clear removes only
    # the first remnant, so no snapshot append may happen.
    manager = _PlexUpdateManager(["X", "Y"])
    manager.partial_remove_on_call = 1
    restored = await manager._restore_playlist("pl", ["A", "B"])
    assert restored is False
    assert manager.add_calls == []
    assert manager.state == ["Y"]


# ── Plex removal maps entry-id lists (duplicates) ─────────────────

_DUP_ITEMS_XML = (
    '<MediaContainer size="3">'
    '<Track key="/library/metadata/100" playlistItemID="11" title="One"/>'
    '<Track key="/library/metadata/100" playlistItemID="12" title="One"/>'
    '<Track key="/library/metadata/200" playlistItemID="13" title="Two"/>'
    "</MediaContainer>"
)


class _DupHttp:
    def __init__(self) -> None:
        self.deletes: list[str] = []

    async def get(self, url: str, params=None):  # noqa: ANN001
        class _Resp:
            text = _DUP_ITEMS_XML

            def raise_for_status(self) -> None:
                return None

        return _Resp()

    async def delete(self, url: str, params=None):  # noqa: ANN001
        self.deletes.append(url)

        class _Resp:
            def raise_for_status(self) -> None:
                return None

        return _Resp()


async def test_plex_remove_one_duplicate_removes_one_entry():
    http = _DupHttp()
    manager = PlexPlaylistManager(_FakePlexClient(http))
    removed = await manager.remove_items_from_playlist("55", ["/library/metadata/100"])
    assert removed == 1
    assert http.deletes == ["/playlists/55/items/11"]


async def test_plex_remove_two_duplicates_removes_both_entries():
    http = _DupHttp()
    manager = PlexPlaylistManager(_FakePlexClient(http))
    removed = await manager.remove_items_from_playlist(
        "55", ["/library/metadata/100", "/library/metadata/100"]
    )
    assert removed == 2
    assert http.deletes == ["/playlists/55/items/11", "/playlists/55/items/12"]


# ── Jellyfin multiset update + restore (primitive-level fake) ─────


class _JellyfinUpdateManager(JellyfinPlaylistManager):
    def __init__(self, initial: list[str]) -> None:
        super().__init__(None)  # type: ignore[arg-type]
        self.state = list(initial)
        self.remove_calls: list[list[str]] = []
        self.add_calls: list[list[str]] = []
        self.fail_next_add = False
        # 1-based call numbers on which to simulate per-item failures that
        # the primitives swallow (short counts, partial state change).
        self.partial_remove_on_call: int | None = None
        self.partial_add_on_call: int | None = None

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [{"item_id": item} for item in self.state]

    async def remove_items_from_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        self.remove_calls.append(list(item_ids))
        if self.partial_remove_on_call == len(self.remove_calls):
            # Partial clear (see _PlexUpdateManager): short count returned.
            if len(item_ids) > 1 and item_ids[0] in self.state:
                self.state.remove(item_ids[0])
                return 1
            return 0
        demand = Counter(item_ids)
        kept = []
        for item in self.state:
            if demand[item] > 0:
                demand[item] -= 1
            else:
                kept.append(item)
        removed = len(self.state) - len(kept)
        self.state = kept
        return removed

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        self.add_calls.append(list(item_ids))
        if self.partial_add_on_call == len(self.add_calls):
            if item_ids:
                self.state.append(item_ids[0])
                return 1
            return 0
        if self.fail_next_add:
            self.fail_next_add = False
            return 0
        self.state.extend(item_ids)
        return len(item_ids)


async def test_jellyfin_update_uses_multiset_diff_for_duplicates():
    manager = _JellyfinUpdateManager(["A", "A", "B"])
    ok = await manager.update_playlist("pl", [{"item_id": "A"}, {"item_id": "C"}])
    assert ok is True
    assert manager.remove_calls == [["A", "B"]]
    assert manager.add_calls == [["C"]]
    assert manager.state == ["A", "C"]


async def test_jellyfin_update_mid_rebuild_failure_restores_snapshot():
    manager = _JellyfinUpdateManager(["A", "B"])
    manager.fail_next_add = True
    ok = await manager.update_playlist("pl", [{"item_id": "B"}, {"item_id": "A"}])
    assert ok is False
    assert manager.state == ["A", "B"]


async def test_jellyfin_restore_partial_clear_does_not_append_snapshot():
    # Same shape as the Plex case: rebuild add partially lands [B],
    # restore clear of [B] removes nothing -> no snapshot append
    # (old behaviour left [B, A, B]).
    manager = _JellyfinUpdateManager(["A", "B"])
    manager.partial_add_on_call = 1
    manager.partial_remove_on_call = 2
    ok = await manager.update_playlist("pl", [{"item_id": "B"}, {"item_id": "A"}])
    assert ok is False
    assert manager.remove_calls == [["A", "B"], ["B"]]
    assert manager.add_calls == [["B", "A"]]  # no snapshot append in restore
    assert manager.state == ["B"]  # remnant untouched, not worsened


async def test_jellyfin_restore_partial_clear_direct():
    manager = _JellyfinUpdateManager(["X", "Y"])
    manager.partial_remove_on_call = 1
    restored = await manager._restore_playlist("pl", ["A", "B"])
    assert restored is False
    assert manager.add_calls == []
    assert manager.state == ["Y"]


class _JellyfinEntryHttp:
    def __init__(self) -> None:
        self.deletes: list[dict] = []

    async def delete(self, url: str, params=None):  # noqa: ANN001
        self.deletes.append(dict(params or {}))

        class _Resp:
            def raise_for_status(self) -> None:
                return None

        return _Resp()


class _JellyfinEntryManager(JellyfinPlaylistManager):
    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [
            {"item_id": "A", "playlist_item_id": "e1"},
            {"item_id": "A", "playlist_item_id": "e2"},
            {"item_id": "B", "playlist_item_id": "e3"},
        ]


async def test_jellyfin_remove_one_duplicate_removes_one_entry():
    http = _JellyfinEntryHttp()
    stub_client = SimpleNamespace(user_id="u1", client=http)
    manager = _JellyfinEntryManager(stub_client)  # type: ignore[arg-type]
    removed = await manager.remove_items_from_playlist("pl", ["A"])
    assert removed == 1
    assert http.deletes == [{"UserId": "u1", "EntryIds": "e1"}]


# ── Non-idempotent writes: no retry on ambiguous transport errors ──


class _FailingJellyfinWriteHttp:
    def __init__(self, error_factory) -> None:  # noqa: ANN001
        self.error_factory = error_factory
        self.post_calls = 0

    async def post(self, url: str, params=None, json=None):  # noqa: ANN001
        self.post_calls += 1
        raise self.error_factory()


def _jellyfin_write_manager(http) -> JellyfinPlaylistManager:  # noqa: ANN001
    stub_client = SimpleNamespace(user_id="u1", client=http)
    return JellyfinPlaylistManager(stub_client)  # type: ignore[arg-type]


async def test_jellyfin_create_transport_error_single_attempt():
    http = _FailingJellyfinWriteHttp(_connect_error)
    manager = _jellyfin_write_manager(http)
    assert await manager.create_playlist("Mix", [{"item_id": "a"}]) is None
    assert http.post_calls == 1  # ambiguous: may already exist server-side


async def test_jellyfin_create_explicit_503_retried_bounded():
    http = _FailingJellyfinWriteHttp(lambda: _http_error(503, {"Retry-After": "0"}))
    manager = _jellyfin_write_manager(http)
    assert await manager.create_playlist("Mix", [{"item_id": "a"}]) is None
    assert http.post_calls == 4  # server rejected each time: safe to retry


async def test_jellyfin_add_transport_error_single_attempt():
    http = _FailingJellyfinWriteHttp(_connect_error)
    manager = _jellyfin_write_manager(http)
    assert await manager.add_items_to_playlist("pl", ["a", "b"]) == 0
    assert http.post_calls == 1


async def test_jellyfin_add_explicit_429_retried_bounded():
    http = _FailingJellyfinWriteHttp(lambda: _http_error(429, {"Retry-After": "0"}))
    manager = _jellyfin_write_manager(http)
    assert await manager.add_items_to_playlist("pl", ["a", "b"]) == 0
    assert http.post_calls == 4


class _FailingPlexWriteHttp:
    def __init__(self, error_factory) -> None:  # noqa: ANN001
        self.error_factory = error_factory
        self.send_calls = 0
        self.put_calls = 0

    def build_request(self, method: str, url: str):  # noqa: ANN001
        return SimpleNamespace(headers={})

    async def send(self, request) -> None:  # noqa: ANN001
        self.send_calls += 1
        raise self.error_factory()

    async def put(self, url: str, params=None) -> None:  # noqa: ANN001
        self.put_calls += 1
        raise self.error_factory()


class _FakePlexWriteClient:
    def __init__(self, http) -> None:  # noqa: ANN001
        self.client = http
        self.base_url = "http://plex.test"

    async def _ensure_machine_id(self) -> str:
        return "mi-1"

    def _rating_key(self, item_id: str) -> str:
        return "123"

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_plex_create_transport_error_single_attempt():
    http = _FailingPlexWriteHttp(_connect_error)
    manager = PlexPlaylistManager(_FakePlexWriteClient(http))  # type: ignore[arg-type]
    assert await manager.create_playlist("Mix", [{"item_id": "a"}]) is None
    assert http.send_calls == 1


async def test_plex_create_explicit_503_retried_bounded():
    http = _FailingPlexWriteHttp(lambda: _http_error(503, {"Retry-After": "0"}))
    manager = PlexPlaylistManager(_FakePlexWriteClient(http))  # type: ignore[arg-type]
    assert await manager.create_playlist("Mix", [{"item_id": "a"}]) is None
    assert http.send_calls == 4


async def test_plex_add_transport_error_single_attempt_per_item():
    http = _FailingPlexWriteHttp(_connect_error)
    manager = PlexPlaylistManager(_FakePlexWriteClient(http))  # type: ignore[arg-type]
    assert await manager.add_items_to_playlist("pl", ["a"]) == 0
    assert http.put_calls == 1  # ambiguous: item may already be added


async def test_plex_add_explicit_429_retried_bounded():
    http = _FailingPlexWriteHttp(lambda: _http_error(429, {"Retry-After": "0"}))
    manager = PlexPlaylistManager(_FakePlexWriteClient(http))  # type: ignore[arg-type]
    assert await manager.add_items_to_playlist("pl", ["a"]) == 0
    assert http.put_calls == 4
