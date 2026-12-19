"""Acceptance: human conflicts, idempotency/recovery, deep links, manual push."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from dispatch_client import DispatchClient, RetryPolicy, TransportError
from dispatch_client.testing import FakeTransport, make_response
from pydantic import SecretStr
from sqlalchemy import delete, select
from starlette.requests import Request

from src import main
from src.app.api import integrations as integrations_api
from src.app.auth import oidc, oidc_router
from src.app.auth import plex as plex_auth_module
from src.app.auth import router as auth_router
from src.app.auth.dependencies import CurrentUser
from src.app.auth.oidc import OIDC_STATE_COOKIE
from src.app.core.integrations.dispatch import client_factory
from src.app.core.integrations.dispatch.audit_plugin import Ampy3CorrelationPlugin
from src.app.core.integrations.dispatch.grouping import (
    TrackEntry,
    group_unmatched_tracks,
    make_artist_key,
)
from src.app.core.integrations.dispatch.managed_block import (
    build_initial_description,
    build_managed_content,
    syncs_view_link,
)
from src.app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
)
from src.app.schemas.integrations import IntegrationConnectionUpdate
from src.app.services import crypto as crypto_module
from src.app.services import integration_service
from src.app.settings import settings

# Public IP literal keeps fake-transport tests offline under the URL guard.
BASE_URL = "https://93.184.216.34"
PROJECT_ID = 11
TARGET = "Plex"
TOKEN = "conflict-secret-dispatch-token"
USER = "user-1"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TS = "2026-12-18T12:00:00Z"
DISPATCH_USER_ID = 7
OIDC_ISSUER = "https://issuer.example.test"
OIDC_CLIENT_ID = "ampy3-web"
OIDC_REDIRECT_URI = "https://ampy3.example.test/api/auth/oidc/callback"


def _user_json() -> dict[str, Any]:
    return {
        "id": DISPATCH_USER_ID,
        "username": "bot",
        "email": None,
        "display_name": "Bot",
        "is_instance_admin": False,
        "is_disabled": False,
        "has_password": False,
        "last_login_at": None,
        "created_at": TS,
        "updated_at": TS,
    }


def _status_json(status_id: int, category: str, name: str) -> dict[str, Any]:
    return {
        "category": category,
        "color": None,
        "created_at": TS,
        "id": status_id,
        "is_default": False,
        "name": name,
        "position_key": "a",
        "project_id": PROJECT_ID,
        "updated_at": TS,
        "wip_limit": None,
    }


def _statuses_response(*statuses: tuple[int, str, str]) -> Any:
    return make_response(200, {"items": [_status_json(*status) for status in statuses]})


def _task_json(
    *,
    task_id: int = 101,
    title: str = "Add Example Artist to library",
    status_id: int = 1,
    category: str = "todo",
    version: int = 1,
    description_json: dict[str, Any] | None = None,
    custom_fields: dict[str, Any] | None = None,
    parent_task_id: int | None = None,
    creator_id: int = DISPATCH_USER_ID,
    subtasks: list[dict[str, Any]] | None = None,
    detail: bool = False,
) -> dict[str, Any]:
    status_name = {"todo": "Todo", "in_progress": "Doing", "done": "Done"}.get(category, "Todo")
    payload: dict[str, Any] = {
        "id": task_id,
        "key": f"AMP-{task_id}",
        "task_number": task_id,
        "project_id": PROJECT_ID,
        "workspace_id": 1,
        "board_id": None,
        "parent_task_id": parent_task_id,
        "title": title,
        "description_json": description_json,
        "description_text": "",
        "priority": "none",
        "status": {
            "id": status_id,
            "name": status_name,
            "color": None,
            "position_key": "a",
            "category": category,
            "wip_limit": None,
            "is_default": False,
        },
        "status_id": status_id,
        "assignee": None,
        "assignee_id": None,
        "creator_id": creator_id,
        "due_date": None,
        "start_date": None,
        "estimate": None,
        "completed_at": None,
        "position_key": "a",
        "version": version,
        "custom_fields": custom_fields,
        "subtask_total": len(subtasks or []),
        "subtask_done": 0,
        "attachment_count": 0,
        "tag_ids": [],
        "watching": False,
        "created_at": TS,
        "updated_at": TS,
    }
    if detail or subtasks is not None:
        payload.update(
            {
                "subtasks": subtasks or [],
                "watcher_ids": [],
                "watchers": [],
                "tags": [],
                "relations": [],
            }
        )
    return payload


def _items_response(tasks: list[dict[str, Any]]) -> Any:
    return make_response(200, {"items": tasks})


def _task_response(**kwargs: Any) -> Any:
    return make_response(200, _task_json(**kwargs))


def _detail_response(**kwargs: Any) -> Any:
    return make_response(200, _task_json(detail=True, **kwargs))


def _error(status: int, code: str, message: str) -> Any:
    return make_response(status, {"code": code, "message": message})


def _patch_client(monkeypatch, transport: FakeTransport) -> None:
    def fake_build(connection: IntegrationConnection, *, async_: bool = False) -> DispatchClient:
        assert async_ is False
        return DispatchClient(
            BASE_URL,
            SecretStr(TOKEN),
            transport=transport,
            retry=RetryPolicy(max_attempts=1),
            plugins=[Ampy3CorrelationPlugin()],
        )

    monkeypatch.setattr(client_factory, "build_client", fake_build)


def _request_json(request: Any) -> dict[str, Any]:
    return json.loads((request.content or b"{}").decode("utf-8"))


@pytest.fixture(autouse=True)
def enqueued(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_enqueue(delivery_id: int, *, countdown: float | None = None) -> bool:
        calls.append({"delivery_id": delivery_id, "countdown": countdown})
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery", fake_enqueue)
    return calls


@pytest.fixture(autouse=True)
def audit_events(monkeypatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    def fake_log(event_type: str, summary: str, **kwargs: Any) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event_sync", fake_log)
    return events


def _seed_connection(
    factory,
    *,
    config_extras: dict[str, Any] | None = None,
    enabled: bool = True,
) -> int:
    with factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id=TARGET,
            enabled=enabled,
            auto_push=True,
            config={
                "base_url": BASE_URL,
                "project_id": PROJECT_ID,
                **(config_extras or {}),
            },
            secrets={"token": crypto_module.encrypt_token(TOKEN)},
            revision=1,
            state="ok",
            created_by=USER,
        )
        db.add(connection)
        db.commit()
        return connection.id


def _seed_sync(
    factory,
    *,
    tracks: list[dict[str, Any]] | None = None,
    schedule_interval: str = "daily",
) -> int:
    if tracks is None:
        tracks = [{"item_id": "t1", "title": "Alpha", "artist": "Example Artist", "album": "First"}]
    with factory() as db:
        sync = ScheduledPlaylistSync(
            user_id=USER,
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Mix",
            schedule_interval=schedule_interval,
            is_active=True,
            next_sync_at=NOW + timedelta(days=1),
            last_synced_at=NOW,
        )
        db.add(sync)
        db.flush()
        for index, track in enumerate(tracks, start=1):
            db.add(
                PlaylistTrack(
                    sync_id=sync.id,
                    position=index,
                    source_title=track.get("title", f"Track {index}"),
                    source_artist=track.get("artist", "Example Artist"),
                    source_album=track.get("album", "Album"),
                    source_duration_ms=track.get("duration_ms", 180_000),
                    item_id=track.get("item_id", f"t{index}"),
                )
            )
        db.commit()
        return sync.id


def _seed_delivery(
    factory,
    connection_id: int,
    *,
    kind: str = "manual_push",
    correlation_id: str = "corr-1",
    state: str = "pending",
    attempts: int = 0,
) -> int:
    with factory() as db:
        delivery = DispatchDelivery(
            connection_id=connection_id,
            kind=kind,
            dedupe_key=f"test:{correlation_id}",
            payload={
                "connection_id": connection_id,
                "target_id": TARGET,
                "project_id": PROJECT_ID,
            },
            state=state,
            attempts=attempts,
            correlation_id=correlation_id,
        )
        db.add(delivery)
        db.commit()
        return delivery.id


def _delivery(factory, delivery_id: int) -> DispatchDelivery:
    with factory() as db:
        return db.get(DispatchDelivery, delivery_id)


def _connection(factory, connection_id: int) -> IntegrationConnection:
    with factory() as db:
        return db.get(IntegrationConnection, connection_id)


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return NOW
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _desired_document(
    *,
    sync_id: int,
    item_id: str = "t1",
    title: str = "Alpha",
    artist: str = "Example Artist",
    album: str = "First",
    position: int = 1,
) -> dict[str, Any]:
    entry = TrackEntry(
        sync_id=sync_id,
        playlist_track_id=1,
        source="deezer",
        playlist_name="Mix",
        position=position,
        item_id=item_id,
        title=title,
        artist=artist,
        album=album,
        duration_ms=180_000,
        matched=False,
        recency=NOW,
    )
    grouped = group_unmatched_tracks([entry])
    block = build_managed_content(
        grouped.artists[0].tracks,
        target_display="Plex",
        app_url=settings.app_url,
        target_id=TARGET,
    )
    return build_initial_description(block)


def _create_active_task(
    sync_db_factory, monkeypatch, *, config_extras: dict[str, Any] | None = None
) -> dict[str, Any]:
    connection_id = _seed_connection(sync_db_factory, config_extras=config_extras)
    sync_id = _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-create")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=101, version=1),
        ]
    )
    _patch_client(monkeypatch, transport)
    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )
    assert outcome == "done"
    create_request = next(req for req in transport.requests if req.method == "POST")
    create_body = _request_json(create_request)
    with sync_db_factory() as db:
        task = db.execute(select(DispatchArtistTask)).scalar_one()
        pointer = db.execute(select(DispatchTrackPointer)).scalar_one()
    return {
        "connection_id": connection_id,
        "sync_id": sync_id,
        "delivery_id": delivery_id,
        "create_body": create_body,
        "task_id": task.id,
        "pointer_id": pointer.id,
        "track_key": pointer.track_key,
    }


class _FrozenDatetime(datetime):
    current = NOW

    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206
        return cls.current


@pytest.fixture
async def file_db(tmp_path):
    """One SQLite file shared by async API/settings sessions and sync workers."""
    from sqlalchemy import create_engine
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from src.app.db import Base

    path = tmp_path / "conflicts.db"
    async_engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async_factory = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    sync_engine = create_engine(f"sqlite:///{path.as_posix()}")
    sync_factory = sessionmaker(bind=sync_engine, expire_on_commit=False)
    try:
        yield async_factory, sync_factory
    finally:
        await async_engine.dispose()
        sync_engine.dispose()


# ── Human conflicts: close / move / delete ─────────────────────────────


@pytest.mark.parametrize(
    ("action", "response", "expected_state", "expected_pointer"),
    [
        (
            "close",
            _detail_response(task_id=101, status_id=5, category="done", version=2),
            "closed_externally",
            "suppressed",
        ),
        ("delete", _error(404, "not_found", "task missing"), "deleted_externally", "suppressed"),
    ],
)
def test_operator_close_delete_become_terminal_conflicts(
    sync_db_factory,
    monkeypatch,
    audit_events,
    action,
    response,
    expected_state,
    expected_pointer,
) -> None:
    seeded = _create_active_task(sync_db_factory, monkeypatch)
    delivery_id = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id=f"corr-{action}"
    )
    transport = FakeTransport([response])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW + timedelta(minutes=1), session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert [req.method for req in transport.requests] == ["GET"]
    with sync_db_factory() as db:
        task = db.get(DispatchArtistTask, seeded["task_id"])
        pointer = db.get(DispatchTrackPointer, seeded["pointer_id"])
        assert task is not None and task.state == expected_state
        assert pointer is not None and pointer.state == expected_pointer
    # The human edit is never overwritten and later reconciles stay write-free.
    next_delivery = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id=f"corr-{action}-next"
    )
    subsequent = FakeTransport([])
    _patch_client(monkeypatch, subsequent)
    assert (
        integration_service.process_delivery(
            next_delivery, now=NOW + timedelta(minutes=2), session_factory=sync_db_factory
        )
        == "done"
    )
    assert subsequent.requests == []
    with sync_db_factory() as db:
        assert len(db.execute(select(DispatchArtistTask)).scalars().all()) == 1
    assert not [event for event in audit_events if event["event_type"].endswith("task_resolved")]


# ── Reappearance cooldown: flapping within, new episode after ───────────


def test_operator_move_to_in_progress_keeps_task_managed(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    seeded = _create_active_task(sync_db_factory, monkeypatch)
    delivery_id = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id="corr-move"
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                status_id=2,
                category="in_progress",
                version=2,
                description_json=seeded["create_body"]["description_json"],
            )
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW + timedelta(minutes=1), session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert [req.method for req in transport.requests] == ["GET"]
    with sync_db_factory() as db:
        task = db.get(DispatchArtistTask, seeded["task_id"])
        pointer = db.get(DispatchTrackPointer, seeded["pointer_id"])
        assert task is not None
        assert task.state == "active"
        assert task.last_status_id == 2
        assert task.last_status_category == "in_progress"
        assert pointer is not None and pointer.state == "unmatched"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["unchanged"] == 1
    assert delivery.payload["counts"]["operator_owned"] == 0
    assert not [e for e in audit_events if e["event_type"].endswith("task_operator_owned")]


def test_in_progress_task_auto_resolves_after_track_matches(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    seeded = _create_active_task(
        sync_db_factory, monkeypatch, config_extras={"resolve_status_id": 5}
    )
    with sync_db_factory() as db:
        track = db.execute(select(PlaylistTrack)).scalar_one()
        db.add(
            PlaylistTrackTarget(
                playlist_track_id=track.id,
                target_id=TARGET,
                item_id="plex-matched-1",
            )
        )
        db.commit()
    delivery_id = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id="corr-move-resolve"
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                status_id=2,
                category="in_progress",
                version=2,
                description_json=seeded["create_body"]["description_json"],
            ),
            _statuses_response(
                (1, "todo", "Todo"),
                (2, "in_progress", "In Progress"),
                (5, "done", "Done"),
            ),
            _task_response(task_id=101, status_id=5, category="done", version=3),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW + timedelta(minutes=1), session_factory=sync_db_factory
    )

    assert outcome == "done"
    with sync_db_factory() as db:
        task = db.get(DispatchArtistTask, seeded["task_id"])
        assert task is not None
        assert task.state == "resolved"
        assert task.last_status_id == 5
        assert task.last_status_category == "done"
    patches = [req for req in transport.requests if req.method == "PATCH"]
    assert len(patches) == 1
    assert _request_json(patches[0]) == {"status_id": 5, "version": 2}
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["resolved"] == 1
    assert delivery.payload["counts"]["operator_owned"] == 0
    assert not [e for e in audit_events if e["event_type"].endswith("task_operator_owned")]


def test_reappearance_within_cooldown_flaps_then_creates_new_episode_after_cooldown(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    seeded = _create_active_task(
        sync_db_factory, monkeypatch, config_extras={"resolve_status_id": 5}
    )
    # Mark the track matched and let the active task auto-resolve.
    with sync_db_factory() as db:
        track = db.execute(select(PlaylistTrack)).scalar_one()
        db.add(
            PlaylistTrackTarget(
                playlist_track_id=track.id,
                target_id=TARGET,
                item_id="plex-matched-1",
            )
        )
        db.commit()
        track_id = track.id

    resolve_delivery = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id="corr-resolve"
    )
    resolve_transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=seeded["create_body"]["description_json"],
                custom_fields=seeded["create_body"]["custom_fields"],
                version=1,
            ),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=2),
        ]
    )
    _patch_client(monkeypatch, resolve_transport)
    assert (
        integration_service.process_delivery(
            resolve_delivery, now=NOW + timedelta(minutes=1), session_factory=sync_db_factory
        )
        == "done"
    )
    with sync_db_factory() as db:
        task = db.get(DispatchArtistTask, seeded["task_id"])
        assert task is not None and task.state == "resolved"

    # Track becomes unmatched again within the 7-day cooldown: flapping, no new task/writes.
    with sync_db_factory() as db:
        db.execute(
            delete(PlaylistTrackTarget).where(PlaylistTrackTarget.playlist_track_id == track_id)
        )
        db.commit()
    flap_delivery = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id="corr-flap"
    )
    flap_transport = FakeTransport([])
    _patch_client(monkeypatch, flap_transport)
    assert (
        integration_service.process_delivery(
            flap_delivery, now=NOW + timedelta(days=1), session_factory=sync_db_factory
        )
        == "done"
    )
    assert flap_transport.requests == []
    with sync_db_factory() as db:
        tasks = db.execute(select(DispatchArtistTask)).scalars().all()
        pointer = db.get(DispatchTrackPointer, seeded["pointer_id"])
        assert len(tasks) == 1
        assert tasks[0].state == "resolved"
        assert pointer is not None and pointer.state == "flapping"

    # After cooldown a genuinely new episode is created (old task stays resolved).
    episode_delivery = _seed_delivery(
        sync_db_factory, seeded["connection_id"], correlation_id="corr-episode-2"
    )
    episode_transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=202, version=1),
        ]
    )
    _patch_client(monkeypatch, episode_transport)
    assert (
        integration_service.process_delivery(
            episode_delivery, now=NOW + timedelta(days=9), session_factory=sync_db_factory
        )
        == "done"
    )
    with sync_db_factory() as db:
        tasks = (
            db.execute(select(DispatchArtistTask).order_by(DispatchArtistTask.episode))
            .scalars()
            .all()
        )
        assert [(task.episode, task.state, task.dispatch_task_id) for task in tasks] == [
            (1, "resolved", 101),
            (2, "active", 202),
        ]
        pointer = db.get(DispatchTrackPointer, seeded["pointer_id"])
        assert pointer is not None
        assert pointer.parent_artist_task_id == tasks[1].id
    assert len([req for req in episode_transport.requests if req.method == "POST"]) == 1
    assert not [req for req in episode_transport.requests if req.method == "PATCH"]
    assert any(event["event_type"] == "integration.dispatch.task_created" for event in audit_events)


# ── Create timeout recovery and duplicate deliveries ────────────────────


def test_commit_then_timeout_on_create_recovers_exactly_one_task(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    sync_id = _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-timeout")
    artist_key = make_artist_key("Example Artist")
    meta = {
        "ampy3": {
            "source": "ampy3",
            "connection_id": connection_id,
            "target_id": TARGET,
            "artist_key": artist_key,
            "artist_display": "Example Artist",
            "episode": 1,
            "canonical_url": syncs_view_link(settings.app_url, TARGET),
        }
    }
    committed = _task_json(task_id=401, custom_fields=meta)
    detail_doc = _desired_document(sync_id=sync_id)
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),  # initial recovery lookup
            TransportError("timeout after commit"),
            _items_response([committed]),  # timeout recovery finds the committed task
            _detail_response(
                task_id=401,
                description_json=detail_doc,
                custom_fields=meta,
                version=1,
            ),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    posts = [req for req in transport.requests if req.method == "POST"]
    assert len(posts) == 1
    assert posts[0].headers.get("Idempotency-Key", "").startswith("ampy3:artist:v1:")
    with sync_db_factory() as db:
        tasks = db.execute(select(DispatchArtistTask)).scalars().all()
        pointers = db.execute(select(DispatchTrackPointer)).scalars().all()
    assert len(tasks) == 1
    assert tasks[0].dispatch_task_id == 401
    assert tasks[0].state == "active"
    assert len(pointers) == 1
    assert pointers[0].parent_artist_task_id == tasks[0].id
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "done"
    assert delivery.payload["counts"]["created"] == 0
    assert delivery.payload["counts"]["adopted"] == 1
    assert not [event for event in audit_events if event["event_type"].endswith("task_created")]


def test_duplicate_delivery_for_same_artist_creates_one_task_and_one_created_event(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    first_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-dup-1")
    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-dup-2")

    first_transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=301, version=1),
        ]
    )
    _patch_client(monkeypatch, first_transport)
    assert (
        integration_service.process_delivery(first_id, now=NOW, session_factory=sync_db_factory)
        == "done"
    )
    create_body = _request_json(
        next(req for req in first_transport.requests if req.method == "POST")
    )

    second_transport = FakeTransport(
        [
            _detail_response(
                task_id=301,
                description_json=create_body["description_json"],
                custom_fields=create_body["custom_fields"],
                version=1,
            )
        ]
    )
    _patch_client(monkeypatch, second_transport)
    assert (
        integration_service.process_delivery(
            second_id, now=NOW + timedelta(seconds=1), session_factory=sync_db_factory
        )
        == "done"
    )

    assert [req.method for req in second_transport.requests] == ["GET"]
    with sync_db_factory() as db:
        tasks = db.execute(select(DispatchArtistTask)).scalars().all()
        assert len(tasks) == 1
        assert tasks[0].dispatch_task_id == 301
    assert (
        len([e for e in audit_events if e["event_type"] == "integration.dispatch.task_created"])
        == 1
    )
    created_events = [
        e for e in audit_events if e["event_type"] == "integration.dispatch.task_created"
    ]
    assert created_events[0]["actor_user_id"] == USER


# ── Manual recovery: "Push unmatched now" ──────────────────────────────


async def test_push_unmatched_now_enqueues_one_delivery_and_reconciles_counts(
    file_db, monkeypatch, audit_events
) -> None:
    async_factory, sync_factory = file_db
    queued_async: list[int] = []
    audit_async: list[dict[str, Any]] = []

    async def fake_enqueue_async(delivery_id: int) -> bool:
        queued_async.append(delivery_id)
        return True

    async def fake_log_event(event_type: str, summary: str, **kwargs) -> None:
        audit_async.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue_async)
    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "datetime", _FrozenDatetime)
    _FrozenDatetime.current = NOW

    tracks = [
        {"item_id": "new1", "title": "New Song", "artist": "New Artist", "album": "New Album"},
        {
            "item_id": "chg1",
            "title": "Changed Song",
            "artist": "Changed Artist",
            "album": "Changed Album",
        },
        {"item_id": "done1", "title": "Done Song", "artist": "Done Artist", "album": "Done Album"},
    ]
    new_key = make_artist_key("New Artist")
    changed_key = make_artist_key("Changed Artist")
    done_key = make_artist_key("Done Artist")
    assert new_key and changed_key and done_key

    # Seed connection, sync/tracks/tasks/pointers in the shared SQLite file.
    with sync_factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id=TARGET,
            enabled=True,
            auto_push=True,
            config={
                "base_url": BASE_URL,
                "project_id": PROJECT_ID,
                "resolve_status_id": 5,
            },
            secrets={"token": crypto_module.encrypt_token(TOKEN)},
            revision=1,
            state="ok",
            created_by=USER,
        )
        db.add(connection)
        db.flush()
        sync = ScheduledPlaylistSync(
            user_id=USER,
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Mix",
            schedule_interval="daily",
            is_active=True,
            next_sync_at=NOW + timedelta(days=1),
            last_synced_at=NOW,
        )
        db.add(sync)
        db.flush()
        track_rows: dict[str, PlaylistTrack] = {}
        for index, track in enumerate(tracks, start=1):
            row = PlaylistTrack(
                sync_id=sync.id,
                position=index,
                source_title=track["title"],
                source_artist=track["artist"],
                source_album=track["album"],
                source_duration_ms=180_000,
                item_id=track["item_id"],
            )
            db.add(row)
            track_rows[track["item_id"]] = row
        db.flush()
        done_track = track_rows["done1"]
        db.add(
            PlaylistTrackTarget(
                playlist_track_id=done_track.id,
                target_id=TARGET,
                item_id="plex-done-1",
            )
        )
        # Existing active task for Changed Artist (stale description -> update).
        changed_task = DispatchArtistTask(
            connection_id=connection.id,
            project_id=PROJECT_ID,
            artist_key=changed_key,
            artist_display="Changed Artist",
            episode=1,
            dispatch_task_id=101,
            last_status_id=1,
            last_status_category="todo",
            last_task_version=1,
            state="active",
            listed_count=1,
            created_at=NOW,
            updated_at=NOW,
        )
        # Existing active task for Done Artist with both tracks matched -> resolve.
        done_task = DispatchArtistTask(
            connection_id=connection.id,
            project_id=PROJECT_ID,
            artist_key=done_key,
            artist_display="Done Artist",
            episode=1,
            dispatch_task_id=102,
            last_status_id=1,
            last_status_category="todo",
            last_task_version=1,
            state="active",
            listed_count=1,
            created_at=NOW,
            updated_at=NOW,
        )
        db.add_all([changed_task, done_task])
        db.flush()
        from src.app.core.integrations.dispatch.grouping import compute_track_key

        changed_track_key = compute_track_key(
            source="deezer",
            item_id="chg1",
            title="Changed Song",
            artist="Changed Artist",
            album="Changed Album",
            duration_ms=180_000,
        )
        done_track_key = compute_track_key(
            source="deezer",
            item_id="done1",
            title="Done Song",
            artist="Done Artist",
            album="Done Album",
            duration_ms=180_000,
        )
        assert changed_track_key and done_track_key
        db.add_all(
            [
                DispatchTrackPointer(
                    connection_id=connection.id,
                    sync_id=sync.id,
                    track_key=changed_track_key,
                    artist_key=changed_key,
                    artist_display="Changed Artist",
                    state="unmatched",
                    parent_artist_task_id=changed_task.id,
                ),
                DispatchTrackPointer(
                    connection_id=connection.id,
                    sync_id=sync.id,
                    track_key=done_track_key,
                    artist_key=done_key,
                    artist_display="Done Artist",
                    state="matched",
                    parent_artist_task_id=done_task.id,
                ),
            ]
        )
        db.commit()
        sync_id = sync.id
        changed_task_id = changed_task.id
        done_task_id = done_task.id

    # "Push unmatched now" twice in the same minute -> one delivery, one enqueue.
    async with async_factory() as session:
        user = CurrentUser(plex_user_id=USER, username="operator")
        first = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=user)
        second = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=user)
    assert first.delivery_id == second.delivery_id
    assert queued_async == [first.delivery_id]
    with sync_factory() as db:
        assert len(db.execute(select(DispatchDelivery)).scalars().all()) == 1
        assert db.get(DispatchDelivery, first.delivery_id).kind == "manual_push"

    # Script the outbound calls in sorted artist-key order.
    stale_doc = _desired_document(
        sync_id=sync_id,
        item_id="chg1",
        title="Stale Song",
        artist="Changed Artist",
        album="Changed Album",
        position=2,
    )
    desired_changed_doc = _desired_document(
        sync_id=sync_id,
        item_id="chg1",
        title="Changed Song",
        artist="Changed Artist",
        album="Changed Album",
        position=2,
    )
    responses: list[Any] = []
    auth_done = False
    statuses_done = False
    for key in sorted([new_key, changed_key, done_key]):
        if key == new_key:
            if not auth_done:
                responses.append(make_response(200, _user_json()))
                auth_done = True
            responses.extend(
                [
                    _items_response([]),
                    _task_response(task_id=201, version=1),
                ]
            )
        elif key == changed_key:
            responses.extend(
                [
                    _detail_response(
                        task_id=101,
                        description_json=stale_doc,
                        version=1,
                    ),
                    _task_response(task_id=101, version=2, description_json=desired_changed_doc),
                ]
            )
        else:
            responses.append(_detail_response(task_id=102, description_json=stale_doc, version=1))
            if not statuses_done:
                responses.append(_statuses_response((1, "todo", "Todo"), (5, "done", "Done")))
                statuses_done = True
            responses.append(_task_response(task_id=102, status_id=5, category="done", version=2))

    transport = FakeTransport(responses)
    _patch_client(monkeypatch, transport)
    outcome = integration_service.process_delivery(
        first.delivery_id, now=NOW, session_factory=sync_factory
    )

    assert outcome == "done"
    delivery = _delivery(sync_factory, first.delivery_id)
    counts = delivery.payload["counts"]
    assert counts["created"] == 1
    assert counts["updated"] == 1
    assert counts["resolved"] == 1
    assert counts["unchanged"] == 0
    with sync_factory() as db:
        tasks = {
            task.dispatch_task_id: task
            for task in db.execute(select(DispatchArtistTask)).scalars().all()
        }
        assert set(tasks) == {101, 102, 201}
        assert tasks[201].state == "active"
        assert tasks[101].state == "active"
        assert tasks[102].state == "resolved"
        assert tasks[102].last_status_id == 5
        assert tasks[102].listed_count == 0
        assert db.get(DispatchArtistTask, changed_task_id).listed_count == 1
        assert db.get(DispatchArtistTask, done_task_id).state == "resolved"
    methods = [req.method for req in transport.requests]
    assert methods.count("POST") == 1
    assert methods.count("PATCH") == 2  # changed description + resolve status
    completed = [
        event
        for event in audit_events
        if event["event_type"] == "integration.dispatch.reconcile_completed"
    ]
    assert len(completed) == 1
    assert completed[0]["details"]["counts"]["created"] == 1
    assert completed[0]["details"]["counts"]["updated"] == 1
    assert completed[0]["details"]["counts"]["resolved"] == 1
    assert completed[0]["actor_user_id"] == USER
    assert TOKEN not in json.dumps(audit_events, default=str)
    assert all(TOKEN not in str(req.url) for req in transport.requests)


def test_permanent_validation_error_is_visible_without_partial_or_duplicate_task(
    sync_db_factory, monkeypatch, audit_events, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-422")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _error(422, "validation_failed", "title rejected"),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "dead"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.attempts == 1
    assert delivery.last_error_code == "validation_failed"
    assert "payload" in delivery.last_error_summary
    assert not enqueued  # permanent payload error never schedules a retry loop
    connection = _connection(sync_db_factory, connection_id)
    assert connection.last_error_code == "validation_failed"
    assert "payload" in connection.last_error_summary
    with sync_db_factory() as db:
        assert db.execute(select(DispatchArtistTask)).scalars().all() == []
    failed = [
        event
        for event in audit_events
        if event["event_type"] == "integration.dispatch.reconcile_failed"
    ]
    assert failed and failed[-1]["details"]["error_code"] == "validation_failed"

    assert (
        integration_service.process_delivery(
            delivery_id, now=NOW + timedelta(minutes=5), session_factory=sync_db_factory
        )
        == "skipped_dead"
    )
    assert len(transport.requests) == 3
    assert len([req for req in transport.requests if req.method == "POST"]) == 1


# ── Deep link after sign-in ────────────────────────────────────────────


@contextmanager
def _app_configured(value):
    state = main.app.state
    try:
        old = state.configured
        had_old = True
    except AttributeError:
        old = None
        had_old = False
    state.configured = value
    try:
        yield
    finally:
        if had_old:
            state.configured = old
        else:
            with suppress(AttributeError):
                del state.configured


async def test_oidc_deep_link_lands_on_exact_sync_target_view_and_unauthorized_errors(
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "app_url", "http://testserver")
    monkeypatch.setattr(settings, "behind_proxy", False)
    monkeypatch.setattr(settings, "trusted_proxies", [])
    monkeypatch.setattr(settings, "session_ttl_hours", 24)
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer_url", OIDC_ISSUER)
    monkeypatch.setattr(settings, "oidc_client_id", OIDC_CLIENT_ID)
    monkeypatch.setattr(settings, "oidc_client_secret", "")
    monkeypatch.setattr(settings, "oidc_redirect_uri", OIDC_REDIRECT_URI)
    monkeypatch.setattr(settings, "oidc_allowed_groups", "")
    crypto_module.reset_crypto_caches()

    discovery = SimpleNamespace(
        issuer=OIDC_ISSUER,
        authorization_endpoint=f"{OIDC_ISSUER}/authorize",
        token_endpoint=f"{OIDC_ISSUER}/token",
        jwks_uri=f"{OIDC_ISSUER}/jwks.json",
        userinfo_endpoint=None,
        metadata={},
    )
    monkeypatch.setattr(oidc_router, "fetch_discovery", AsyncMock(return_value=discovery))
    monkeypatch.setattr(
        oidc_router,
        "exchange_code",
        AsyncMock(return_value={"id_token": "fake-id-token", "access_token": "fake-access"}),
    )
    monkeypatch.setattr(
        oidc_router,
        "validate_id_token",
        AsyncMock(
            return_value={
                "sub": "sub-1",
                "preferred_username": "alice",
                "email": "alice@example.test",
            }
        ),
    )
    monkeypatch.setattr(
        oidc_router,
        "merge_userinfo",
        AsyncMock(side_effect=lambda doc, claims, token: claims),
    )
    monkeypatch.setattr(oidc_router, "create_session", AsyncMock(return_value="session.sig"))
    monkeypatch.setattr(oidc_router, "log_event", AsyncMock())
    owner_claim = AsyncMock(return_value=("oidc-owner", True))
    monkeypatch.setattr(oidc_router, "claim_or_verify_oidc_owner", owner_claim)

    deep_link = f"/syncs?sync={42}&tab=Plex"
    transport = httpx.ASGITransport(app=main.app)
    try:
        with _app_configured(True):
            async with httpx.AsyncClient(
                transport=transport, base_url="https://testserver"
            ) as client:
                login = await client.get("/api/auth/oidc/login", params={"next": deep_link})
                assert login.status_code == 302
                location = login.headers["location"]
                assert location.startswith(f"{OIDC_ISSUER}/authorize?")
                assert "access_token" not in location
                assert "id_token" not in location
                assert "token" not in location.lower()
                assert OIDC_STATE_COOKIE in client.cookies

                state_payload = oidc.decode_state_cookie(
                    client.cookies[OIDC_STATE_COOKIE],
                    crypto_module.get_oidc_state_signing_key(),
                    now=time.time(),
                )
                assert state_payload is not None
                assert state_payload["next"] == deep_link

                callback = await client.get(
                    "/api/auth/oidc/callback",
                    params={"code": "fake-code", "state": state_payload["state"]},
                )
                assert callback.status_code == 307
                assert callback.headers["location"] == deep_link
                assert "token" not in callback.headers["location"].lower()
                assert "ampy3_session=" in callback.headers.get("set-cookie", "")

            # Unauthorized OIDC login redirects to Ampy3's explanatory error key.
            owner_claim.return_value = (None, False)
            async with httpx.AsyncClient(
                transport=transport, base_url="https://testserver"
            ) as client:
                login = await client.get("/api/auth/oidc/login", params={"next": deep_link})
                assert login.status_code == 302
                state_payload = oidc.decode_state_cookie(
                    client.cookies[OIDC_STATE_COOKIE],
                    crypto_module.get_oidc_state_signing_key(),
                    now=time.time(),
                )
                assert state_payload is not None
                denied = await client.get(
                    "/api/auth/oidc/callback",
                    params={"code": "fake-code", "state": state_payload["state"]},
                )
                assert denied.status_code == 307
                assert denied.headers["location"] == "/login?error=oidc_not_authorized"
                assert "token" not in denied.headers["location"].lower()
    finally:
        crypto_module.reset_crypto_caches()


class _FakeValkey:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def eval(self, script, numkeys, *keys_and_args):
        key = keys_and_args[0]
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def set(self, key, value, ex=None):
        self.store[key] = value
        return True

    async def get(self, key):
        return self.store.get(key)

    async def getdel(self, key):
        return self.store.pop(key, None)

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
        return len(keys)


class _FakePlexResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return dict(self._payload)


class _FakePlexClient:
    user_id = 42

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get(self, url, params=None, headers=None):
        if "/pins/" in url:
            return _FakePlexResponse({"clientIdentifier": "client-id", "authToken": "plex-token"})
        assert url.endswith("/user")
        return _FakePlexResponse(
            {"id": type(self).user_id, "username": "plexuser", "email": None, "thumb": None}
        )


def _plex_callback_request() -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/auth/plex/callback",
        "headers": [
            (b"host", b"testserver"),
            (b"cookie", b"plex_pin_data=123:ABCD"),
        ],
        "client": ("203.0.113.5", 1234),
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


async def test_plex_callback_redirects_without_tokens_and_explains_unauthorized(
    monkeypatch,
) -> None:
    monkeypatch.setattr(auth_router.settings, "require_auth", True)
    monkeypatch.setattr(auth_router.settings, "behind_proxy", False)
    monkeypatch.setattr(auth_router.settings, "trusted_proxies", [])
    monkeypatch.setattr(auth_router.settings, "secret_key", "a" * 32)
    monkeypatch.setattr(auth_router.settings, "app_env", "development")
    monkeypatch.setattr(auth_router.settings, "app_url", "http://testserver")
    crypto_module.reset_crypto_caches()
    fake_valkey = _FakeValkey()
    monkeypatch.setattr(
        auth_router.ValkeyService, "get_instance", classmethod(lambda cls: fake_valkey)
    )
    monkeypatch.setattr(auth_router, "_get_client_id", AsyncMock(return_value="client-id"))
    monkeypatch.setattr(plex_auth_module.httpx, "AsyncClient", _FakePlexClient)
    monkeypatch.setattr(auth_router, "log_event", AsyncMock())
    monkeypatch.setattr(auth_router, "create_session", AsyncMock(return_value="session.sig"))
    try:
        # Unauthorized Plex identity -> Ampy3's explanatory login error, no tokens in URL.
        monkeypatch.setattr(auth_router, "_get_owner_id", AsyncMock(return_value="other-owner"))
        await auth_router._store_pin_binding(fake_valkey, "client-id", 123, "ABCD")
        denied = await auth_router.plex_callback(_plex_callback_request())
        assert denied.status_code == 307
        assert denied.headers["location"] == "/login?error=not_authorized"
        assert "token" not in denied.headers["location"].lower()

        # Redirect contract only: a successful callback always answers 307 to
        # "/" and never puts tokens or a return path in the redirect URL.
        # Persisting/restoring an SPA deep link is client-side sessionStorage
        # behaviour covered by web/src/contexts/AuthContext.test.tsx, not by
        # this backend test.
        monkeypatch.setattr(auth_router, "_get_owner_id", AsyncMock(return_value="42"))
        await auth_router._store_pin_binding(fake_valkey, "client-id", 123, "ABCD")
        success = await auth_router.plex_callback(_plex_callback_request())
        assert success.status_code == 307
        assert success.headers["location"] == "/"
        assert "token" not in success.headers["location"].lower()
        assert "sync" not in success.headers["location"].lower()
    finally:
        crypto_module.reset_crypto_caches()
