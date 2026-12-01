"""Delivery guarantees: a sync must never report success it did not achieve.

Covers the finalize-time checks that make target write failures visible:
playlist id recovery, partial-write detection and open-url error mapping.
"""

from types import SimpleNamespace

import pytest

from src.app.core.targets.jellyfin.playlist import JellyfinPlaylistManager
from src.app.core.targets.plex.playlist import PlexPlaylistManager
from src.app.services.sync_service import (
    SyncNotFoundError,
    SyncService,
    SyncTargetUnavailableError,
    SyncValidationError,
)
from src.app.worker.playlist_sync import PlaylistSync

# ── PlaylistSync: recover and update ──────────────────────────


class _FakeTarget:
    def __init__(
        self,
        *,
        found: dict | None = None,
        details: dict | None = None,
        current: list[dict] | None = None,
        update_ok: bool = True,
        created: str | None = "pl-new",
    ) -> None:
        self.found = found
        self.details = details
        self.current = current or []
        self.update_ok = update_ok
        self.created = created
        self.created_with: list[str] | None = None
        self.updated_items: list[dict] | None = None

    async def get_playlist_by_source_id(self, source_id: str):
        return self.found

    async def get_playlist_details(self, playlist_id: str):
        return self.details

    async def get_items_in_playlist(self, playlist_id: str):
        return self.current

    async def update_playlist(self, playlist_id: str, items: list[dict]) -> bool:
        self.updated_items = items
        return self.update_ok

    async def create_playlist(self, title, items, custom_metadata=None):  # noqa: ANN001
        self.created_with = [i["item_id"] for i in items]
        return self.created


class _PlaylistSync(PlaylistSync):
    """PlaylistSync with the database side removed."""

    def __init__(self, ctx, existing: str | None = None) -> None:  # noqa: ANN001
        super().__init__(ctx)
        self._existing = existing
        self.saved: list[str] = []

    def get_existing_playlist_id(self, sync_id: int) -> str | None:
        return self._existing

    def save_playlist_id(self, sync_id: int, playlist_id: str) -> None:
        self.saved.append(playlist_id)


def _ctx(target, source_url: str = "https://www.deezer.com/playlist/123"):  # noqa: ANN001
    return SimpleNamespace(
        target=target,
        target_id="Plex",
        sync_id=1,
        playlist_title="Playlist",
        source_url=source_url,
    )


async def test_recovers_playlist_id_from_target_metadata():
    target = _FakeTarget(
        found={"playlist_id": "pl-existing"},
        details={"ratingKey": "pl-existing"},
        current=[{"item_id": "a"}, {"item_id": "b"}],
    )
    sync = _PlaylistSync(_ctx(target))

    result = await sync.sync(1, "Playlist", ["a", "b"], "https://www.deezer.com/playlist/123")

    assert result == "pl-existing"
    # The recovered id is persisted so the next run does not look it up again.
    assert sync.saved == ["pl-existing"]
    # And no duplicate playlist is created.
    assert target.created_with is None


async def test_failed_update_is_an_error_not_a_success():
    target = _FakeTarget(
        details={"ratingKey": "pl-1"},
        current=[{"item_id": "stale"}],
        update_ok=False,
    )
    sync = _PlaylistSync(_ctx(target), existing="pl-1")

    with pytest.raises(RuntimeError, match="Failed to update"):
        await sync.sync(1, "Playlist", ["a"], "https://www.deezer.com/playlist/123")


async def test_create_returns_none_when_target_refuses():
    target = _FakeTarget(created=None)
    sync = _PlaylistSync(_ctx(target))

    assert await sync.sync(1, "Playlist", ["a"], "https://www.deezer.com/playlist/123") is None


# ── Target adapters: verify accepted tracks ───────────────────


class _FakeRequest:
    def __init__(self) -> None:
        self.headers = {"Content-Type": "application/x-www-form-urlencoded"}


class _FakeResponse:
    def __init__(self, text: str = "", payload: dict | None = None) -> None:
        self.text = text
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeHttp:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def build_request(self, method: str, url: str) -> _FakeRequest:
        return _FakeRequest()

    async def send(self, request: _FakeRequest) -> _FakeResponse:
        return self._response

    async def post(self, url: str, **kwargs) -> _FakeResponse:  # noqa: ANN003
        return self._response


class _FakeClient:
    base_url = "http://plex.local:32400"
    user_id = "u1"

    def __init__(self, response: _FakeResponse) -> None:
        self.client = _FakeHttp(response)

    async def _ensure_machine_id(self) -> str:
        return "machine"

    def _rating_key(self, item_id: str) -> str:
        return item_id

    def _track_out(self, item: dict) -> dict:
        return item

    def _playlist_out(self, item: dict) -> dict:
        return item

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


class _PlexManager(PlexPlaylistManager):
    def __init__(self, client, accepted: int) -> None:  # noqa: ANN001
        super().__init__(client)
        self._accepted = accepted
        self.deleted: list[str] = []

    async def add_items_to_playlist(self, playlist_id: str, item_ids: list[str]) -> int:
        return min(self._accepted, len(item_ids))

    async def delete_playlist(self, playlist_id: str) -> bool:
        self.deleted.append(playlist_id)
        return True


async def test_plex_create_discards_a_partially_written_playlist():
    client = _FakeClient(
        _FakeResponse('<MediaContainer><Playlist ratingKey="77"/></MediaContainer>')
    )
    manager = _PlexManager(client, accepted=1)
    items = [{"item_id": "a"}, {"item_id": "b"}, {"item_id": "c"}]

    result = await manager.create_playlist("Playlist", items)

    assert result is None
    assert manager.deleted == ["77"]


async def test_plex_create_reports_success_when_every_track_is_accepted():
    client = _FakeClient(
        _FakeResponse('<MediaContainer><Playlist ratingKey="77"/></MediaContainer>')
    )
    manager = _PlexManager(client, accepted=5)
    items = [{"item_id": "a"}, {"item_id": "b"}]

    assert await manager.create_playlist("Playlist", items) == "77"
    assert manager.deleted == []


class _JellyfinManager(JellyfinPlaylistManager):
    def __init__(self, client, stored: int) -> None:  # noqa: ANN001
        super().__init__(client)
        self._stored = stored
        self.deleted: list[str] = []

    async def get_items_in_playlist(self, playlist_id: str) -> list[dict]:
        return [{"item_id": str(i)} for i in range(self._stored)]

    async def delete_playlist(self, playlist_id: str) -> bool:
        self.deleted.append(playlist_id)
        return True


async def test_jellyfin_create_discards_a_partially_written_playlist():
    client = _FakeClient(_FakeResponse(payload={"Id": "jf-1"}))
    manager = _JellyfinManager(client, stored=1)
    items = [{"item_id": "a"}, {"item_id": "b"}]

    assert await manager.create_playlist("Playlist", items) is None
    assert manager.deleted == ["jf-1"]


async def test_jellyfin_create_reports_success_when_every_track_is_stored():
    client = _FakeClient(_FakeResponse(payload={"Id": "jf-1"}))
    manager = _JellyfinManager(client, stored=2)
    items = [{"item_id": "a"}, {"item_id": "b"}]

    assert await manager.create_playlist("Playlist", items) == "jf-1"
    assert manager.deleted == []


# ── Open URL: no more 200 with url=null ───────────────────────


class _Rows:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def scalars(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> bool:
        return False

    async def execute(self, _stmt):
        return _Rows(self._rows)


def _patch_session(monkeypatch, record) -> None:  # noqa: ANN001
    monkeypatch.setattr(
        "src.app.services.sync_service.AsyncSessionLocal",
        lambda: _Session([record]),
    )


def _record(target_id: str, playlist_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        user_id="owner",
        schedule_targets=[SimpleNamespace(target_id=target_id, playlist_id=playlist_id)],
    )


async def test_open_url_is_404_when_nothing_was_synced(monkeypatch):
    _patch_session(monkeypatch, _record("Plex", None))

    with pytest.raises(SyncNotFoundError):
        await SyncService().get_sync_open_url(1, "owner", "Plex")


async def test_open_url_is_422_for_an_unknown_target(monkeypatch):
    _patch_session(monkeypatch, _record("Plex", "pl-1"))

    async def _unknown(target_id: str):
        raise KeyError(f"Unknown target '{target_id}'")

    monkeypatch.setattr("src.app.services.sync_service.get_sync_target", _unknown)

    with pytest.raises(SyncValidationError):
        await SyncService().get_sync_open_url(1, "owner", "Plex")


async def test_open_url_is_502_when_the_target_fails(monkeypatch):
    _patch_session(monkeypatch, _record("Plex", "pl-1"))

    class _BrokenTarget:
        async def client_url(self, playlist_id: str) -> str:
            raise RuntimeError("plex is down")

    async def _target(target_id: str):  # noqa: ANN202
        return _BrokenTarget()

    monkeypatch.setattr("src.app.services.sync_service.get_sync_target", _target)

    with pytest.raises(SyncTargetUnavailableError):
        await SyncService().get_sync_open_url(1, "owner", "Plex")


async def test_open_url_returns_the_target_url(monkeypatch):
    _patch_session(monkeypatch, _record("Plex", "pl-1"))

    class _Target:
        async def client_url(self, playlist_id: str) -> str:
            return f"http://plex.local/playlist/{playlist_id}"

    async def _target(target_id: str):  # noqa: ANN202
        return _Target()

    monkeypatch.setattr("src.app.services.sync_service.get_sync_target", _target)

    response = await SyncService().get_sync_open_url(1, "owner", "Plex")

    assert response.url == "http://plex.local/playlist/pl-1"
