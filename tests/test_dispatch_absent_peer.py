"""Acceptance: absent/revoked Dispatch peer and secret-handling boundaries.

Covers unreachable peer backoff/circuit while Ampy3 syncs stay terminal,
401 rejection + recovery after token update, 403/404 config errors without a
retry loop, disabled connections making zero outbound calls, draft tests
persisting nothing, SSRF/redirect/TLS guardrails and token secrecy.
"""

from __future__ import annotations

import json
import logging
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from dispatch_client import (
    AsyncDispatchClient,
    ConfigurationError,
    DispatchClient,
    RawResponse,
    RetryPolicy,
    TransportError,
)
from dispatch_client.testing import FakeTransport, make_response
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from src import main
from src.app import db as db_module
from src.app.api import integrations as integrations_api
from src.app.auth.dependencies import CurrentUser
from src.app.core.errors import ValidationFailedError
from src.app.core.integrations.dispatch import client_factory
from src.app.core.integrations.dispatch.audit_plugin import Ampy3CorrelationPlugin
from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
from src.app.db import Base
from src.app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    IntegrationConnection,
    PlaylistTrack,
    ScheduledPlaylistSync,
    SyncRun,
)
from src.app.schemas.integrations import (
    IntegrationConnectionTestRequest,
    IntegrationConnectionUpdate,
)
from src.app.services import crypto, get_sync_service, integration_service
from src.app.settings import settings

# Public IP literals keep offline fake-transport tests independent of DNS while
# still satisfying the dispatch-client URL guard.
BASE_URL = "https://93.184.216.34"
DRAFT_URL = "https://93.184.216.35"
PROJECT_ID = 11
TARGET = "Plex"
TOKEN = "super-secret-dispatch-token-value"
NEW_TOKEN = "replacement-dispatch-token-value"
USER = "user-1"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TS = "2026-12-18T12:00:00Z"
DISPATCH_USER_ID = 7
REPO_ROOT = Path(__file__).resolve().parents[1]

USER_PAYLOAD = {
    "created_at": TS,
    "display_name": "Operator",
    "email": None,
    "has_password": False,
    "id": DISPATCH_USER_ID,
    "is_disabled": False,
    "is_instance_admin": True,
    "last_login_at": None,
    "updated_at": TS,
    "username": "operator",
}
PROJECT_PAYLOAD = {
    "created_at": TS,
    "description": None,
    "id": PROJECT_ID,
    "is_archived": False,
    "key_prefix": "AMP",
    "name": "Ampy3",
    "role": "owner",
    "slug": "ampy3",
    "updated_at": TS,
    "workspace_id": 1,
}
STATUS_PAYLOAD = {
    "category": "done",
    "color": None,
    "created_at": TS,
    "id": 5,
    "is_default": True,
    "name": "Done",
    "position_key": "a0",
    "project_id": PROJECT_ID,
    "updated_at": TS,
    "wip_limit": None,
}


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
    return make_response(200, _task_json(**kwargs))


def _error(status: int, code: str, message: str) -> Any:
    return make_response(status, {"code": code, "message": message})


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
    enabled: bool = True,
    auto_push: bool = True,
    project_id: int = PROJECT_ID,
    token: str | None = TOKEN,
    config_extras: dict[str, Any] | None = None,
    state: str = "ok",
) -> int:
    config = {"base_url": BASE_URL, "project_id": project_id, **(config_extras or {})}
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
            created_by=USER,
        )
        db.add(connection)
        db.commit()
        return connection.id


def _seed_sync(
    factory,
    *,
    user_id: str = USER,
    tracks: list[dict[str, Any]] | None = None,
) -> int:
    if tracks is None:
        tracks = [{"item_id": "t1", "title": "Alpha", "artist": "Example Artist", "album": "First"}]
    with factory() as db:
        sync = ScheduledPlaylistSync(
            user_id=user_id,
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


def _seed_run(factory, sync_id: int, *, status: str = "completed") -> int:
    with factory() as db:
        run = SyncRun(
            sync_id=sync_id,
            target_id=TARGET,
            status=status,
            matched_count=0,
            failed_count=0,
            execution_id=f"exec-{status}",
            created_at=NOW,
        )
        db.add(run)
        db.commit()
        return run.id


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


@pytest.fixture
async def file_db(tmp_path):
    """One SQLite file visible to both async (API/service) and sync (worker) sessions."""
    path = tmp_path / "dispatch-acceptance.db"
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


class _FakeDbConnection:
    async def execute(self, _statement):
        return None


class _FakeConnectCM:
    async def __aenter__(self):
        return _FakeDbConnection()

    async def __aexit__(self, *_exc):
        return False


class _FakeDbEngine:
    def connect(self):
        return _FakeConnectCM()


class FakeAsyncTransport:
    def __init__(self, responses: list[RawResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[Any] = []

    async def send(self, request):  # noqa: ANN001, ANN201
        self.requests.append(request)
        return self.responses.pop(0)

    async def aclose(self) -> None:
        return None


def _async_response(payload: dict, status: int = 200) -> RawResponse:
    return RawResponse(
        status_code=status,
        headers={"content-type": "application/json"},
        content=json.dumps(payload).encode(),
        request_id="dispatch-req-1",
    )


# ── Unreachable peer: bounded retries, circuit, readyz unaffected ──


async def test_unreachable_peer_bounds_retries_opens_circuit_and_keeps_sync_terminal(
    sync_db_factory, monkeypatch, enqueued, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    sync_id = _seed_sync(sync_db_factory)
    run_id = _seed_run(sync_db_factory, sync_id)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )

    inserted = integration_service.after_sync_completed(
        sync_id=sync_id, target_id=TARGET, user_id=USER
    )
    assert inserted == 1
    delivery_id = enqueued[0]["delivery_id"]
    assert enqueued[0]["countdown"] is None

    transport = FakeTransport([TransportError("dispatch unreachable")] * 5)
    _patch_client(monkeypatch, transport)
    now = NOW
    outcomes: list[str] = []
    for _ in range(5):
        outcomes.append(
            integration_service.process_delivery(
                delivery_id, now=now, session_factory=sync_db_factory
            )
        )
        delivery = _delivery(sync_db_factory, delivery_id)
        if delivery.next_attempt_at is not None:
            now = _utc(delivery.next_attempt_at)

    assert outcomes == ["retry", "retry", "retry", "retry", "dead"]
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.attempts == 5
    assert delivery.next_attempt_at is None
    assert delivery.last_error_code == "transport_error"
    assert delivery.last_error_summary
    retry_calls = [call for call in enqueued if call["delivery_id"] == delivery_id]
    assert len(retry_calls) == 5  # initial hook enqueue + 4 scheduled retries
    assert all(call["countdown"] is not None for call in retry_calls[1:])
    assert (
        integration_service.process_delivery(
            delivery_id, now=now + timedelta(hours=1), session_factory=sync_db_factory
        )
        == "skipped_dead"
    )

    connection = _connection(sync_db_factory, connection_id)
    assert connection.state == "circuit_open"
    assert connection.last_error_code == "transport_error"
    assert connection.last_error_summary
    assert TOKEN not in (connection.last_error_summary or "")
    assert connection.last_success_at is None

    # The sync run itself stays terminal; Dispatch failure never rewrites it.
    with sync_db_factory() as db:
        run = db.get(SyncRun, run_id)
        assert run is not None and run.status == "completed"
        assert run.error_message is None

    # During the circuit-open window another delivery is skipped with no outbound calls.
    second_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-open")
    before_requests = len(transport.requests)
    outcome = integration_service.process_delivery(
        second_id,
        now=now + timedelta(minutes=5),
        session_factory=sync_db_factory,
    )
    assert outcome == "skipped_circuit_open"
    assert len(transport.requests) == before_requests
    second = _delivery(sync_db_factory, second_id)
    assert second.state == "pending"
    assert _utc(second.next_attempt_at) == _utc(connection.last_used_at or now) + timedelta(
        minutes=15
    )

    # `/readyz` only depends on Ampy3's database, never on Dispatch reachability.
    monkeypatch.setattr(db_module, "async_engine", _FakeDbEngine())
    app_transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=app_transport, base_url="http://testserver") as client:
        ready = await client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}
    dumped = json.dumps(audit_events, default=str)
    assert TOKEN not in dumped
    assert connection.secrets["token"] not in dumped


# ── 401 credential_rejected + recovery after token update ─────────────


async def test_401_credential_rejected_recovers_after_token_update(
    file_db, monkeypatch, enqueued, audit_events, caplog
) -> None:
    async_factory, sync_factory = file_db
    queued_async: list[int] = []

    async def fake_log_event(*args, **kwargs) -> None:
        return None

    async def fake_enqueue(delivery_id: int) -> bool:
        queued_async.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)

    async with async_factory() as session:
        connection = IntegrationConnection(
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
        session.add(connection)
        await session.commit()
        connection_id = connection.id

    _seed_sync(sync_factory)
    delivery_id = _seed_delivery(sync_factory, connection_id, correlation_id="corr-401")
    transport = FakeTransport([_error(401, "authentication_failed", f"invalid token {TOKEN}")])
    _patch_client(monkeypatch, transport, token=TOKEN)

    with caplog.at_level(logging.DEBUG):
        outcome = integration_service.process_delivery(
            delivery_id, now=NOW, session_factory=sync_factory
        )

    assert outcome == "dead"
    delivery = _delivery(sync_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.attempts == 1
    assert delivery.last_error_code == "credential_rejected"
    assert "Update or clear the token" in delivery.last_error_summary
    connection_row = _connection(sync_factory, connection_id)
    assert connection_row.state == "circuit_open"
    assert connection_row.last_error_code == "credential_rejected"
    assert TOKEN not in (delivery.last_error_summary or "")
    assert TOKEN not in (connection_row.last_error_summary or "")
    assert TOKEN not in caplog.text
    assert all(
        event["event_type"] != "integration.dispatch.reconcile_completed" for event in audit_events
    )
    assert TOKEN not in json.dumps(audit_events, default=str)

    # While the credential circuit is open, new deliveries make zero outbound calls.
    blocked_id = _seed_delivery(sync_factory, connection_id, correlation_id="corr-401-blocked")
    empty = FakeTransport([])
    _patch_client(monkeypatch, empty, token=TOKEN)
    outcome = integration_service.process_delivery(
        blocked_id, now=NOW + timedelta(hours=2), session_factory=sync_factory
    )
    assert outcome == "skipped_circuit_credential"
    assert empty.requests == []

    # Operator saves a replacement token via the settings service.
    async with async_factory() as session:
        await integration_service.save_connection(
            session,
            integration_id="dispatch",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(config={"token": NEW_TOKEN}, expected_revision=1),
            if_match=None,
            actor_user_id=USER,
        )
        updated = await session.get(IntegrationConnection, connection_id)
        assert updated is not None
        assert updated.state == "ok"
        assert updated.last_error_code is None
        assert crypto.decrypt_token(updated.secrets["token"]) == NEW_TOKEN

    # Both the dead credential row and the blocked pending row are re-armed.
    assert set(queued_async) == {delivery_id, blocked_id}
    reset = _delivery(sync_factory, delivery_id)
    assert reset.state == "pending"
    assert reset.attempts == 0
    assert reset.last_error_code is None

    # The next worker pass succeeds and closes the circuit.
    success_transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=701, version=1),
        ]
    )
    _patch_client(monkeypatch, success_transport, token=NEW_TOKEN)
    outcome = integration_service.process_delivery(
        delivery_id, now=NOW + timedelta(hours=3), session_factory=sync_factory
    )
    assert outcome == "done"
    done = _delivery(sync_factory, delivery_id)
    assert done.state == "done"
    assert done.last_error_code is None
    recovered = _connection(sync_factory, connection_id)
    assert recovered.state == "ok"
    assert recovered.last_error_code is None
    assert recovered.last_success_at is not None
    with sync_factory() as db:
        task = db.execute(select(DispatchArtistTask)).scalar_one()
    assert task.dispatch_task_id == 701


# ── 403 / 404 configuration errors: secret-safe, no retry loop ─────────


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (403, "insufficient_scope"),
        (404, "not_found"),
    ],
)
def test_403_404_are_config_errors_without_retry_loop(
    sync_db_factory, monkeypatch, enqueued, audit_events, status, code
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id=f"corr-{status}")
    transport = FakeTransport([_error(status, code, f"denied for token {TOKEN}")])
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
    assert TOKEN not in json.dumps(delivery.last_error_summary or "")
    connection = _connection(sync_db_factory, connection_id)
    assert connection.last_error_code == "config_error"
    assert TOKEN not in json.dumps(connection.last_error_summary or "")
    assert not enqueued  # no automatic retry was scheduled
    assert (
        integration_service.process_delivery(
            delivery_id, now=NOW + timedelta(hours=1), session_factory=sync_db_factory
        )
        == "skipped_dead"
    )
    assert len(transport.requests) == 1
    assert TOKEN not in json.dumps(audit_events, default=str)
    assert any(
        event["event_type"] == "integration.dispatch.reconcile_failed" for event in audit_events
    )


# ── Disabled integration: zero outbound ────────────────────────────────


def test_disabled_integration_makes_zero_outbound_calls(
    sync_db_factory, monkeypatch, enqueued
) -> None:
    connection_id = _seed_connection(sync_db_factory, enabled=False, state="disabled")
    sync_id = _seed_sync(sync_db_factory)
    _seed_run(sync_db_factory, sync_id)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("disabled connection enqueued")),
    )
    assert (
        integration_service.after_sync_completed(sync_id=sync_id, target_id=TARGET, user_id=USER)
        == 0
    )

    delivery_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-disabled")
    monkeypatch.setattr(
        client_factory,
        "build_client",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("disabled connection built a client")
        ),
    )
    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_db_factory
    )
    assert outcome == "retired_disconnected"
    delivery = _delivery(sync_db_factory, delivery_id)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "connection_disconnected"
    assert _connection(sync_db_factory, connection_id).last_used_at is None


# ── Draft test persists nothing ────────────────────────────────────────


async def test_draft_connection_test_probes_and_persists_nothing(session, monkeypatch) -> None:
    audit: list[dict] = []

    async def fake_log_event(event_type: str, summary: str, **kwargs) -> None:
        audit.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)

    connection = IntegrationConnection(
        integration_id="dispatch",
        target_id=TARGET,
        enabled=False,
        auto_push=True,
        config={"base_url": BASE_URL, "project_id": 3},
        secrets={"token": crypto.encrypt_token(TOKEN)},
        revision=4,
        state="disabled",
        created_by=USER,
    )
    session.add(connection)
    await session.commit()
    original_config = dict(connection.config)
    original_secrets = dict(connection.secrets)

    transport = FakeAsyncTransport(
        [
            _async_response(USER_PAYLOAD),
            _async_response(PROJECT_PAYLOAD),
            _async_response({"items": [STATUS_PAYLOAD]}),
        ]
    )

    def fake_build_draft(config: DispatchConnectionConfig, *, async_: bool) -> AsyncDispatchClient:
        assert async_ is True
        return AsyncDispatchClient(
            base_url=config.base_url, token=config.token, transport=transport
        )

    monkeypatch.setattr(client_factory, "build_draft_client", fake_build_draft)

    response = await integrations_api.test_connection(
        "dispatch",
        TARGET,
        body=IntegrationConnectionTestRequest(
            config={
                "base_url": DRAFT_URL,
                "project_id": PROJECT_ID,
                "resolve_status_id": 5,
                "token": "draft-secret-token",
            }
        ),
        db=session,
        _user=CurrentUser(plex_user_id=USER, username="operator"),
    )

    assert response.ok is True
    assert response.project_id == PROJECT_ID
    assert response.project_name == "Ampy3"
    assert response.resolve_status is not None and response.resolve_status.id == 5
    assert [status.name for status in response.statuses] == ["Done"]
    assert [request.url for request in transport.requests] == [
        f"{DRAFT_URL}/api/v1/auth/me",
        f"{DRAFT_URL}/api/v1/projects/{PROJECT_ID}",
        f"{DRAFT_URL}/api/v1/projects/{PROJECT_ID}/statuses",
    ]
    assert "draft-secret-token" not in response.model_dump_json()
    await session.refresh(connection)
    assert connection.config == original_config
    assert connection.secrets == original_secrets
    assert connection.revision == 4
    assert (await session.execute(select(IntegrationConnection))).scalars().all() == [connection]
    assert [event["event_type"] for event in audit] == ["integration.dispatch.tested"]
    assert "draft-secret-token" not in json.dumps(audit, default=str)


# ── SSRF / redirect / loopback / metadata / TLS guardrails ─────────────


def test_ssrf_loopback_metadata_blocked_unless_configured() -> None:
    blocked = [
        DispatchConnectionConfig(
            base_url="http://localhost:8000", project_id=1, token="tok", allow_insecure_http=True
        ),
        DispatchConnectionConfig(base_url="https://127.0.0.1:8000", project_id=1, token="tok"),
        DispatchConnectionConfig(
            base_url="https://169.254.169.254/latest/meta-data", project_id=1, token="tok"
        ),
        DispatchConnectionConfig(base_url="https://10.0.0.5", project_id=1, token="tok"),
    ]
    for config in blocked:
        with pytest.raises(ConfigurationError):
            client_factory.build_draft_client(config, async_=False)

    # Private network / plain HTTP only open with the explicit opt-ins.
    allowed = DispatchConnectionConfig(
        base_url="http://127.0.0.1:8000",
        project_id=1,
        token="tok",
        allow_insecure_http=True,
        allow_private_network=True,
    )
    client = client_factory.build_draft_client(allowed, async_=False)
    assert client.base_url == "http://127.0.0.1:8000/api/v1"
    client.close()

    # Userinfo cannot smuggle a different host or credentials.
    with pytest.raises(ValidationError, match="userinfo"):
        DispatchConnectionConfig(
            base_url="https://dispatch.example.test@169.254.169.254", project_id=1, token="tok"
        )
    with pytest.raises(ValidationError):
        DispatchConnectionConfig(base_url="http://dispatch.example.test", project_id=1, token="tok")


def test_tls_verification_and_redirect_following_cannot_be_disabled() -> None:
    for key, value in (
        ("verify", False),
        ("verify_tls", False),
        ("tls_verify", False),
        ("ssl_verify", False),
        ("follow_redirects", True),
        ("allow_redirects", True),
    ):
        with pytest.raises(ValidationError):
            DispatchConnectionConfig(base_url=BASE_URL, project_id=1, token="tok", **{key: value})

    draft = DispatchConnectionConfig(base_url=BASE_URL, project_id=1, token="tok")
    sync_client = client_factory.build_draft_client(draft, async_=False)
    try:
        httpx_client = sync_client._transport._client
        assert httpx_client.follow_redirects is False
        ssl_context = httpx_client._transport._pool._ssl_context
        assert ssl_context is not None
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED
    finally:
        sync_client.close()


async def test_async_tls_verification_cannot_be_disabled() -> None:
    draft = DispatchConnectionConfig(base_url=BASE_URL, project_id=1, token="tok")
    async_client = client_factory.build_draft_client(draft, async_=True)
    try:
        httpx_client = async_client._transport._client
        assert httpx_client.follow_redirects is False
        ssl_context = httpx_client._transport._pool._ssl_context
        assert ssl_context is not None
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED
    finally:
        await async_client.aclose()


# ── Sync execution with fake source/target while Dispatch is unreachable ──


def _install_fake_sync_io(monkeypatch):
    import src.app.worker.playlist_sync as playlist_sync_module
    from src.app.core.models import PlaylistMetadata, TrackMetadata
    from src.app.worker import phases as phases_module
    from src.app.worker import tasks as worker_tasks
    from src.app.worker.phases import FinalizePhase

    class FakeSource:
        source_id = "deezer"
        display_name = "Deezer"

        @classmethod
        def supports_url(cls, url):  # noqa: ANN001
            return True

        async def get_playlist(self, url):  # noqa: ANN001
            return PlaylistMetadata(
                source_id="deezer-1",
                source="deezer",
                title="Mix",
                tracks=[
                    TrackMetadata(
                        title="Alpha",
                        artist_name="Example Artist",
                        duration_ms=180_000,
                        source_id="src-1",
                    )
                ],
                external_url=url,
            )

    class FakeTarget:
        async def test_connection(self):
            return None

    class FakePlaylistSync:
        def __init__(self, ctx):  # noqa: ANN001
            self.ctx = ctx

        async def sync(self, sync_id, title, item_ids, source_url):  # noqa: ANN001
            return "pl-fake-1"

        def get_existing_playlist_id(self, sync_id):  # noqa: ANN001
            return "pl-fake-1"

    async def fake_get_sync_target(target_id):  # noqa: ANN001
        return FakeTarget()

    monkeypatch.setattr(phases_module.SourceRegistry, "get", lambda _source_id: FakeSource)
    monkeypatch.setattr(phases_module, "get_active_rules_sync", lambda: [])
    monkeypatch.setattr("src.app.services.get_sync_target", fake_get_sync_target)
    monkeypatch.setattr(playlist_sync_module, "PlaylistSync", FakePlaylistSync)
    monkeypatch.setattr(FinalizePhase, "_update_stats", lambda self, db, ctx: None)
    monkeypatch.setattr(worker_tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(worker_tasks, "log_event_sync", lambda **kwargs: None)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "unregister_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "set_fetch_phase", lambda *a, **k: None)
    return worker_tasks


def _run_fake_sync_pipeline(monkeypatch, sync_factory, *, sync_id: int, user_id: str):
    import src.app.db as app_db_module
    import src.app.worker.session as worker_session

    worker_tasks = _install_fake_sync_io(monkeypatch)
    monkeypatch.setattr(app_db_module, "SessionLocal", sync_factory)
    monkeypatch.setattr(worker_session, "SessionLocal", sync_factory)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_factory
    )

    child_results: list[dict] = []

    def fake_delay(**kwargs):
        result = worker_tasks.sync_target_task.run(**kwargs)
        child_results.append(result)
        return type("AsyncResult", (), {"id": f"child-{len(child_results)}"})()

    original_delay = worker_tasks.sync_target_task.delay
    worker_tasks.sync_target_task.delay = fake_delay
    try:
        parent_result = worker_tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=[TARGET],
            sync_id=sync_id,
            target_playlist_name="Mix",
            execution_id=f"exec-{sync_id}",
            user_id=user_id,
        )
    finally:
        worker_tasks.sync_target_task.delay = original_delay
    return parent_result, child_results


async def test_unreachable_peer_sync_execution_keeps_sync_terminal_and_creates_delivery(
    file_db, monkeypatch, enqueued, audit_events
) -> None:
    async_factory, sync_factory = file_db
    connection_id = _seed_connection(sync_factory)
    sync_id = _seed_sync(sync_factory, tracks=[])

    # During the sync itself no Dispatch client may be constructed.
    def forbid_client(*_args, **_kwargs):
        raise AssertionError("sync path built a Dispatch client")

    monkeypatch.setattr(client_factory, "build_client", forbid_client)
    monkeypatch.setattr(client_factory, "build_draft_client", forbid_client)

    parent_result, child_results = _run_fake_sync_pipeline(
        monkeypatch, sync_factory, sync_id=sync_id, user_id=USER
    )
    assert parent_result == {
        "status": "DISPATCHED",
        "sync_id": sync_id,
        "execution_id": f"exec-{sync_id}",
    }
    assert len(child_results) == 1
    assert child_results[0]["status"] == "SUCCESS"
    assert child_results[0]["stats"]["matched"] == 0
    assert child_results[0]["stats"]["failed"] == 1

    with sync_factory() as db:
        run = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().one()
        assert run.status == "completed"
        assert run.error_message is None
        delivery = (
            db.execute(
                select(DispatchDelivery).where(DispatchDelivery.connection_id == connection_id)
            )
            .scalars()
            .one()
        )
        delivery_id = delivery.id
        assert delivery.kind == "run"
        assert delivery.dedupe_key == f"run:{run.id}"
        assert delivery.state == "pending"
        assert delivery.payload["run_id"] == run.id
    assert [call["delivery_id"] for call in enqueued] == [delivery_id]

    async with async_factory() as session:
        service = get_sync_service()
        history = await service.get_sync_history(sync_id, USER, session=session)
        unmatched = await service.get_unmatched_tracks(USER, session=session)
    assert [(item.sync_id, item.target_id, item.status) for item in history] == [
        (sync_id, TARGET, "completed")
    ]
    assert [track.source_title for track in unmatched] == ["Alpha"]

    # Dispatch is now unreachable: the delivery exhausts retries and opens the
    # circuit, while the completed SyncRun remains terminal and unchanged.
    transport = FakeTransport([TransportError("dispatch unreachable")] * 5)
    _patch_client(monkeypatch, transport)
    now = NOW
    outcomes: list[str] = []
    for _ in range(5):
        outcomes.append(
            integration_service.process_delivery(delivery_id, now=now, session_factory=sync_factory)
        )
        row = _delivery(sync_factory, delivery_id)
        if row.next_attempt_at is not None:
            now = _utc(row.next_attempt_at)
    assert outcomes == ["retry", "retry", "retry", "retry", "dead"]
    assert _delivery(sync_factory, delivery_id).state == "dead"
    connection = _connection(sync_factory, connection_id)
    assert connection.state == "circuit_open"
    assert connection.last_error_code == "transport_error"
    assert TOKEN not in (connection.last_error_summary or "")

    with sync_factory() as db:
        run = db.get(SyncRun, run.id)
        assert run is not None and run.status == "completed"
        assert run.error_message is None
    async with async_factory() as session:
        history = await get_sync_service().get_sync_history(sync_id, USER, session=session)
    assert [item.status for item in history] == ["completed"]

    monkeypatch.setattr(db_module, "async_engine", _FakeDbEngine())
    app_transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=app_transport, base_url="http://testserver") as client:
        ready = await client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}


async def test_manual_push_failed_run_warning_visible_through_get_connections(
    file_db, monkeypatch
) -> None:
    async_factory, sync_factory = file_db
    connection_id = _seed_connection(sync_factory)
    sync_id = _seed_sync(sync_factory, tracks=[])
    _seed_run(sync_factory, sync_id, status="failed")
    delivery_id = _seed_delivery(
        sync_factory,
        connection_id,
        kind="manual_push",
        correlation_id="corr-manual-failed-warning",
    )
    transport = FakeTransport([])
    _patch_client(monkeypatch, transport)

    outcome = integration_service.process_delivery(
        delivery_id, now=NOW, session_factory=sync_factory
    )

    assert outcome == "done"
    assert transport.requests == []
    delivery = _delivery(sync_factory, delivery_id)
    assert delivery.payload["warnings"] == ["latest_run_failed"]
    async with async_factory() as db:
        rows = await integrations_api.list_connections(
            "dispatch",
            db=db,
            _user=CurrentUser(plex_user_id=USER, username="operator"),
        )
    plex = next(row for row in rows if row.target_id == TARGET)
    assert plex.last_reconcile is not None
    assert plex.last_reconcile.warnings == ["latest_run_failed"]
    assert plex.last_reconcile.counts["created"] == 0
    assert plex.last_reconcile.skipped["deferred"] == 0


# ── Token never leaks via GET/OpenAPI/errors/logs/audit/queries ────────


async def test_token_never_in_get_responses_validation_errors_or_openapi(
    session, monkeypatch
) -> None:
    async def fake_log_event(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)

    saved = await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            enabled=True,
            config={"base_url": BASE_URL, "project_id": PROJECT_ID, "token": TOKEN},
        ),
        if_match=None,
        actor_user_id=USER,
    )
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    ciphertext = row.secrets["token"]

    integrations = await integrations_api.list_integrations(
        _user=CurrentUser(plex_user_id=USER, username="operator")
    )
    connections = await integrations_api.list_connections(
        "dispatch", db=session, _user=CurrentUser(plex_user_id=USER, username="operator")
    )
    from src.app.api.presenters.integrations import connection_out

    dumped_get = json.dumps(
        {
            "integrations": [item.model_dump(mode="json") for item in integrations],
            "connections": [item.model_dump(mode="json") for item in connections],
            "saved": connection_out(saved).model_dump(mode="json"),
        }
    )
    assert TOKEN not in dumped_get
    assert ciphertext not in dumped_get
    assert "token" not in connections[0].model_dump(mode="json")

    with pytest.raises(ValidationFailedError) as excinfo:
        await integration_service.save_connection(
            session,
            integration_id="dispatch",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(
                config={"base_url": "not-a-url", "project_id": PROJECT_ID, "token": TOKEN},
                expected_revision=1,
            ),
            if_match=None,
            actor_user_id=USER,
        )
    assert TOKEN not in str(excinfo.value)
    assert TOKEN not in json.dumps(excinfo.value.details, default=str)

    openapi_text = (REPO_ROOT / "web" / "src" / "api" / "openapi.json").read_text(encoding="utf-8")
    openapi = json.loads(openapi_text)
    connection_schema = openapi["components"]["schemas"]["IntegrationConnectionOut"]
    assert "token" not in connection_schema["properties"]
    assert "token_set" in connection_schema["properties"]
    assert (
        "value" not in openapi["components"]["schemas"]["IntegrationConfigFieldOut"]["properties"]
    )
    assert TOKEN not in openapi_text


def test_token_never_in_errors_logs_audit_or_query_strings(
    sync_db_factory, monkeypatch, audit_events, caplog
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    _seed_sync(sync_db_factory)
    success_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-token-ok")
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=801, version=1),
        ]
    )
    _patch_client(monkeypatch, transport)

    with caplog.at_level(logging.DEBUG):
        outcome = integration_service.process_delivery(
            success_id, now=NOW, session_factory=sync_db_factory
        )
    assert outcome == "done"
    for request in transport.requests:
        assert TOKEN not in str(request.url)
        assert TOKEN not in json.dumps(dict(request.headers), default=str).replace(
            f"Bearer {TOKEN}", ""
        )
        assert TOKEN not in (request.content or b"").decode("utf-8", "ignore")
        query = str(request.url).partition("?")[2]
        assert TOKEN not in query
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(audit_events, default=str)
    connection = _connection(sync_db_factory, connection_id)
    assert connection.secrets["token"] not in json.dumps(audit_events, default=str)
    delivery = _delivery(sync_db_factory, success_id)
    assert TOKEN not in json.dumps(delivery.payload, default=str)

    # Peer error message echoing the token is scrubbed from visible errors.
    failing_id = _seed_delivery(sync_db_factory, connection_id, correlation_id="corr-token-401")
    failing_transport = FakeTransport([_error(401, "authentication_failed", f"bad token {TOKEN}")])
    _patch_client(monkeypatch, failing_transport)
    with caplog.at_level(logging.DEBUG):
        outcome = integration_service.process_delivery(
            failing_id, now=NOW + timedelta(minutes=5), session_factory=sync_db_factory
        )
    assert outcome == "dead"
    failed = _delivery(sync_db_factory, failing_id)
    connection = _connection(sync_db_factory, connection_id)
    assert TOKEN not in (failed.last_error_summary or "")
    assert TOKEN not in (connection.last_error_summary or "")
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(audit_events, default=str)
    assert settings.app_url  # app_url is never a token carrier
