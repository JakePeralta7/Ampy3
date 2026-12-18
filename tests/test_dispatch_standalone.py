"""Acceptance: Ampy3 works fully standalone with Dispatch absent.

No Dispatch connection exists (and no Dispatch server is reachable); setup,
health/readiness, sync history and unmatched views keep working, while the
integration endpoints report unconfigured/disabled without any outbound call.
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import dispatch_client
import httpx
import pytest
from sqlalchemy import select

from src import main
from src.app import db as db_module
from src.app.api import integrations as integrations_api
from src.app.auth.dependencies import CurrentUser
from src.app.core.errors import ConflictError, NotFoundError, ValidationFailedError
from src.app.models import (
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
from src.app.services import get_sync_service, integration_service
from src.app.settings import settings

TARGET = "Plex"
USER = CurrentUser(plex_user_id="operator-1", username="operator")
BASE = "https://dispatch.example.test"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class _FakeConnection:
    async def execute(self, _statement):
        return None


class _FakeConnectCM:
    async def __aenter__(self):
        return _FakeConnection()

    async def __aexit__(self, *_exc):
        return False


class _FakeEngine:
    def connect(self):
        return _FakeConnectCM()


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


@pytest.fixture(autouse=True)
def _no_dispatch_clients(monkeypatch) -> None:
    """Any attempt to construct a Dispatch client fails the test."""

    def fail(*args, **kwargs):
        raise AssertionError("standalone path attempted to build a Dispatch client")

    monkeypatch.setattr(dispatch_client, "DispatchClient", fail)
    monkeypatch.setattr(dispatch_client, "AsyncDispatchClient", fail)


# ── Setup / health / readiness ─────────────────────────────────


async def test_setup_health_and_readyz_work_without_dispatch(monkeypatch) -> None:
    monkeypatch.setattr(settings, "require_auth", False)
    monkeypatch.setattr(settings, "secret_key", "")
    monkeypatch.setattr(db_module, "async_engine", _FakeEngine())
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        with _app_configured(False):
            health = await client.get("/health")
            setup_probe = await client.get("/api/v1/settings/setup-status")

        with _app_configured(True):
            ready = await client.get("/readyz")

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert setup_probe.status_code == 200
    assert setup_probe.json() == {"secret_key_set": False}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}


# ── Sync history and unmatched views ───────────────────────────


async def test_sync_history_and_unmatched_views_work_without_dispatch(session) -> None:
    sync = ScheduledPlaylistSync(
        user_id="operator-1",
        source="deezer",
        source_url="https://www.deezer.com/playlist/1",
        target_playlist_name="Morning Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=NOW + timedelta(days=1),
        last_synced_at=NOW,
    )
    session.add(sync)
    await session.flush()
    session.add(
        PlaylistTrack(
            sync_id=sync.id,
            position=1,
            source_title="Alpha",
            source_artist="Example Artist",
            source_album="First",
            source_duration_ms=180_000,
            item_id="t1",
        )
    )
    session.add(
        SyncRun(
            sync_id=sync.id,
            target_id=TARGET,
            status="completed",
            matched_count=0,
            failed_count=0,
            execution_id="exec-1",
            created_at=NOW,
        )
    )
    await session.commit()

    service = get_sync_service()
    history = await service.get_sync_history(sync.id, "operator-1", session=session)
    unmatched = await service.get_unmatched_tracks("operator-1", session=session)

    assert [(run.sync_id, run.target_id, run.status) for run in history] == [
        (sync.id, TARGET, "completed")
    ]
    assert [track.source_title for track in unmatched] == ["Alpha"]
    # No Dispatch state was created by reading sync/unmatched views.
    assert (await session.execute(select(IntegrationConnection))).scalars().all() == []
    assert (await session.execute(select(DispatchDelivery))).scalars().all() == []


# ── Integration endpoints are unconfigured/disabled, no outbound ──


async def test_integration_endpoints_report_unconfigured_without_outbound(
    session, monkeypatch
) -> None:
    audit: list[dict] = []

    async def fake_log_event(event_type: str, summary: str, **kwargs) -> None:
        audit.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery_async",
        AsyncMock(side_effect=AssertionError("unconfigured push enqueued a delivery")),
    )

    integrations = await integrations_api.list_integrations(_user=USER)
    connections = await integrations_api.list_connections("dispatch", db=session, _user=USER)

    assert [item.id for item in integrations] == ["dispatch"]
    assert {row.target_id for row in connections} == {"Plex", "Jellyfin"}
    assert all(row.configured is False for row in connections)
    assert all(row.enabled is False for row in connections)
    assert all(row.state == "unconfigured" for row in connections)
    assert all(row.token_set is False for row in connections)
    assert (await session.execute(select(IntegrationConnection))).scalar_one_or_none() is None

    # With no saved connection: push/retry/tasks are 404, not an outbound call.
    for call in (
        lambda: integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER),
        lambda: integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER),
        lambda: integrations_api.list_managed_tasks(
            "dispatch", TARGET, db=session, _user=USER, state=None
        ),
    ):
        with pytest.raises(NotFoundError):
            await call()

    with pytest.raises(ValidationFailedError, match="base URL"):
        await integrations_api.test_connection(
            "dispatch",
            TARGET,
            body=IntegrationConnectionTestRequest(
                config={"base_url": "not-a-url", "project_id": 1, "token": "draft-token"}
            ),
            db=session,
            _user=USER,
        )

    with pytest.raises(ValidationFailedError, match="token is required"):
        await integration_service.save_connection(
            session,
            integration_id="dispatch",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(
                enabled=True,
                config={"base_url": BASE, "project_id": 11},
            ),
            if_match=None,
            actor_user_id=USER.plex_user_id,
        )
    assert (await session.execute(select(IntegrationConnection))).scalar_one_or_none() is None

    # A saved-but-disabled connection reports not-configured for push/retry.
    saved = await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            enabled=False,
            config={"base_url": BASE, "project_id": 11, "token": "test-only-token"},
        ),
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )
    assert saved.configured is True
    assert saved.enabled is False
    assert saved.state == "disabled"
    # Standalone responses never expose the token.
    assert "test-only-token" not in saved.model_dump_json()

    for call in (
        lambda: integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER),
        lambda: integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER),
    ):
        with pytest.raises(ConflictError) as excinfo:
            await call()
        assert excinfo.value.details == {"code": "connection_not_configured"}

    # Only the save audit event was recorded; no Dispatch call happened.
    assert [event["event_type"] for event in audit] == ["integration.dispatch.saved"]
    assert "test-only-token" not in str(audit)


def test_post_sync_hook_inserts_nothing_without_a_connection(sync_db_factory, monkeypatch) -> None:
    with sync_db_factory() as db:
        sync = ScheduledPlaylistSync(
            user_id="operator-1",
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Morning Mix",
            schedule_interval="daily",
            is_active=True,
            next_sync_at=NOW + timedelta(days=1),
            last_synced_at=NOW,
        )
        db.add(sync)
        db.flush()
        db.add(
            SyncRun(
                sync_id=sync.id,
                target_id=TARGET,
                status="completed",
                matched_count=0,
                failed_count=0,
                execution_id="exec-1",
                created_at=NOW,
            )
        )
        db.commit()
        sync_id = sync.id

    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("nothing should be enqueued")),
    )

    inserted = integration_service.after_sync_completed(
        sync_id=sync_id, target_id=TARGET, user_id="operator-1"
    )

    assert inserted == 0
    with sync_db_factory() as db:
        assert db.execute(select(DispatchDelivery)).scalars().all() == []
