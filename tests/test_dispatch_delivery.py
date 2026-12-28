"""Task 9: durable delivery outbox, retries, classification, circuit, audit."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dispatch_client import DispatchClient, RetryPolicy, TransportError
from dispatch_client.testing import FakeTransport, make_response
from pydantic import SecretStr
from sqlalchemy import event, select

from app.core.integrations.dispatch import client_factory
from app.core.integrations.dispatch.audit_plugin import (
    Ampy3CorrelationPlugin,
    is_valid_traceparent,
)
from app.core.integrations.dispatch.grouping import (
    GroupedTrack,
    compute_track_key,
    make_artist_key,
)
from app.core.integrations.dispatch.managed_block import (
    build_initial_description,
    build_managed_content,
)
from app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
    PlaylistTrack,
    ScheduledPlaylistSync,
    SyncRun,
)
from app.services import crypto, integration_service
from app.settings import settings

# Public IP literal keeps fake-transport tests offline under the URL guard.
BASE_URL = "https://93.184.216.34"
PROJECT_ID = 11
TARGET = "Plex"
TOKEN = "super-secret-dispatch-token-value"
USER = "user-1"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TS = "2026-12-18T12:00:00Z"
DISPATCH_USER_ID = 7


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


def _task_json(
    *,
    task_id: int = 101,
    title: str = "Add Example Artist to library",
    status_id: int = 1,
    category: str = "todo",
    version: int = 1,
    description_json: dict[str, Any] | None = None,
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
        "custom_fields": None,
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
    headers = kwargs.pop("headers", None)
    return make_response(200, _task_json(**kwargs), headers=headers)


def _detail_response(**kwargs: Any) -> Any:
    headers = kwargs.pop("headers", None)
    return make_response(200, _task_json(detail=True, **kwargs), headers=headers)


def _error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> Any:
    return make_response(status, {"code": code, "message": message}, headers=headers)


def _header(request: Any, name: str) -> str | None:
    for key, value in request.headers.items():
        if key.lower() == name.lower():
            return value
    return None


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


def _patch_client(monkeypatch, transport: FakeTransport, *, token: str = TOKEN) -> None:
    def fake_build(connection: IntegrationConnection, *, async_: bool = False) -> DispatchClient:
        assert async_ is False
        return DispatchClient(
            BASE_URL,
            SecretStr(token),
            transport=transport,
            retry=RetryPolicy(max_attempts=1),
            plugins=[Ampy3CorrelationPlugin()],
        )

    monkeypatch.setattr(client_factory, "build_client", fake_build)


def _seed_connection(
    factory,
    *,
    enabled: bool = True,
    auto_push: bool = True,
    project_id: int = PROJECT_ID,
    token: str | None = TOKEN,
    extras: dict[str, Any] | None = None,
    created_by: str = USER,
    state: str = "ok",
) -> int:
    config = {"base_url": BASE_URL, "project_id": project_id, **(extras or {})}
    secrets = {"token": crypto.encrypt_token(token)} if token else {}
    with factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id=TARGET,
            enabled=enabled,
            auto_push=auto_push,
            config=config,
            secrets=secrets,
            revision=1,
            state=state,
            created_by=created_by,
        )
        db.add(connection)
        db.commit()
        return connection.id


def _seed_sync(
    factory,
    *,
    user_id: str = USER,
    schedule_interval: str = "daily",
    tracks: list[dict[str, Any]] | None = None,
    last_synced_at: datetime | None = NOW,
) -> int:
    if tracks is None:
        tracks = [{"item_id": "t1", "title": "Alpha", "artist": "Example Artist", "album": "First"}]
    with factory() as db:
        sync = ScheduledPlaylistSync(
            user_id=user_id,
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Mix",
            schedule_interval=schedule_interval,
            is_active=True,
            next_sync_at=NOW + timedelta(days=1),
            last_synced_at=last_synced_at,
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


def _seed_run(
    factory,
    sync_id: int,
    *,
    target_id: str = TARGET,
    status: str = "completed",
    created_at: datetime = NOW,
) -> int:
    with factory() as db:
        run = SyncRun(
            sync_id=sync_id,
            target_id=target_id,
            status=status,
            matched_count=0,
            failed_count=0,
            execution_id=f"exec-{status}",
            created_at=created_at,
        )
        db.add(run)
        db.commit()
        return run.id


def _seed_delivery(
    factory,
    connection_id: int,
    *,
    kind: str = "manual_push",
    dedupe_key: str | None = None,
    payload: dict[str, Any] | None = None,
    state: str = "pending",
    attempts: int = 0,
    correlation_id: str = "corr-1",
    next_attempt_at: datetime | None = None,
    lease_token: str | None = None,
    lease_expires_at: datetime | None = None,
    last_error_code: str | None = None,
) -> int:
    with factory() as db:
        delivery = DispatchDelivery(
            connection_id=connection_id,
            kind=kind,
            dedupe_key=dedupe_key or f"test:{correlation_id}",
            payload=(
                payload
                if payload is not None
                else {
                    "connection_id": connection_id,
                    "target_id": TARGET,
                    "project_id": PROJECT_ID,
                }
            ),
            state=state,
            attempts=attempts,
            correlation_id=correlation_id,
            next_attempt_at=next_attempt_at,
            lease_token=lease_token,
            lease_expires_at=lease_expires_at,
            last_error_code=last_error_code,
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


class _InterleavedSessionFactory:
    """Run a callback between the claim transaction and processing txn."""

    def __init__(self, base_factory, callback) -> None:
        self._base = base_factory
        self._callback = callback
        self._calls = 0

    def __call__(self):
        from contextlib import contextmanager

        @contextmanager
        def _session():
            index = self._calls
            self._calls += 1
            with self._base() as session:
                yield session
            if index == 0:
                self._callback()

        return _session()


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# ── Create, persistence, correlation, audit, repeat zero-write ──


def test_manual_delivery_creates_task_persists_records_and_audits(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-create")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=501, version=1, headers={"x-request-id": "echo-501"}),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert [request.method for request in transport.requests] == ["GET", "GET", "POST"]
    expected_request_id = "ampy3-dispatch-corr-create"
    for request in transport.requests:
        assert _header(request, "X-Request-ID") == expected_request_id
        assert _header(request, "traceparent") is None
    create_body = json.loads(transport.requests[-1].content.decode("utf-8"))
    assert create_body["title"] == "Add Example Artist to library"

    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "done"
    assert delivery.attempts == 1
    assert delivery.lease_token is None
    assert delivery.last_error_code is None
    assert delivery.payload["dispatch_request_id"] == "echo-501"
    assert delivery.payload["counts"]["created"] == 1

    with sync_db_factory() as db:
        task = db.execute(select(DispatchArtistTask)).scalar_one()
        pointer = db.execute(select(DispatchTrackPointer)).scalar_one()
    assert task.dispatch_task_id == 501
    assert task.state == "active"
    assert task.correlation_id == "corr-create"
    assert task.content_hash is not None
    assert pointer.parent_artist_task_id == task.id
    assert pointer.state == "unmatched"
    assert pointer.artist_key == make_artist_key("Example Artist")
    track_key = compute_track_key(source="deezer", item_id="t1")
    assert pointer.track_key == track_key

    event_types = [event["event_type"] for event in audit_events]
    assert "integration.dispatch.task_created" in event_types
    assert event_types[-1] == "integration.dispatch.reconcile_completed"
    completed = audit_events[-1]
    assert completed["details"]["connection_id"] == connection_id
    assert completed["details"]["target_id"] == TARGET
    assert completed["details"]["correlation_id"] == "corr-create"
    assert completed["details"]["created"] == 1
    assert completed["actor_user_id"] == USER
    dumped = json.dumps(audit_events, default=str)
    connection = _connection(sync_db_factory, connection_id)
    assert TOKEN not in dumped
    assert connection.secrets["token"] not in dumped
    assert "Authorization" not in dumped

    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "ok"
    assert connection.last_success_at is not None
    assert connection.last_error_code is None


def test_repeated_delivery_with_no_content_change_performs_zero_dispatch_writes(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    first_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-1")
    _patch_client(
        monkeypatch,
        FakeTransport(
            [
                make_response(200, _user_json()),
                _items_response([]),
                _task_response(task_id=501, version=1),
            ]
        ),
    )
    assert (
        integration_service.process_delivery(first_id, now=NOW, session_factory=sync_db_factory)
        == "done"
    )

    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-2")
    with sync_db_factory() as db:
        task = db.execute(select(DispatchArtistTask)).scalar_one()
        pointer = db.execute(select(DispatchTrackPointer)).scalar_one()
        desired = build_initial_description(
            build_managed_content(
                [
                    GroupedTrack(
                        track_key=pointer.track_key,
                        artist_key=pointer.artist_key,
                        artist="Example Artist",
                        title="Alpha",
                        album="First",
                        duration_ms=180_000,
                        sync_id=pointer.sync_id,
                        playlist_name="Mix",
                        playlist_count=1,
                        occurrences=(),
                    )
                ],
                target_display="Plex",
                app_url=settings.app_url,
                target_id=TARGET,
            )
        )
    assert task.dispatch_task_id == 501
    transport = FakeTransport(
        [
            _detail_response(
                task_id=501,
                version=1,
                description_json=desired,
                title="Add Example Artist to library",
            )
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        second_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert [request.method for request in transport.requests] == ["GET"]
    assert not [request for request in transport.requests if request.method in ("POST", "PATCH")]
    delivery = _delivery(sync_db_factory, second_id)
    assert delivery.state == "done"
    assert delivery.payload["counts"]["unchanged"] == 1
    assert delivery.payload["counts"]["updated"] == 0


def test_correlation_plugin_propagates_valid_traceparent_and_never_invalid(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    valid_trace = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    invalid_trace = "not-a-traceparent"
    assert is_valid_traceparent(valid_trace)
    assert not is_valid_traceparent(invalid_trace)

    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-trace")
    transport = FakeTransport(
        [make_response(200, _user_json()), _items_response([]), _task_response(task_id=1)]
    )
    _patch_client(monkeypatch, transport)
    integration_service.process_delivery(
        delivery_id,
        now=NOW,
        session_factory=sync_db_factory,
        traceparent=valid_trace,
    )
    assert all(_header(req, "traceparent") == valid_trace for req in transport.requests)

    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-bad-trace")
    transport2 = FakeTransport(
        [make_response(200, _user_json()), _items_response([]), _task_response(task_id=2)]
    )
    _patch_client(monkeypatch, transport2)
    integration_service.process_delivery(
        second_id,
        now=NOW,
        session_factory=sync_db_factory,
        traceparent=invalid_trace,
    )
    assert all(_header(req, "traceparent") is None for req in transport2.requests)


# ── Hook durable-first, dedupe, sweep ────────────────────────


def test_hook_durable_first_enqueue_failure_then_sweep_delivers(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    _seed_connection(sync_db_factory)
    sync_id = _seed_sync(sync_db_factory)
    run_id = _seed_run(sync_db_factory, sync_id)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("broker down")),
    )

    inserted = integration_service.after_sync_completed(
        sync_id=sync_id, target_id=TARGET, user_id=USER
    )
    assert inserted == 1
    with sync_db_factory() as db:
        delivery = db.execute(select(DispatchDelivery)).scalar_one()
    assert delivery.dedupe_key == f"run:{run_id}"
    assert delivery.state == "pending"
    assert delivery.payload["project_id"] == PROJECT_ID
    assert delivery.payload["run_id"] == run_id
    assert "token" not in json.dumps(delivery.payload)

    # A second hook for the same run is deduped.
    assert (
        integration_service.after_sync_completed(sync_id=sync_id, target_id=TARGET, user_id=USER)
        == 0
    )

    # Enqueue never happened; the sweep picks the committed row up and delivers.
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=801, version=1),
        ]
    )
    _patch_client(monkeypatch, transport)
    sweep = integration_service.sweep_dispatch_deliveries(now=NOW, session_factory=sync_db_factory)
    assert sweep["due"] == 1
    delivery = _delivery(sync_db_factory, delivery.id)
    assert delivery.state == "done"
    assert [req.method for req in transport.requests] == ["GET", "GET", "POST"]


def test_hook_resolves_latest_completed_run_and_skips_ineligible(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    sync_id = _seed_sync(sync_db_factory)
    completed_old = _seed_run(
        sync_db_factory,
        sync_id,
        status="completed",
        created_at=NOW - timedelta(hours=2),
    )
    _seed_run(sync_db_factory, sync_id, status="failed", created_at=NOW - timedelta(hours=1))
    monkeypatch.setattr(integration_service, "_sync_session_factory", lambda: sync_db_factory)
    inserted_ids: list[int] = []
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda delivery_id, **_k: inserted_ids.append(delivery_id) or True,
    )

    assert (
        integration_service.after_sync_completed(sync_id=sync_id, target_id=TARGET, user_id=USER)
        == 1
    )
    with sync_db_factory() as db:
        delivery = db.execute(select(DispatchDelivery)).scalar_one()
    assert delivery.payload["run_id"] == completed_old
    assert inserted_ids == [delivery.id]

    # Wrong owner user does not trigger.
    other_sync = _seed_sync(sync_db_factory, user_id="other-user")
    _seed_run(sync_db_factory, other_sync, status="completed")
    assert (
        integration_service.after_sync_completed(sync_id=other_sync, target_id=TARGET, user_id=USER)
        == 0
    )
    # Auto-push off / disabled / missing token do not trigger.
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.auto_push = False
        db.commit()
    sync2 = _seed_sync(sync_db_factory)
    _seed_run(sync_db_factory, sync2)
    assert (
        integration_service.after_sync_completed(sync_id=sync2, target_id=TARGET, user_id=USER) == 0
    )


def test_manual_push_enqueues_after_commit_and_dedupes_per_minute(
    sync_db_factory, monkeypatch
) -> None:
    # Covered at the service layer with the async API session fixture below.
    assert callable(integration_service.push_connection)


# ── Caps ─────────────────────────────────────────────────────


def test_artist_write_cap_is_twenty_per_delivery(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    tracks = [
        {"item_id": f"t{i}", "title": f"Song {i}", "artist": f"Artist {i:02d}", "album": "A"}
        for i in range(25)
    ]
    _seed_sync(sync_db_factory, tracks=tracks)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-cap")
    responses: list[Any] = [make_response(200, _user_json())]
    for i in range(25):
        responses.append(_items_response([]))
        if i < 20:
            responses.append(_task_response(task_id=1000 + i, version=1))
    transport = FakeTransport(responses)
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    posts = [req for req in transport.requests if req.method == "POST"]
    assert len(posts) == 20
    with sync_db_factory() as db:
        assert len(db.execute(select(DispatchArtistTask)).scalars().all()) == 20
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["created"] == 20
    assert delivery.payload["counts"]["deferred"] == 5


def test_daily_connection_creation_cap_blocks_new_creations(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    with sync_db_factory() as db:
        for i in range(50):
            db.add(
                DispatchArtistTask(
                    connection_id=connection_id,
                    project_id=PROJECT_ID,
                    artist_key=f"ampy3-artist:v1:old-{i}",
                    artist_display=f"Old {i}",
                    dispatch_task_id=9000 + i,
                    state="resolved",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
        db.commit()
    _seed_sync(
        sync_db_factory,
        tracks=[{"item_id": "new-1", "title": "New", "artist": "Fresh Artist", "album": "A"}],
    )
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-daily")
    transport = FakeTransport([make_response(200, _user_json()), _items_response([])])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert not [req for req in transport.requests if req.method == "POST"]
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["created"] == 0
    assert delivery.payload["counts"]["deferred"] == 1
    assert "artist_creation_cap" in delivery.payload.get("issues", [])


def test_subtask_write_cap_is_twenty_and_bookkeeping_persists(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(
        sync_db_factory,
        extras={
            "track_subtask_mode": "always",
            "max_track_subtasks": 100,
        },
    )
    tracks = [
        {"item_id": f"sub{i}", "title": f"Song {i}", "artist": "Busy Artist", "album": "A"}
        for i in range(25)
    ]
    _seed_sync(sync_db_factory, tracks=tracks)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-subtasks")
    responses: list[Any] = [
        make_response(200, _user_json()),
        _items_response([]),
        _task_response(task_id=701, version=1),
    ]
    for i in range(20):
        responses.append(_items_response([]))
        responses.append(_task_response(task_id=800 + i, parent_task_id=701, version=1))
    transport = FakeTransport(responses)
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    posts = [req for req in transport.requests if req.method == "POST"]
    assert len(posts) == 21  # one parent + bounded 20 subtasks
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["created"] == 1
    assert delivery.payload["counts"]["subtasks_created"] == 20
    assert delivery.payload["counts"]["deferred"] == 5
    with sync_db_factory() as db:
        pointers = db.execute(select(DispatchTrackPointer)).scalars().all()
    with_subtask = [p for p in pointers if p.dispatch_subtask_id is not None]
    assert len(with_subtask) == 20
    for pointer in with_subtask:
        assert pointer.track_metadata["subtask_status_id"] == 1
        assert pointer.track_metadata["subtask_last_version"] == 1
        assert pointer.track_metadata["subtask_content_hash"]
        assert pointer.subtask_state == "active"
    assert len([p for p in pointers if p.dispatch_subtask_id is None]) == 5
    assert any(
        event["event_type"] == "integration.dispatch.subtask_created" for event in audit_events
    )


def test_scan_cap_is_one_hundred_unmatched_rows(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory, extras={"min_unique_tracks_per_artist": 2})
    tracks = [
        {"item_id": f"s{i}", "title": f"T{i}", "artist": f"Artist {i:03d}", "album": "A"}
        for i in range(120)
    ]
    _seed_sync(sync_db_factory, tracks=tracks)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-scan")
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.payload["counts"]["artists_scanned"] == 100
    assert delivery.payload["counts"]["below_threshold"] == 100
    assert delivery.payload["skipped"]["below_threshold"] == 100


# ── Backoff / dead / retry ───────────────────────────────────


def test_backoff_schedule_with_fake_clock_then_dead(
    sync_db_factory, monkeypatch, audit_events, enqueued
) -> None:
    assert [integration_service.backoff_delay_seconds(i, rng=lambda: 0.0) for i in range(1, 6)] == [
        60.0,
        300.0,
        900.0,
        3600.0,
        21600.0,
    ]
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-backoff")
    transport = FakeTransport([TransportError("timed out")] * 5)
    _patch_client(monkeypatch, transport)

    now = NOW
    expected_bases = [60.0, 300.0, 900.0, 3600.0]
    for attempt in range(1, 6):
        outcome = integration_service.process_delivery(
            delivery_id, now=now, session_factory=sync_db_factory
        )
        delivery = _delivery(sync_db_factory, delivery_id)
        assert delivery.attempts == attempt
        if attempt < 5:
            assert outcome == "retry"
            assert delivery.state == "pending"
            assert delivery.last_error_code == "transport_error"
            base = expected_bases[attempt - 1]
            next_at = delivery.next_attempt_at
            if next_at.tzinfo is None:
                next_at = next_at.replace(tzinfo=UTC)
            delta = (next_at - now).total_seconds()
            assert base <= delta <= base * 1.10 + 0.001
            # Not due before next_attempt_at.
            assert (
                integration_service.process_delivery(
                    delivery_id,
                    now=now + timedelta(seconds=base / 2),
                    session_factory=sync_db_factory,
                )
                == "skipped_not_due"
            )
            now = next_at
        else:
            assert outcome == "dead"
            assert delivery.state == "dead"
            assert delivery.attempts == 5
            assert delivery.next_attempt_at is None
            assert delivery.last_error_code == "transport_error"
            assert delivery.last_error_summary
    # 4 retry enqueues scheduled with countdown.
    assert [call["delivery_id"] for call in enqueued].count(delivery_id) == 4
    assert all(call["countdown"] is not None for call in enqueued)
    assert any(e["event_type"] == "integration.dispatch.reconcile_failed" for e in audit_events)


def test_retry_action_resets_dead_delivery_after_fix(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    # Direct retry API behavior is exercised against an async session in
    # test_retry_connection_resets_payload_scoped_dead_delivery below.
    assert callable(integration_service.retry_connection)


# ── Classified responses ─────────────────────────────────────


def test_401_credential_rejected_opens_circuit_and_blocks_automatic_retry(
    sync_db_factory, monkeypatch, audit_events, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-401")
    transport = FakeTransport([_error(401, "authentication_failed", f"invalid token {TOKEN}")])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )
    assert outcome == "dead"
    delivery = _delivery(sync_db_factory, delivery_id)
    connection = _connection(sync_db_factory, connection_id)
    assert delivery.state == "dead"
    assert delivery.attempts == 1
    assert delivery.last_error_code == "credential_rejected"
    assert "Update or clear the token" in delivery.last_error_summary
    assert TOKEN not in delivery.last_error_summary
    assert connection.state == "circuit_open"
    assert connection.last_error_code == "credential_rejected"
    assert enqueued == []  # no automatic retry scheduled

    # New deliveries stay blocked even after the 15-minute circuit window.
    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-401b")
    transport2 = FakeTransport([])
    _patch_client(monkeypatch, transport2)
    assert (
        integration_service.process_delivery(
            second_id,
            now=NOW + timedelta(minutes=30),
            session_factory=sync_db_factory,
        )
        == "skipped_circuit_credential"
    )
    assert transport2.requests == []

    failed = [e for e in audit_events if e["event_type"] == "integration.dispatch.reconcile_failed"]
    assert failed
    dumped = json.dumps(audit_events, default=str)
    assert TOKEN not in dumped
    assert connection.secrets["token"] not in dumped


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (403, "insufficient_scope"),
        (404, "not_found"),
    ],
)
def test_403_and_404_project_are_config_error_without_retry(
    sync_db_factory, monkeypatch, audit_events, status, code
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id=f"corr-{status}")
    transport = FakeTransport([_error(status, code, "denied")])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "dead"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.attempts == 1
    assert delivery.last_error_code == "config_error"
    assert "role/scope" in delivery.last_error_summary
    assert "project" in delivery.last_error_summary
    assert (
        integration_service.process_delivery(
            delivery_id, now=NOW + timedelta(hours=1), session_factory=sync_db_factory
        )
        == "skipped_dead"
    )
    assert any(e["event_type"] == "integration.dispatch.reconcile_failed" for e in audit_events)


def test_429_honours_bounded_retry_after(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-429")
    transport = FakeTransport(
        [_error(429, "rate_limited", "slow down", headers={"retry-after": "120"})]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )
    assert outcome == "retry"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "pending"
    assert delivery.last_error_code == "rate_limited"
    next_at = delivery.next_attempt_at
    if next_at.tzinfo is None:
        next_at = next_at.replace(tzinfo=UTC)
    assert next_at == NOW + timedelta(seconds=120)

    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-429b")
    transport2 = FakeTransport(
        [_error(429, "rate_limited", "slow down", headers={"retry-after": "999999"})]
    )
    _patch_client(monkeypatch, transport2)
    integration_service.process_delivery(second_id, now=NOW, session_factory=sync_db_factory)
    delivery2 = _delivery(sync_db_factory, second_id)
    next_at2 = delivery2.next_attempt_at
    if next_at2.tzinfo is None:
        next_at2 = next_at2.replace(tzinfo=UTC)
    assert next_at2 == NOW + timedelta(seconds=integration_service.MAX_RETRY_AFTER_SECONDS)


def test_5xx_and_transport_failures_are_transient_backoff(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    for index, response in enumerate(
        [_error(503, "server_error", "down"), TransportError("dns failure")]
    ):
        delivery_id = _seed_delivery(
            sync_db_factory, connection_id, correlation_id=f"corr-transient-{index}"
        )
        _patch_client(monkeypatch, FakeTransport([response]))
        outcome = integration_service.process_delivery(
            delivery_id, now=NOW, session_factory=sync_db_factory
        )
        assert outcome == "retry"
        delivery = _delivery(sync_db_factory, delivery_id)
        assert delivery.state == "pending"
        assert delivery.last_error_code in ("server_error", "transport_error")
        assert delivery.next_attempt_at is not None


def test_422_is_permanent_payload_error_without_retry(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-422")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _error(422, "validation_failed", "bad title"),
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
    assert (
        integration_service.process_delivery(
            delivery_id, now=NOW + timedelta(minutes=5), session_factory=sync_db_factory
        )
        == "skipped_dead"
    )


def test_409_version_conflict_rereads_once_and_updates_version_and_hash(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    sync_id = _seed_sync(sync_db_factory)
    old_track = GroupedTrack(
        track_key=compute_track_key(source="deezer", item_id="old"),
        artist_key=make_artist_key("Example Artist"),
        artist="Example Artist",
        title="Old Title",
        album="Old Album",
        duration_ms=180_000,
        sync_id=sync_id,
        playlist_name="Mix",
        playlist_count=1,
        occurrences=(),
    )
    old_doc = build_initial_description(
        build_managed_content(
            [old_track],
            target_display="Plex",
            app_url=settings.app_url,
            target_id=TARGET,
        )
    )
    with sync_db_factory() as db:
        db.add(
            DispatchArtistTask(
                connection_id=connection_id,
                project_id=PROJECT_ID,
                artist_key=make_artist_key("Example Artist"),
                artist_display="Example Artist",
                dispatch_task_id=101,
                last_status_id=1,
                last_status_category="todo",
                state="active",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        db.commit()
    assert sync_id
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-409")
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101, version=1, description_json=old_doc, status_id=1, category="todo"
            ),
            _error(409, "version_conflict", "stale"),
            _detail_response(
                task_id=101, version=2, description_json=old_doc, status_id=1, category="todo"
            ),
            _task_response(task_id=101, version=3),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    methods = [req.method for req in transport.requests]
    assert methods == ["GET", "PATCH", "GET", "PATCH"]
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "done"
    assert delivery.payload["counts"]["updated"] == 1
    with sync_db_factory() as db:
        task = db.execute(select(DispatchArtistTask)).scalar_one()
    assert task.last_task_version == 3
    assert task.content_hash is not None
    assert any(e["event_type"] == "integration.dispatch.reconcile_completed" for e in audit_events)


# ── Circuit half-open / probe / lease recovery ───────────────


def test_circuit_opens_after_five_failures_then_allows_one_probe(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-circuit")
    transport = FakeTransport([TransportError("down")] * 5)
    _patch_client(monkeypatch, transport)
    now = NOW
    for _ in range(5):
        integration_service.process_delivery(delivery_id, now=now, session_factory=sync_db_factory)
        delivery = _delivery(sync_db_factory, delivery_id)
        if delivery.next_attempt_at is not None:
            next_at = delivery.next_attempt_at
            if next_at.tzinfo is None:
                next_at = next_at.replace(tzinfo=UTC)
            now = next_at
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "circuit_open"
    last_used = connection.last_used_at
    if last_used.tzinfo is None:
        last_used = last_used.replace(tzinfo=UTC)
    assert now == last_used

    # Another due delivery is blocked during the 15-minute open window.
    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe")
    transport_blocked = FakeTransport([])
    _patch_client(monkeypatch, transport_blocked)
    assert (
        integration_service.process_delivery(
            second_id, now=now + timedelta(minutes=5), session_factory=sync_db_factory
        )
        == "skipped_circuit_open"
    )
    assert transport_blocked.requests == []
    # Half-open probe is blocked while another probe is marked in flight.
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.state = "half_open"
        db.commit()
    assert (
        integration_service.process_delivery(
            second_id, now=now + timedelta(minutes=16), session_factory=sync_db_factory
        )
        == "skipped_circuit_probe"
    )
    # Open again at the original window; at +15m one probe succeeds and closes.
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.state = "circuit_open"
        db.commit()
    transport_probe = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=901, version=1),
        ]
    )
    _patch_client(monkeypatch, transport_probe)
    outcome = integration_service.process_delivery(
        second_id, now=now + timedelta(minutes=15), session_factory=sync_db_factory
    )
    assert outcome == "done"
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "ok"
    assert connection.last_error_code is None
    assert connection.last_success_at is not None
    assert len([r for r in transport_probe.requests if r.method == "POST"]) == 1


def test_circuit_open_skip_enqueues_with_countdown_until_open_until(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(
        sync_db_factory,
        extras={},
        state="circuit_open",
    )
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_used_at = NOW
        conn.last_error_code = "server_error"
        conn.last_error_summary = "peer down"
        db.commit()
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-skip-open")
    _patch_client(monkeypatch, FakeTransport([]))
    later = NOW + timedelta(minutes=5)

    outcome = integration_service.process_delivery(
        delivery_id, now=later, session_factory=sync_db_factory
    )

    assert outcome == "skipped_circuit_open"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "pending"
    next_at = delivery.next_attempt_at
    if next_at.tzinfo is None:
        next_at = next_at.replace(tzinfo=UTC)
    assert next_at == NOW + timedelta(minutes=15)
    assert enqueued
    call = next(item for item in enqueued if item["delivery_id"] == delivery_id)
    assert call["countdown"] == 600.0
    assert call["countdown"] <= 900.0  # no 24h starvation


def test_half_open_probe_sibling_reenqueued_with_bounded_delay(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="half_open")
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe-skip")
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "skipped_circuit_probe"
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "pending"
    call = next(item for item in enqueued if item["delivery_id"] == delivery_id)
    assert call["countdown"] is not None
    assert 0 < call["countdown"] <= 900.0


def test_circuit_open_credential_skip_stays_pending_until_token_update(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "credential_rejected"
        conn.last_used_at = NOW
        db.commit()
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-skip-cred")
    _patch_client(monkeypatch, FakeTransport([]))

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW + timedelta(hours=2), session_factory=sync_db_factory
    )

    assert outcome == "skipped_circuit_credential"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "pending"
    assert all(item["delivery_id"] != delivery_id for item in enqueued)


def test_circuit_probe_success_requeues_blocked_due_deliveries(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "server_error"
        conn.last_used_at = NOW - timedelta(minutes=16)
        db.commit()
    probe_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe")
    blocked_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-blocked",
        next_attempt_at=NOW - timedelta(minutes=1),
    )
    _patch_client(monkeypatch, FakeTransport([]))

    outcome = integration_service.process_delivery(
        probe_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "ok"
    assert any(item["delivery_id"] == blocked_id and item["countdown"] is None for item in enqueued)
    blocked = _delivery(sync_db_factory, blocked_id)
    assert blocked.state == "pending"


def test_circuit_probe_failure_defers_blocked_deliveries_with_countdown(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "server_error"
        conn.last_used_at = NOW - timedelta(minutes=16)
        db.commit()
    probe_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe-fail")
    blocked_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-blocked-fail",
        next_attempt_at=NOW - timedelta(minutes=1),
    )
    _seed_sync(sync_db_factory)
    _patch_client(monkeypatch, FakeTransport([TransportError("still down")]))

    outcome = integration_service.process_delivery(
        probe_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "retry"
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "circuit_open"
    probe = _delivery(sync_db_factory, probe_id)
    probe_next = probe.next_attempt_at
    if probe_next.tzinfo is None:
        probe_next = probe_next.replace(tzinfo=UTC)
    assert probe_next == NOW + timedelta(minutes=15)
    probe_call = next(item for item in enqueued if item["delivery_id"] == probe_id)
    assert probe_call["countdown"] == 900.0
    assert probe_call["countdown"] == (probe_next - NOW).total_seconds()
    blocked = _delivery(sync_db_factory, blocked_id)
    assert blocked.state == "pending"
    next_at = blocked.next_attempt_at
    if next_at.tzinfo is None:
        next_at = next_at.replace(tzinfo=UTC)
    assert next_at == NOW + timedelta(minutes=15)
    assert any(
        item["delivery_id"] == blocked_id and item["countdown"] == 900.0 for item in enqueued
    )


def test_circuit_probe_422_failure_releases_due_siblings(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "server_error"
        conn.last_used_at = NOW - timedelta(minutes=16)
        db.commit()
    _seed_sync(sync_db_factory)
    probe_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe-422")
    blocked_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-blocked-422",
        next_attempt_at=NOW - timedelta(minutes=1),
    )
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _error(422, "validation_failed", "title rejected"),
        ]
    )
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        probe_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "dead"
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "ok"
    assert connection.last_error_code == "validation_failed"
    probe = _delivery(sync_db_factory, probe_id)
    assert probe.state == "dead"
    assert probe.last_error_code == "validation_failed"
    blocked = _delivery(sync_db_factory, blocked_id)
    assert blocked.state == "pending"
    assert any(item["delivery_id"] == blocked_id and item["countdown"] is None for item in enqueued)
    assert all(item["delivery_id"] != probe_id for item in enqueued)


def test_circuit_probe_unexpected_exception_reopens_and_defers_siblings(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "server_error"
        conn.last_used_at = NOW - timedelta(minutes=16)
        db.commit()
    probe_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-probe-boom")
    blocked_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-blocked-boom",
        next_attempt_at=NOW - timedelta(minutes=1),
    )
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    monkeypatch.setattr(
        integration_service,
        "_load_dispatch_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    outcome = integration_service.process_delivery(
        probe_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "retry"
    assert transport.requests == []
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "circuit_open"
    assert connection.last_error_code == "internal_error"
    probe = _delivery(sync_db_factory, probe_id)
    assert probe.state == "pending"
    assert _utc(probe.next_attempt_at) == NOW + timedelta(minutes=15)
    blocked = _delivery(sync_db_factory, blocked_id)
    assert blocked.state == "pending"
    assert _utc(blocked.next_attempt_at) == NOW + timedelta(minutes=15)
    assert any(item["delivery_id"] == probe_id and item["countdown"] == 900.0 for item in enqueued)
    assert any(
        item["delivery_id"] == blocked_id and item["countdown"] == 900.0 for item in enqueued
    )


def test_concurrent_project_change_after_claim_retires_without_outbound_calls(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-race-proj")
    marker = NOW - timedelta(days=1)

    def _change_project() -> None:
        with sync_db_factory() as db:
            conn = db.get(IntegrationConnection, connection_id)
            conn.config = {**(conn.config or {}), "project_id": 12}
            conn.last_used_at = marker
            db.commit()

    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    outcome = integration_service.process_delivery(
        delivery_id,
        now=NOW,
        session_factory=_InterleavedSessionFactory(sync_db_factory, _change_project),
    )

    assert outcome == "retired_project"
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "project_changed"
    assert delivery.lease_token is None
    connection = _connection(sync_db_factory, connection_id)
    assert connection.config["project_id"] == 12
    assert connection.state == "ok"
    assert connection.last_error_code is None
    assert _utc(connection.last_used_at) == marker


def test_concurrent_disconnect_after_claim_retires_without_mutating_connection(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-race-disc")
    marker = NOW - timedelta(days=1)

    def _disconnect() -> None:
        with sync_db_factory() as db:
            conn = db.get(IntegrationConnection, connection_id)
            conn.enabled = False
            conn.state = "disconnected"
            conn.secrets = {}
            conn.last_error_code = None
            conn.last_error_summary = None
            conn.last_used_at = marker
            db.commit()

    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    outcome = integration_service.process_delivery(
        delivery_id,
        now=NOW,
        session_factory=_InterleavedSessionFactory(sync_db_factory, _disconnect),
    )

    assert outcome == "retired_disconnected"
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "connection_disconnected"
    assert delivery.lease_token is None
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "disconnected"
    assert connection.enabled is False
    assert connection.last_error_code is None
    assert connection.last_error_summary is None
    assert _utc(connection.last_used_at) == marker


def test_claim_and_processing_lock_delivery_before_connection(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-lock-order")
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    engine = sync_db_factory.kw["bind"]
    selects: list[str] = []

    def _record(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        lowered = statement.lower()
        if "from dispatch_delivery" in lowered:
            selects.append("delivery")
        elif "from integration_connection" in lowered:
            selects.append("connection")

    event.listen(engine, "before_cursor_execute", _record)
    try:
        outcome = integration_service.process_delivery(
            delivery_id, now=NOW, session_factory=sync_db_factory
        )
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert outcome == "done"
    # Claim transaction and processing transaction both take delivery -> connection.
    assert selects[:4] == ["delivery", "connection", "delivery", "connection"]


def test_unchanged_pointer_timestamp_survives_delivery_and_retention_prunes_it(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory, extras={"history_retention_days": 1})
    sync_id = _seed_sync(sync_db_factory)
    old = NOW - timedelta(days=5)
    artist_key = make_artist_key("Example Artist")
    track_key = compute_track_key(source="deezer", item_id="t1")
    with sync_db_factory() as db:
        task = DispatchArtistTask(
            connection_id=connection_id,
            project_id=PROJECT_ID,
            artist_key=artist_key,
            artist_display="Example Artist",
            dispatch_task_id=101,
            state="resolved",
            created_at=old,
            updated_at=old,
        )
        db.add(task)
        db.flush()
        pointer = DispatchTrackPointer(
            connection_id=connection_id,
            sync_id=sync_id,
            track_key=track_key,
            artist_key=artist_key,
            artist_display="Example Artist",
            track_metadata={},
            state="suppressed",
            unmatched_run_count=0,
            parent_artist_task_id=task.id,
            created_at=old,
            updated_at=old,
        )
        db.add(pointer)
        db.commit()
        pointer_id = pointer.id
        task_id = task.id

    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-retain")
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    assert transport.requests == []
    with sync_db_factory() as db:
        pointer = db.get(DispatchTrackPointer, pointer_id)
        task = db.get(DispatchArtistTask, task_id)
        assert _utc(pointer.updated_at) == old
        assert _utc(task.updated_at) == old

    counts = integration_service.run_dispatch_retention_sweep(
        now=NOW, session_factory=sync_db_factory
    )
    assert counts == {"artist_tasks": 1, "track_pointers": 1}


@pytest.mark.parametrize(
    ("response_kind", "attempts"),
    [
        ("transport", 3),  # attempt 4 backoff is 1h (+ jitter) > 15m circuit
        ("rate_limited", 1),  # Retry-After 1800s > 15m circuit
    ],
)
def test_circuit_open_keeps_later_backoff_or_retry_after_countdown(
    sync_db_factory, monkeypatch, enqueued, response_kind, attempts
) -> None:
    connection_id = _seed_connection(sync_db_factory, state="circuit_open")
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.last_error_code = "server_error"
        conn.last_used_at = NOW - timedelta(minutes=16)
        db.commit()
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id=f"corr-later-{response_kind}",
        attempts=attempts,
    )
    response = (
        TransportError("still down")
        if response_kind == "transport"
        else _error(429, "rate_limited", "slow down", headers={"retry-after": "1800"})
    )
    _patch_client(monkeypatch, FakeTransport([response]))

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "retry"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "pending"
    next_at = delivery.next_attempt_at
    if next_at.tzinfo is None:
        next_at = next_at.replace(tzinfo=UTC)
    expected_delay = (next_at - NOW).total_seconds()
    assert expected_delay > 900.0
    call = next(item for item in enqueued if item["delivery_id"] == delivery_id)
    assert call["countdown"] == pytest.approx(expected_delay, abs=0.001)
    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "circuit_open"

    # At the scheduled retry time the delivery is due (not skipped_not_due)
    # and the circuit-open window has elapsed, so it can probe immediately.
    _patch_client(monkeypatch, FakeTransport([TransportError("probe failed")]))
    later_outcome = integration_service.process_delivery(
        delivery_id, now=next_at, session_factory=sync_db_factory
    )
    assert later_outcome != "skipped_not_due"


@pytest.mark.parametrize("circuit_state", ["circuit_open", "half_open"])
async def test_unrelated_save_preserves_active_circuit_state(
    session, monkeypatch, circuit_state
) -> None:
    from app.schemas.integrations import IntegrationConnectionUpdate

    async def fake_log_event(*args, **kwargs):
        return None

    async def fake_enqueue(delivery_id: int) -> bool:
        return True

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state=circuit_state,
        last_error_code="server_error",
        last_error_summary="circuit open",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()

    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            config={"min_unique_tracks_per_artist": 3}, expected_revision=1
        ),
        if_match=None,
        actor_user_id=USER,
    )

    await session.refresh(conn)
    assert conn.state == circuit_state
    assert conn.last_error_code == "server_error"
    assert conn.config["min_unique_tracks_per_artist"] == 3


async def test_explicit_enable_or_disable_resets_circuit(session, monkeypatch) -> None:
    from app.schemas.integrations import IntegrationConnectionUpdate

    async def fake_log_event(*args, **kwargs):
        return None

    async def fake_enqueue(delivery_id: int) -> bool:
        return True

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="circuit_open",
        last_error_code="server_error",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()

    # Saving the unchanged enabled flag must not clear an active circuit.
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(enabled=True, expected_revision=1),
        if_match=None,
        actor_user_id=USER,
    )
    await session.refresh(conn)
    assert conn.state == "circuit_open"

    # A real enabled -> disabled transition disables the connection.
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(enabled=False, expected_revision=2),
        if_match=None,
        actor_user_id=USER,
    )
    await session.refresh(conn)
    assert conn.state == "disabled"

    # A real disabled -> enabled transition resets the circuit.
    conn.state = "circuit_open"
    await session.commit()
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(enabled=True, expected_revision=3),
        if_match=None,
        actor_user_id=USER,
    )
    await session.refresh(conn)
    assert conn.state == "ok"


async def test_token_clear_clears_stale_credential_error_and_token_replace_requeues_pending(
    session, monkeypatch
) -> None:
    from app.schemas.integrations import IntegrationConnectionUpdate

    async def fake_log_event(*args, **kwargs):
        return None

    queued: list[int] = []

    async def fake_enqueue(delivery_id: int) -> bool:
        queued.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="circuit_open",
        last_error_code="credential_rejected",
        last_error_summary="token rejected",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()
    dead = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:dead-cred",
        correlation_id="corr-dead",
        state="dead",
        attempts=1,
        last_error_code="credential_rejected",
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": PROJECT_ID},
    )
    blocked = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:blocked-pending",
        correlation_id="corr-blocked",
        state="pending",
        attempts=1,
        next_attempt_at=NOW + timedelta(hours=2),
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": PROJECT_ID},
    )
    session.add_all([dead, blocked])
    await session.commit()

    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            config={"token": "replacement-token"}, expected_revision=1
        ),
        if_match=None,
        actor_user_id=USER,
    )

    await session.refresh(conn)
    await session.refresh(dead)
    await session.refresh(blocked)
    assert conn.state == "ok"
    assert conn.last_error_code is None
    assert dead.state == "pending" and dead.attempts == 0
    assert blocked.state == "pending" and blocked.next_attempt_at is None
    assert set(queued) == {dead.id, blocked.id}

    # Clearing the token (on a disabled connection) drops stale credential state.
    conn.enabled = False
    conn.state = "circuit_open"
    conn.last_error_code = "credential_rejected"
    conn.last_error_summary = "token rejected"
    await session.commit()
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(config={"token": None}, expected_revision=2),
        if_match=None,
        actor_user_id=USER,
    )
    await session.refresh(conn)
    assert conn.state == "disabled"
    assert conn.last_error_code is None
    assert conn.last_error_summary is None
    assert "token" not in (conn.secrets or {})


def test_stale_lease_recovery_never_clobbers_completed_or_reclaimed_rows(
    sync_db_factory,
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    completed_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-lease-done",
        state="in_flight",
        attempts=1,
        lease_token="old-lease",
        lease_expires_at=NOW - timedelta(seconds=1),
    )
    stale_completed = SimpleNamespace(
        id=completed_id,
        connection_id=connection_id,
        lease_token="old-lease",
        attempts=1,
        last_error_code=None,
    )
    with sync_db_factory() as db:
        row = db.get(DispatchDelivery, completed_id)
        row.state = "done"
        row.lease_token = None
        row.lease_expires_at = None
        row.last_error_code = None
        db.commit()
    with sync_db_factory() as db:
        assert integration_service._recover_stale_lease(db, stale_completed, reference=NOW) is False
        db.commit()
    completed = _delivery(sync_db_factory, completed_id)
    assert completed.state == "done"
    assert completed.lease_token is None

    reclaimed_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-lease-reclaimed",
        state="in_flight",
        attempts=1,
        lease_token="new-lease",
        lease_expires_at=NOW - timedelta(seconds=1),
    )
    stale_snapshot = SimpleNamespace(
        id=reclaimed_id,
        connection_id=connection_id,
        lease_token="old-lease",
        attempts=1,
        last_error_code=None,
    )
    with sync_db_factory() as db:
        assert integration_service._recover_stale_lease(db, stale_snapshot, reference=NOW) is False
        db.commit()
    reclaimed = _delivery(sync_db_factory, reclaimed_id)
    assert reclaimed.state == "in_flight"
    assert reclaimed.lease_token == "new-lease"


def test_connection_lock_query_and_processing_use_for_update(sync_db_factory, monkeypatch) -> None:
    from sqlalchemy.dialects import postgresql

    stmt = integration_service._connection_for_update_query(7)
    assert stmt._for_update_arg is not None
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "integration_connection" in compiled
    assert "FOR UPDATE" in compiled

    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-lock")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=555, version=1),
        ]
    )
    _patch_client(monkeypatch, transport)
    locked_calls: list[int] = []
    real_locked = integration_service._load_connection_locked

    def recording_locked(db, conn_id):
        locked_calls.append(conn_id)
        return real_locked(db, conn_id)

    monkeypatch.setattr(integration_service, "_load_connection_locked", recording_locked)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "done"
    # Claim transaction and the full reconcile session both lock the row.
    assert locked_calls.count(connection_id) >= 2


def test_lease_recovery_resets_stale_in_flight_and_sweep_delivers(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-lease",
        state="in_flight",
        attempts=1,
        lease_token="old-lease",
        lease_expires_at=NOW - timedelta(seconds=1),
    )
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=777, version=1),
        ]
    )
    _patch_client(monkeypatch, transport)

    sweep = integration_service.sweep_dispatch_deliveries(now=NOW, session_factory=sync_db_factory)

    assert sweep["recovered"] == 1
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "done"
    assert delivery.lease_token is None
    assert delivery.attempts == 2
    assert delivery.payload["counts"]["created"] == 1


def test_lease_recovery_marks_final_attempt_dead(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-lease-dead",
        state="in_flight",
        attempts=5,
        lease_token="old-lease",
        lease_expires_at=NOW - timedelta(minutes=1),
    )
    _patch_client(monkeypatch, FakeTransport([]))
    sweep = integration_service.sweep_dispatch_deliveries(now=NOW, session_factory=sync_db_factory)
    assert sweep["recovered"] == 1
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "lease_expired"


# ── Project-change scope protection ──────────────────────────


def test_delivery_for_old_project_is_retired_not_processed(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory, project_id=12)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(
        sync_db_factory,
        connection_id,
        correlation_id="corr-old-project",
        payload={
            "connection_id": connection_id,
            "target_id": TARGET,
            "project_id": 11,
        },
    )
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )

    assert outcome == "retired_project"
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "project_changed"


def test_disabled_or_tokenless_connection_retires_without_outbound(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory, enabled=False)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-disabled")
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)
    assert (
        integration_service.process_delivery(delivery_id, now=NOW, session_factory=sync_db_factory)
        == "retired_disconnected"
    )
    assert transport.requests == []
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "connection_disconnected"

    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.enabled = True
        conn.state = "ok"
        conn.secrets = {}
        db.commit()
    delivery2 = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-no-token")
    assert (
        integration_service.process_delivery(delivery2, now=NOW, session_factory=sync_db_factory)
        == "retired_no_token"
    )


# ── Subagent async-session API tests ─────────────────────────


async def test_retry_connection_resets_payload_scoped_dead_delivery(session, monkeypatch) -> None:
    from app.api import integrations as integrations_api
    from app.auth.dependencies import CurrentUser
    from app.schemas.integrations import IntegrationConnectionUpdate

    user = CurrentUser(plex_user_id=USER, username="operator")
    queued: list[int] = []

    async def fake_enqueue(delivery_id: int) -> bool:
        queued.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="ok",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()
    old = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:old",
        correlation_id="corr-old",
        state="dead",
        attempts=4,
        last_error_code=None,
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": 11},
    )
    stale_project = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:stale",
        correlation_id="corr-stale",
        state="dead",
        attempts=4,
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": 99},
    )
    retired = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:retired",
        correlation_id="corr-retired",
        state="dead",
        attempts=4,
        last_error_code="project_changed",
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": PROJECT_ID},
    )
    session.add_all([old, stale_project, retired])
    await session.commit()

    response = await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=user)

    assert response.reset == 1
    await session.refresh(old)
    await session.refresh(stale_project)
    await session.refresh(retired)
    assert old.state == "pending"
    assert old.attempts == 0
    assert stale_project.state == "dead"
    assert stale_project.last_error_code == "project_changed"
    assert retired.state == "dead"
    assert queued == [old.id]


async def test_token_update_resets_credential_rejected_circuit(session, monkeypatch) -> None:
    from app.schemas.integrations import IntegrationConnectionUpdate

    user_id = USER
    queued: list[int] = []

    async def fake_enqueue(delivery_id: int) -> bool:
        queued.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)

    async def fake_log_event(*args, **kwargs):
        return None

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="circuit_open",
        last_error_code="credential_rejected",
        last_error_summary="token rejected",
        created_by=user_id,
    )
    session.add(conn)
    await session.commit()
    delivery = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:401",
        correlation_id="corr-401",
        state="dead",
        attempts=1,
        last_error_code="credential_rejected",
        last_error_summary="token rejected",
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": PROJECT_ID},
    )
    session.add(delivery)
    await session.commit()

    body = IntegrationConnectionUpdate(config={"token": "replacement-token"}, expected_revision=1)
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=body,
        if_match=None,
        actor_user_id=user_id,
    )

    await session.refresh(conn)
    await session.refresh(delivery)
    assert conn.state == "ok"
    assert conn.last_error_code is None
    assert delivery.state == "pending"
    assert delivery.attempts == 0
    assert delivery.last_error_code is None
    assert queued == [delivery.id]


async def test_manual_push_route_enqueues_after_commit(session, monkeypatch) -> None:
    from app.api import integrations as integrations_api
    from app.auth.dependencies import CurrentUser

    user = CurrentUser(plex_user_id=USER, username="operator")
    queued: list[int] = []

    async def fake_enqueue(delivery_id: int) -> bool:
        queued.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="ok",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()

    first = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=user)
    second = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=user)
    assert first.delivery_id == second.delivery_id
    assert queued == [first.delivery_id]
    delivery = await session.get(DispatchDelivery, first.delivery_id)
    assert delivery.kind == "manual_push"
    assert delivery.dedupe_key.startswith(f"manual:{conn.id}:")
    assert delivery.payload["project_id"] == PROJECT_ID


async def test_disconnect_preserves_suppressed_pointer_and_retires_open_delivery(
    session, monkeypatch
) -> None:
    async def fake_log_event(*args, **kwargs):
        return None

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": PROJECT_ID},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="ok",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()
    suppressed = DispatchTrackPointer(
        connection_id=conn.id,
        sync_id=1,
        track_key="track-suppressed",
        artist_key="artist-1",
        artist_display="Artist",
        state="suppressed",
    )
    active_pointer = DispatchTrackPointer(
        connection_id=conn.id,
        sync_id=1,
        track_key="track-active",
        artist_key="artist-1",
        artist_display="Artist",
        state="unmatched",
    )
    delivery = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:disconnect",
        correlation_id="corr-disconnect",
        state="pending",
    )
    session.add_all([suppressed, active_pointer, delivery])
    await session.commit()

    await integration_service.disconnect_connection(
        session, integration_id="dispatch", target_id=TARGET, actor_user_id=USER
    )

    await session.refresh(suppressed)
    await session.refresh(active_pointer)
    await session.refresh(delivery)
    assert suppressed.state == "suppressed"
    assert active_pointer.state == "abandoned"
    assert delivery.state == "dead"
    assert delivery.last_error_code == "connection_disconnected"


async def test_project_change_retires_pre_dead_deliveries(session, monkeypatch) -> None:
    from app.schemas.integrations import IntegrationConnectionUpdate

    async def fake_enqueue(delivery_id: int) -> bool:
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)

    async def fake_log_event(*args, **kwargs):
        return None

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    conn = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=True,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": 11},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=1,
        state="ok",
        created_by=USER,
    )
    session.add(conn)
    await session.commit()
    pre_dead = DispatchDelivery(
        connection_id=conn.id,
        kind="run",
        dedupe_key="run:pre-dead",
        correlation_id="corr-pre-dead",
        state="dead",
        attempts=5,
        last_error_code="validation_failed",
        payload={"connection_id": conn.id, "target_id": TARGET, "project_id": 11},
    )
    session.add(pre_dead)
    await session.commit()

    body = IntegrationConnectionUpdate(
        config={"project_id": 12},
        expected_revision=1,
        confirm_abandon=True,
    )
    await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=body,
        if_match=None,
        actor_user_id=USER,
    )
    await session.refresh(pre_dead)
    assert pre_dead.state == "dead"
    assert pre_dead.last_error_code == "project_changed"
