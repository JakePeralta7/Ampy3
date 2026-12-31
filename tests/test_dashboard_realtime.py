"""Dashboard WebSocket protocol, API delta delivery and worker bridge tests."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app import main
from app.api import websocket as ws_api
from app.core.api_tokens import is_token_forbidden_path
from app.core.errors import BadRequestError, NotFoundError
from app.core.sources.registry import SourceRegistry
from app.db import Base
from app.models import ScheduledPlaylistSync, ScheduleTarget, SyncRun
from app.services import dashboard_realtime, schedule_service
from app.services import sync_service as sync_service_module
from app.services.dashboard_protocol import (
    DASHBOARD_DELTA_TYPE,
    DASHBOARD_HEARTBEAT_TYPE,
    DASHBOARD_SNAPSHOT_TYPE,
    dashboard_envelope,
    schedule_to_dict,
)
from app.services.sync_domain import TriggerSyncCommand
from app.services.websocket_manager import (
    OutboundConnection,
    WebSocketConnectionManager,
    reset_websocket_manager,
)
from app.settings import settings


@pytest.fixture(autouse=True)
def _isolate_realtime(monkeypatch):
    reset_websocket_manager()
    dashboard_realtime.reset_dashboard_subscriber()
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "session_ttl_hours", 168)
    yield
    reset_websocket_manager()


@pytest.fixture(autouse=True)
def _no_scheduler_or_broker_side_effects(monkeypatch):
    async def _reload():
        return None

    async def _trigger(sync):  # noqa: ANN001
        return SimpleNamespace(id=f"task-{sync.id}")

    async def _revoke(_sync_id):
        return None

    monkeypatch.setattr(
        "app.services.scheduler.SchedulerService.reload_schedules",
        staticmethod(_reload),
    )
    monkeypatch.setattr(
        "app.services.scheduler.SchedulerService.trigger_sync_now",
        staticmethod(_trigger),
    )
    monkeypatch.setattr("app.services.sync_tasks.revoke_schedule_tasks", _revoke)


class DashboardFakeWebSocket:
    def __init__(self, *, cookies=None, headers=None, url=None, wait=True):
        self.cookies = cookies or {}
        self.headers = headers or {}
        self.url = url
        self.accepted = False
        self.closed_code: int | None = None
        self.closed_reason: str | None = None
        self.sent: list[str] = []
        self._wait = wait
        self._closed = asyncio.Event()
        self._message = asyncio.Event()

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000, reason=""):
        self.closed_code = code
        self.closed_reason = reason
        self._closed.set()
        self._message.set()

    async def receive_text(self):
        if self._wait:
            await self._closed.wait()
            raise RuntimeError("client went away")
        raise RuntimeError("client went away")

    async def send_text(self, text):
        self.sent.append(text)
        self._message.set()


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def _decode(message: str) -> dict:
    return json.loads(message)


async def _seed_schedule(
    db: AsyncSession,
    *,
    user_id: str,
    name: str,
    created_at: datetime | None = None,
    last_synced_at: datetime | None = None,
    error_message: str | None = None,
    running: bool = False,
) -> int:
    sync = ScheduledPlaylistSync(
        user_id=user_id,
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name=name,
        schedule_interval="daily",
        is_active=True,
        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
        last_synced_at=last_synced_at,
        error_message=error_message,
    )
    if created_at is not None:
        sync.created_at = created_at
        sync.updated_at = created_at
    db.add(sync)
    await db.flush()
    sync_id = sync.id
    db.add(ScheduleTarget(sync_id=sync_id, target_id="Plex"))
    if running:
        db.add(
            SyncRun(
                sync_id=sync_id,
                target_id="Plex",
                status="running",
                matched_count=0,
                failed_count=0,
                execution_id="exec-running",
            )
        )
    await db.commit()
    return sync_id


# ── Protocol and snapshot ──────────────────────────────────────────────────


async def test_snapshot_is_complete_ordered_and_sanitized(session, monkeypatch):
    monkeypatch.setattr(
        SourceRegistry,
        "list_sources",
        staticmethod(
            lambda: [
                {"id": "youtube_music", "name": "YouTube Music", "secret": "nope"},
                {"id": "deezer", "name": "Deezer"},
            ]
        ),
    )
    older = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    newer = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    old_id = await _seed_schedule(
        session,
        user_id="u1",
        name="Older",
        created_at=older,
        last_synced_at=older,
        error_message="old error",
    )
    new_id = await _seed_schedule(
        session, user_id="u1", name="Newer", created_at=newer, running=True
    )
    await _seed_schedule(session, user_id="u2", name="Someone else", created_at=newer)

    data = await dashboard_realtime.build_dashboard_snapshot("u1", db=session)

    assert [s["id"] for s in data["schedules"]] == [new_id, old_id]
    assert data["schedules"][0]["status"] == "running"
    assert data["schedules"][1]["status"] is None
    assert data["schedules"][1]["last_synced_at"] is not None
    assert data["schedules"][1]["next_sync_at"] is not None
    assert data["schedules"][1]["error_message"] == "old error"
    assert data["sources"] == [
        {"id": "youtube_music", "name": "YouTube Music"},
        {"id": "deezer", "name": "Deezer"},
    ]
    assert datetime.fromisoformat(data["generated_at"]).tzinfo is not None
    # Same field set as the REST presenter.
    (model,) = await schedule_service.list_schedules_by_ids(
        session, user_id="u1", sync_ids=[new_id]
    )
    assert data["schedules"][0] == schedule_to_dict(model)

    envelope = dashboard_envelope(DASHBOARD_SNAPSHOT_TYPE, data)
    assert envelope["v"] == 1
    assert envelope["type"] == DASHBOARD_SNAPSHOT_TYPE
    assert envelope["topic"] == "dashboard"
    assert datetime.fromisoformat(envelope["ts"]).tzinfo is not None


async def test_snapshot_empty_state(session, monkeypatch):
    monkeypatch.setattr(
        SourceRegistry,
        "list_sources",
        staticmethod(lambda: [{"id": "deezer", "name": "Deezer"}]),
    )
    data = await dashboard_realtime.build_dashboard_snapshot("nobody", db=session)
    assert data["schedules"] == []
    assert data["sources"] == [{"id": "deezer", "name": "Deezer"}]
    assert data["generated_at"]


# ── WebSocket auth, origin, isolation, lifecycle ───────────────────────────


async def test_ws_dashboard_bad_origin_rejected_before_auth(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "app_url", "https://app.example.com")
    verify = AsyncMock(return_value={"plex_user_id": "u1"})
    monkeypatch.setattr(ws_api, "verify_session", verify)
    monkeypatch.setattr(ws_api, "log_security_event", AsyncMock())

    ws = DashboardFakeWebSocket(headers={"origin": "https://evil.example.com"}, wait=False)
    await ws_api.websocket_dashboard(ws)

    assert ws.closed_code == ws_api.WS_CLOSE_BAD_ORIGIN
    verify.assert_not_awaited()


async def test_ws_dashboard_unauthorized_closed_with_code(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(ws_api, "verify_session", AsyncMock(return_value=None))
    monkeypatch.setattr(ws_api, "log_security_event", AsyncMock())

    ws = DashboardFakeWebSocket(wait=False)
    await ws_api.websocket_dashboard(ws)

    assert ws.accepted is True
    assert ws.closed_code == ws_api.WS_CLOSE_UNAUTHORIZED


async def test_ws_dashboard_snapshot_is_owner_scoped_and_enveloped(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(
        ws_api,
        "verify_session",
        AsyncMock(return_value={"plex_user_id": "owner-1"}),
    )
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(
        SourceRegistry,
        "list_sources",
        staticmethod(lambda: [{"id": "deezer", "name": "Deezer"}]),
    )

    async def _snapshot(user_id):
        return {
            "schedules": [{"id": 7, "target_playlist_name": user_id}],
            "sources": [{"id": "deezer", "name": "Deezer"}],
            "generated_at": "2026-01-01T00:00:00+00:00",
        }

    maybe = AsyncMock(side_effect=_snapshot)
    monkeypatch.setattr(ws_api, "build_dashboard_snapshot", maybe)

    ws = DashboardFakeWebSocket(cookies={"ampy3_session": "x.y"}, wait=True)
    task = asyncio.create_task(ws_api.websocket_dashboard(ws))
    await _wait_for(lambda: bool(ws.sent))
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

    assert ws.accepted is True
    envelope = _decode(ws.sent[0])
    assert envelope["v"] == 1
    assert envelope["type"] == DASHBOARD_SNAPSHOT_TYPE
    assert envelope["topic"] == "dashboard"
    assert envelope["data"]["schedules"][0]["target_playlist_name"] == "owner-1"
    maybe.assert_awaited_once_with("owner-1")
    assert manager.get_connection_count("dashboard") == 0


async def test_ws_dashboard_revalidation_and_lifetime_cap(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(ws_api, "WS_REVALIDATION_INTERVAL_SECONDS", 0.02)
    user = {"plex_user_id": "owner-1"}
    monkeypatch.setattr(ws_api, "verify_session", AsyncMock(side_effect=[user, None]))
    monkeypatch.setattr(ws_api, "build_dashboard_snapshot", AsyncMock(return_value={}))
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = DashboardFakeWebSocket(cookies={"ampy3_session": "x.y"}, wait=True)
    await asyncio.wait_for(ws_api.websocket_dashboard(ws), timeout=2)
    assert ws.closed_code == ws_api.WS_CLOSE_UNAUTHORIZED

    monkeypatch.setattr(ws_api, "WS_MAX_CONNECTION_SECONDS", 0.02)
    monkeypatch.setattr(
        ws_api, "verify_session", AsyncMock(return_value={"plex_user_id": "owner-1"})
    )
    ws2 = DashboardFakeWebSocket(cookies={"ampy3_session": "x.y"}, wait=True)
    await asyncio.wait_for(ws_api.websocket_dashboard(ws2), timeout=2)
    assert ws2.closed_code == ws_api.WS_CLOSE_SESSION_EXPIRED


def test_dashboard_route_token_forbidden():
    assert is_token_forbidden_path("/api/v1/ws/dashboard", "GET") is True


def test_dashboard_route_connect_snapshot_over_real_transport(monkeypatch):
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(
        ws_api,
        "build_dashboard_snapshot",
        AsyncMock(
            return_value={
                "schedules": [],
                "sources": [{"id": "deezer", "name": "Deezer"}],
                "generated_at": "2026-01-01T00:00:00+00:00",
            }
        ),
    )
    client = TestClient(main.app, raise_server_exceptions=False)
    with client.websocket_connect("/api/v1/ws/dashboard") as websocket:
        message = websocket.receive_json()
        assert message["v"] == 1
        assert message["type"] == DASHBOARD_SNAPSHOT_TYPE
        assert message["topic"] == "dashboard"
        assert message["data"]["sources"] == [{"id": "deezer", "name": "Deezer"}]
    assert manager.get_connection_count("dashboard") == 0


async def test_dashboard_route_queued_mutation_delta_over_real_transport(monkeypatch):
    monkeypatch.setattr(
        ws_api,
        "build_dashboard_snapshot",
        AsyncMock(
            return_value={
                "schedules": [],
                "sources": [],
                "generated_at": "2026-01-01T00:00:00+00:00",
            }
        ),
    )
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = DashboardFakeWebSocket(wait=True)
    task = asyncio.create_task(ws_api.websocket_dashboard(ws))
    await _wait_for(lambda: bool(ws.sent))
    snapshot = _decode(ws.sent[0])
    assert snapshot["type"] == DASHBOARD_SNAPSHOT_TYPE

    await manager.broadcast_message(
        "dashboard",
        dashboard_envelope(
            DASHBOARD_DELTA_TYPE,
            {
                "upserts": [{"id": 9, "target_playlist_name": "X"}],
                "deleted_ids": [],
                "generated_at": "t",
            },
        ),
        owner_id="local",
    )
    await _wait_for(lambda: len(ws.sent) >= 2)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

    delta = _decode(ws.sent[1])
    assert delta["type"] == DASHBOARD_DELTA_TYPE
    assert delta["data"]["upserts"][0]["id"] == 9
    assert manager.get_connection_count("dashboard") == 0


async def test_ws_dashboard_heartbeat_and_snapshot_ordering(monkeypatch):
    monkeypatch.setattr(ws_api, "DASHBOARD_HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(
        ws_api, "build_dashboard_snapshot", AsyncMock(return_value={"schedules": []})
    )
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = DashboardFakeWebSocket(wait=True)
    task = asyncio.create_task(ws_api.websocket_dashboard(ws))
    await _wait_for(lambda: any(_decode(m)["type"] == DASHBOARD_HEARTBEAT_TYPE for m in ws.sent))
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

    messages = [_decode(m) for m in ws.sent]
    assert messages[0]["type"] == DASHBOARD_SNAPSHOT_TYPE
    heartbeat = next(m for m in messages if m["type"] == DASHBOARD_HEARTBEAT_TYPE)
    assert heartbeat["v"] == 1
    assert heartbeat["topic"] == "dashboard"
    assert datetime.fromisoformat(heartbeat["data"]["server_time"]).tzinfo is not None
    assert manager.get_connection_count("dashboard") == 0


async def test_snapshot_delta_race_holds_deltas_until_after_snapshot(monkeypatch):
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def _slow_snapshot(user_id):
        entered.set()
        await gate.wait()
        return {"schedules": [], "sources": [], "generated_at": "t"}

    monkeypatch.setattr(ws_api, "build_dashboard_snapshot", _slow_snapshot)
    manager = WebSocketConnectionManager()
    monkeypatch.setattr(ws_api, "get_websocket_manager", lambda: manager)

    ws = DashboardFakeWebSocket(wait=True)
    task = asyncio.create_task(ws_api.websocket_dashboard(ws))
    await asyncio.wait_for(entered.wait(), timeout=1)
    await manager.broadcast_message(
        "dashboard",
        dashboard_envelope(
            DASHBOARD_DELTA_TYPE, {"upserts": [], "deleted_ids": [9], "generated_at": "t"}
        ),
        owner_id="local",
    )
    # Snapshot construction is still blocked; nothing was sent yet.
    assert ws.sent == []
    gate.set()
    await _wait_for(lambda: len(ws.sent) >= 2)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task

    messages = [_decode(m) for m in ws.sent]
    assert messages[0]["type"] == DASHBOARD_SNAPSHOT_TYPE
    assert messages[1]["type"] == DASHBOARD_DELTA_TYPE
    assert messages[1]["data"]["deleted_ids"] == [9]


# ── Manager counts/cleanup include dashboard ───────────────────────────────


async def test_manager_counts_and_cleanup_include_dashboard():
    manager = WebSocketConnectionManager()
    ws1 = DashboardFakeWebSocket(wait=False)
    ws2 = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws1, "dashboard", user_id="u1")
    await manager.connect(ws2, "dashboard", user_id="u2")
    assert manager.get_connection_count("dashboard") == 2

    await manager.close_user_connections("u1", code=4001, reason="Logged out")
    assert ws1.closed_code == 4001
    assert ws2.closed_code is None
    assert manager.get_connection_count("dashboard") == 1

    await manager.close_all(code=4001, reason="Secret key rotated")
    assert ws2.closed_code == 4001
    assert manager.get_connection_count("dashboard") == 0


async def test_outbound_connection_holds_pending_until_activate():
    outbox = OutboundConnection()
    outbox.enqueue("delta-1")
    with pytest.raises(TimeoutError):
        await outbox.next_message(0.01)
    outbox.activate()
    assert await outbox.next_message(0.1) == "delta-1"
    outbox.close()
    assert await outbox.next_message(0.1) is None


async def test_outbound_overflow_closes_active_socket_for_resync():
    from app.services.websocket_manager import MAX_OUTBOUND_MESSAGES

    outbox = OutboundConnection()
    outbox.activate()
    for i in range(MAX_OUTBOUND_MESSAGES):
        outbox.enqueue(f"m{i}")
    outbox.enqueue("overflow")
    assert outbox.overflowed is True
    assert outbox._closed is True
    assert await outbox.next_message(0.1) is None


async def test_outbound_pending_overflow_closes_for_resync():
    from app.services.websocket_manager import MAX_OUTBOUND_MESSAGES

    outbox = OutboundConnection()
    for i in range(MAX_OUTBOUND_MESSAGES):
        outbox.enqueue(f"m{i}")
    outbox.enqueue("overflow")
    assert outbox.overflowed is True
    outbox.activate()  # no-op after overflow close
    assert await outbox.next_message(0.1) is None


# ── Direct API delta delivery ──────────────────────────────────────────────


@pytest.fixture
async def dashboard_socket(session, monkeypatch):
    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    other = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    await manager.connect(other, "dashboard", user_id="u2")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)
    yield ws, other
    await manager.close_all()


def _deltas(ws: DashboardFakeWebSocket) -> list[dict]:
    messages = []
    for raw in ws.sent:
        envelope = _decode(raw)
        if envelope["type"] == DASHBOARD_DELTA_TYPE:
            messages.append(envelope)
    return messages


async def test_api_mutations_emit_owner_scoped_deltas(session, dashboard_socket):
    ws, other = dashboard_socket
    sync = await schedule_service.create_schedule(
        session,
        user_id="u1",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        target_ids=["Plex"],
    )
    created = _deltas(ws)
    assert len(created) == 1
    assert created[0]["v"] == 1
    assert created[0]["topic"] == "dashboard"
    assert created[0]["data"]["upserts"][0]["id"] == sync.id
    assert created[0]["data"]["upserts"][0]["target_playlist_name"] == "Mix"
    assert created[0]["data"]["deleted_ids"] == []
    assert other.sent == []

    ws.sent.clear()
    updated = await schedule_service.update_schedule(
        session,
        sync_id=sync.id,
        user_id="u1",
        target_ids=["Plex", "Jellyfin"],
        target_playlist_name="Renamed",
        schedule_interval="weekly",
    )
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert deltas[0]["data"]["upserts"][0]["id"] == updated.id
    assert deltas[0]["data"]["upserts"][0]["target_playlist_name"] == "Renamed"
    assert sorted(deltas[0]["data"]["upserts"][0]["target_ids"]) == ["Jellyfin", "Plex"]

    ws.sent.clear()
    sync2 = await schedule_service.create_schedule(
        session,
        user_id="u1",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL2",
        target_playlist_name="Mix 2",
        schedule_interval="daily",
        target_ids=["Plex"],
    )
    ws.sent.clear()
    toggled = await schedule_service.bulk_toggle_active(
        session, user_id="u1", sync_ids=[sync.id, sync2.id], is_active=False
    )
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert {row["id"] for row in deltas[0]["data"]["upserts"]} == {toggled[0].id, toggled[1].id}
    assert all(row["is_active"] is False for row in deltas[0]["data"]["upserts"])

    ws.sent.clear()
    await schedule_service.trigger_schedule_now(session, sync_id=sync.id, user_id="u1")
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert deltas[0]["data"]["upserts"][0]["id"] == sync.id

    ws.sent.clear()
    task_ids, skipped, _syncs = await schedule_service.bulk_sync_now(
        session, user_id="u1", sync_ids=[sync.id, sync2.id]
    )
    assert task_ids and skipped == []
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert len(deltas[0]["data"]["upserts"]) == 2

    ws.sent.clear()
    await schedule_service.bulk_delete(session, user_id="u1", sync_ids=[sync.id, sync2.id])
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert set(deltas[0]["data"]["deleted_ids"]) == {sync.id, sync2.id}
    assert deltas[0]["data"]["upserts"] == []

    ws.sent.clear()
    single = await schedule_service.create_schedule(
        session,
        user_id="u1",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL3",
        target_playlist_name="Single delete",
        schedule_interval="daily",
        target_ids=["Plex"],
    )
    ws.sent.clear()
    await schedule_service.delete_schedule(session, sync_id=single.id, user_id="u1")
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert deltas[0]["data"]["deleted_ids"] == [single.id]


async def test_failed_and_rolled_back_mutations_do_not_broadcast(
    session, dashboard_socket, monkeypatch
):
    ws, _other = dashboard_socket
    with pytest.raises(BadRequestError):
        await schedule_service.create_schedule(
            session,
            user_id="u1",
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name="Bad",
            schedule_interval="not-an-interval",
            target_ids=["Plex"],
        )
    assert ws.sent == []

    # Duplicate target rows trip the unique constraint after the schedule row
    # was flushed; the rollback must not broadcast a phantom schedule.
    with pytest.raises(IntegrityError):
        await schedule_service.create_schedule(
            session,
            user_id="u1",
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name="Dup",
            schedule_interval="daily",
            target_ids=["Plex", "Plex"],
        )
    assert ws.sent == []

    sync_id = await _seed_schedule(session, user_id="u1", name="Mine")
    with pytest.raises(NotFoundError):
        await schedule_service.update_schedule(
            session, sync_id=sync_id, user_id="someone-else", target_playlist_name="Hijack"
        )
    assert ws.sent == []

    real_replace = schedule_service.replace_schedule_targets

    async def _boom(db, sid, targets):  # noqa: ANN001
        await real_replace(db, sid, targets)
        raise RuntimeError("mid-flow failure")

    monkeypatch.setattr(schedule_service, "replace_schedule_targets", _boom)
    with pytest.raises(RuntimeError):
        await schedule_service.update_schedule(
            session,
            sync_id=sync_id,
            user_id="u1",
            target_ids=["Jellyfin"],
            target_playlist_name="Renamed",
        )
    assert ws.sent == []


async def test_trigger_sync_ad_hoc_emits_dashboard_delta(session, dashboard_socket, monkeypatch):
    ws, _other = dashboard_socket

    async def _acquire(_sync_id, child_count=1):
        return "token-1"

    async def _release(*_args, **_kwargs):
        return None

    class _Task:
        id = "task-1"

    def _dispatch(**kwargs):
        return _Task()

    monkeypatch.setattr(
        sync_service_module, "list_sync_targets", AsyncMock(return_value=[{"id": "Plex"}])
    )
    monkeypatch.setattr("app.services.scheduler.acquire_dispatch_lock_async", _acquire)
    monkeypatch.setattr("app.services.scheduler.release_dispatch_lock_async", _release)
    monkeypatch.setattr("app.services.scheduler.dispatch_sync_task", _dispatch)
    monkeypatch.setattr(sync_service_module, "register_sync_task_async", AsyncMock())
    monkeypatch.setattr(sync_service_module, "broadcast_sync_event", AsyncMock())
    monkeypatch.setattr(sync_service_module, "log_event", AsyncMock())

    command = TriggerSyncCommand(
        playlist_url="https://music.youtube.com/playlist?list=PL1",
        source="youtube_music",
        target_id="Plex",
        target_playlist_name="Ad hoc",
    )
    outcome = await sync_service_module.SyncService().trigger_sync(command, "u1", session=session)
    assert outcome.sync_id is not None
    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert deltas[0]["data"]["upserts"][0]["id"] == outcome.sync_id
    assert deltas[0]["data"]["upserts"][0]["target_playlist_name"] == "Ad hoc"
    assert ws.sent and json.loads(ws.sent[0])["type"] == DASHBOARD_DELTA_TYPE


# ── Worker bridge / subscriber ─────────────────────────────────────────────


async def test_publish_dashboard_change_sync_payload_and_fail_open(monkeypatch):
    published: list[tuple[str, str]] = []

    class FakeSyncValkey:
        def publish(self, channel, payload):
            published.append((channel, payload))

    monkeypatch.setattr(
        "app.services.valkey.ValkeyService.get_sync_instance",
        lambda: FakeSyncValkey(),
    )
    dashboard_realtime.publish_dashboard_change_sync(
        user_id="u1", schedule_ids=[3, 4, 3], deleted_ids=[9]
    )
    assert len(published) == 1
    channel, raw = published[0]
    assert channel == dashboard_realtime.DASHBOARD_EVENTS_CHANNEL
    assert json.loads(raw) == {
        "v": 1,
        "user_id": "u1",
        "schedule_ids": [3, 4],
        "deleted_ids": [9],
    }

    # No owner / no ids -> no global broadcast.
    dashboard_realtime.publish_dashboard_change_sync(user_id=None, schedule_ids=[1])
    dashboard_realtime.publish_dashboard_change_sync(user_id="u1")
    assert len(published) == 1

    class Boom:
        def publish(self, *_args):
            raise RuntimeError("broker secret-token-value")

    monkeypatch.setattr("app.services.valkey.ValkeyService.get_sync_instance", lambda: Boom())
    dashboard_realtime.publish_dashboard_change_sync(user_id="u1", schedule_ids=[1])


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "[]",
        json.dumps({"v": 2, "user_id": "u", "schedule_ids": [1]}),
        json.dumps({"v": 1, "user_id": "", "schedule_ids": [1]}),
        json.dumps({"v": 1, "user_id": "u", "schedule_ids": ["1"]}),
        json.dumps({"v": 1, "user_id": "u", "schedule_ids": [True]}),
        json.dumps({"v": 1, "user_id": "u", "schedule_ids": [0]}),
        json.dumps({"v": 1, "user_id": "u", "schedule_ids": [], "deleted_ids": []}),
    ],
)
def test_parse_dashboard_signal_rejects_malformed(raw):
    assert dashboard_realtime.parse_dashboard_signal(raw) is None


def test_parse_dashboard_signal_accepts_valid_bytes():
    signal = dashboard_realtime.parse_dashboard_signal(
        json.dumps({"v": 1, "user_id": "u1", "schedule_ids": [1, 2], "deleted_ids": [3]}).encode()
    )
    assert signal is not None
    assert signal.user_id == "u1"
    assert signal.schedule_ids == (1, 2)
    assert signal.deleted_ids == (3,)


@pytest.fixture
async def dashboard_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def test_subscriber_bridge_upserts_fresh_state_owner_scoped(dashboard_factory, monkeypatch):
    async with dashboard_factory() as db:
        mine = await _seed_schedule(db, user_id="u1", name="Mine", running=True)
        theirs = await _seed_schedule(db, user_id="u2", name="Theirs")
    monkeypatch.setattr(
        SourceRegistry,
        "list_sources",
        staticmethod(lambda: [{"id": "deezer", "name": "Deezer"}]),
    )
    manager = WebSocketConnectionManager()
    ws1 = DashboardFakeWebSocket(wait=False)
    ws2 = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws1, "dashboard", user_id="u1")
    await manager.connect(ws2, "dashboard", user_id="u2")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)

    subscriber = dashboard_realtime.DashboardSubscriber(session_factory=dashboard_factory)
    # A malformed/foreign schedule id is scoped away by the fresh owner query.
    await subscriber._handle_message(
        json.dumps(
            {
                "v": 1,
                "user_id": "u1",
                "schedule_ids": [mine, theirs],
                "deleted_ids": [999],
            }
        )
    )
    assert len(ws1.sent) == 1
    delta = _decode(ws1.sent[0])
    assert delta["type"] == DASHBOARD_DELTA_TYPE
    assert [row["id"] for row in delta["data"]["upserts"]] == [mine]
    assert delta["data"]["upserts"][0]["status"] == "running"
    assert delta["data"]["upserts"][0]["target_playlist_name"] == "Mine"
    assert delta["data"]["deleted_ids"] == [999]
    assert ws2.sent == []

    await subscriber._handle_message("garbage")
    assert len(ws1.sent) == 1

    # Deletion signal routes only to the named owner.
    await subscriber._handle_message(
        json.dumps({"v": 1, "user_id": "u2", "schedule_ids": [], "deleted_ids": [theirs]})
    )
    assert len(ws2.sent) == 1
    assert _decode(ws2.sent[0])["data"]["deleted_ids"] == [theirs]
    assert _decode(ws2.sent[0])["data"]["upserts"] == []


async def test_subscriber_run_reconnects_with_backoff_and_stops(dashboard_factory, monkeypatch):
    async with dashboard_factory() as db:
        mine = await _seed_schedule(db, user_id="u1", name="Mine")

    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)

    class FakePubSub:
        def __init__(self, fail: bool, messages):
            self.fail = fail
            self.messages = list(messages)
            self.subscribed: list[str] = []
            self.closed = False
            self.block = asyncio.Event()

        async def subscribe(self, channel):
            self.subscribed.append(channel)

        async def get_message(self, ignore_subscribe_messages=True, timeout=0.0):
            if self.fail:
                raise ConnectionError("valkey down secret")
            if self.messages:
                return self.messages.pop(0)
            await self.block.wait()
            return None

        async def aclose(self):
            self.closed = True

    payload = json.dumps({"v": 1, "user_id": "u1", "schedule_ids": [mine], "deleted_ids": []})
    clients: list[FakePubSub] = []

    class FakeClient:
        def pubsub(self):
            if not clients:
                ps = FakePubSub(fail=True, messages=[])
            else:
                ps = FakePubSub(
                    fail=False,
                    messages=[{"type": "message", "data": payload}],
                )
            clients.append(ps)
            return ps

    subscriber = dashboard_realtime.DashboardSubscriber(
        client_factory=lambda: FakeClient(),
        session_factory=dashboard_factory,
        retry_min=0.01,
        retry_max=0.01,
        poll_timeout=0.01,
    )
    subscriber.start()
    await _wait_for(lambda: bool(ws.sent))
    await subscriber.stop()

    assert len(clients) >= 2
    assert clients[0].fail is True
    assert clients[0].subscribed == [dashboard_realtime.DASHBOARD_EVENTS_CHANNEL]
    assert clients[0].closed is True
    assert clients[1].subscribed == [dashboard_realtime.DASHBOARD_EVENTS_CHANNEL]
    delta = _decode(ws.sent[0])
    assert delta["type"] == DASHBOARD_DELTA_TYPE
    assert delta["data"]["upserts"][0]["id"] == mine


async def test_direct_broadcast_does_not_publish_to_valkey(session, dashboard_socket, monkeypatch):
    ws, _other = dashboard_socket
    calls: list[tuple] = []

    class Boom:
        def publish(self, *args):
            calls.append(args)
            raise AssertionError("direct web delta must not go through Valkey")

    monkeypatch.setattr("app.services.valkey.ValkeyService.get_sync_instance", lambda: Boom())
    await schedule_service.create_schedule(
        session,
        user_id="u1",
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=PL1",
        target_playlist_name="Direct",
        schedule_interval="daily",
        target_ids=["Plex"],
    )
    assert calls == []
    assert _deltas(ws)


async def test_joined_service_uow_defers_notification_until_outer_commit(
    dashboard_factory, monkeypatch
):
    from app.services.uow import service_uow

    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(SourceRegistry, "list_sources", staticmethod(lambda: []))

    async with service_uow(session_factory=dashboard_factory) as outer_db:
        sync = await schedule_service.create_schedule(
            outer_db,
            user_id="u1",
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name="Joined",
            schedule_interval="daily",
            target_ids=["Plex"],
        )
        assert _deltas(ws) == []

    deltas = _deltas(ws)
    assert len(deltas) == 1
    assert deltas[0]["data"]["upserts"][0]["id"] == sync.id
    await manager.close_all()


async def test_joined_service_uow_rollback_does_not_notify(dashboard_factory, monkeypatch):
    from app.services.uow import service_uow

    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(SourceRegistry, "list_sources", staticmethod(lambda: []))

    with pytest.raises(RuntimeError):
        async with service_uow(session_factory=dashboard_factory) as outer_db:
            await schedule_service.create_schedule(
                outer_db,
                user_id="u1",
                source="youtube_music",
                source_url="https://music.youtube.com/playlist?list=PL1",
                target_playlist_name="Joined",
                schedule_interval="daily",
                target_ids=["Plex"],
            )
            assert _deltas(ws) == []
            raise RuntimeError("boom")

    assert _deltas(ws) == []
    await manager.close_all()


async def test_bulk_sync_now_defers_notification_in_active_uow(dashboard_factory, monkeypatch):
    from app.services.scheduler import SchedulerService
    from app.services.uow import service_uow

    async with dashboard_factory() as db:
        sync = await _seed_schedule(db, user_id="u1", name="Bulk")

    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(SourceRegistry, "list_sources", staticmethod(lambda: []))
    monkeypatch.setattr(
        SchedulerService,
        "trigger_sync_now",
        AsyncMock(return_value=SimpleNamespace(id="task-1")),
    )

    with pytest.raises(RuntimeError):
        async with service_uow(session_factory=dashboard_factory) as outer_db:
            task_ids, skipped, _ = await schedule_service.bulk_sync_now(
                outer_db, user_id="u1", sync_ids=[sync]
            )
            assert task_ids == ["task-1"]
            assert skipped == []
            assert _deltas(ws) == []
            # Simulate outer rollback by raising.
            raise RuntimeError("rollback")

    # The RuntimeError was raised by us; ensure no notification leaked.
    assert _deltas(ws) == []
    await manager.close_all()


async def test_trigger_schedule_now_defers_notification_in_active_uow(
    dashboard_factory, monkeypatch
):
    from app.services.scheduler import SchedulerService
    from app.services.uow import service_uow

    async with dashboard_factory() as db:
        sync = await _seed_schedule(db, user_id="u1", name="Trigger")

    manager = WebSocketConnectionManager()
    ws = DashboardFakeWebSocket(wait=False)
    await manager.connect(ws, "dashboard", user_id="u1")
    monkeypatch.setattr(dashboard_realtime, "get_websocket_manager", lambda: manager)
    monkeypatch.setattr(SourceRegistry, "list_sources", staticmethod(lambda: []))
    monkeypatch.setattr(
        SchedulerService,
        "trigger_sync_now",
        AsyncMock(return_value=SimpleNamespace(id="task-1")),
    )

    with pytest.raises(RuntimeError):
        async with service_uow(session_factory=dashboard_factory) as outer_db:
            result, _ = await schedule_service.trigger_schedule_now(
                outer_db, sync_id=sync, user_id="u1"
            )
            assert result.id == "task-1"
            assert _deltas(ws) == []
            raise RuntimeError("rollback")

    assert _deltas(ws) == []
    await manager.close_all()
