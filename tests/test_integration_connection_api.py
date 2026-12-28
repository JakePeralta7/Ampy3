"""Integration settings API: persistence, secret semantics, revisioning, stubs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy import select

from app.api import integrations as integrations_api
from app.auth.dependencies import CurrentUser
from app.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from app.core.integrations import (
    BaseIntegration,
    Capability,
    IntegrationRegistry,
    register_integration,
)
from app.core.integrations.dispatch.integration import DispatchIntegration
from app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
)
from app.schemas.integrations import (
    IntegrationConnectionTestRequest,
    IntegrationConnectionUpdate,
)
from app.services import crypto, integration_service

TOKEN = "dispatch-secret-token-value"
NEW_TOKEN = "dispatch-replacement-token"
GENERIC_KEY = "acme-secret-api-key"
GENERIC_NEW_KEY = "acme-replacement-api-key"
BASE = "https://93.184.216.34"
TARGET = "Plex"
USER = CurrentUser(plex_user_id="operator-1", username="operator")


class AcmeConfig(BaseModel):
    """Throwaway generic integration config with a non-token secret key."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    endpoint: str
    region: Literal["eu", "us"] = "eu"
    api_key: SecretStr | None = None
    FIELD_METADATA: ClassVar[dict[str, dict[str, Any]]] = {
        "endpoint": {"label": "Endpoint", "type": "url"},
        "region": {"label": "Region", "type": "select"},
        "api_key": {"label": "API key", "hint": "Write-only."},
    }


@pytest.fixture
def acme_integration():
    """Register a throwaway generic adapter with ``api_key`` as its secret."""

    class AcmeIntegration(BaseIntegration):
        display_name = "Acme"
        config_model = AcmeConfig
        sensitive_keys = frozenset({"api_key"})
        capabilities = frozenset({Capability.TEST_CONNECTION, Capability.MANUAL_PUSH})
        captured: ClassVar[list[AcmeConfig]] = []

        @classmethod
        async def test_connection(cls, draft: AcmeConfig) -> dict[str, Any]:
            cls.captured.append(draft)
            return {"ok": True, "error_code": None, "error_message": None}

    snapshot = dict(IntegrationRegistry.items())
    AcmeIntegration.captured = []
    register_integration("acme")(AcmeIntegration)
    yield AcmeIntegration
    IntegrationRegistry.clear()
    for key, adapter in snapshot.items():
        IntegrationRegistry.register(key, adapter)


@pytest.fixture(autouse=True)
def audit_events(monkeypatch) -> list[dict]:
    events: list[dict] = []

    async def fake_log_event(event_type: str, summary: str, **kwargs) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    return events


@pytest.fixture(autouse=True)
def enqueued_deliveries(monkeypatch) -> list[int]:
    """Keep unit tests off the Celery broker; Task 9 enqueues after commit."""
    calls: list[int] = []

    async def fake_enqueue(delivery_id: int) -> bool:
        calls.append(delivery_id)
        return True

    monkeypatch.setattr(integration_service, "_enqueue_delivery_async", fake_enqueue)
    return calls


async def _save(
    session,
    config=None,
    *,
    enabled: bool = False,
    expected: int | None = None,
    confirm: bool = False,
    if_match: str | None = None,
):
    body = IntegrationConnectionUpdate(
        enabled=enabled,
        expected_revision=expected,
        confirm_abandon=confirm,
        config=({"base_url": BASE, "project_id": 11, "token": TOKEN} if config is None else config),
    )
    return await integration_service.save_connection(
        session,
        integration_id="dispatch",
        target_id=TARGET,
        body=body,
        if_match=if_match,
        actor_user_id=USER.plex_user_id,
    )


async def _row(session) -> IntegrationConnection:
    return (await session.execute(select(IntegrationConnection))).scalar_one()


# ── Metadata ───────────────────────────────────────────────────


async def test_list_integrations_is_metadata_only() -> None:
    items = await integrations_api.list_integrations(_user=USER)

    assert [item.id for item in items] == ["dispatch", "lidarr"]
    dispatch = items[0]
    assert dispatch.display_name == "Dispatch"
    assert dispatch.capabilities == [
        "manual_push",
        "reconcile_after_sync",
        "test_connection",
        "track_tasks",
    ]
    token_field = next(field for field in dispatch.config_fields if field.key == "token")
    assert token_field.secret is True
    assert token_field.type == "password"
    assert all(
        not {"value", "default", "current"} & set(field.model_dump())
        for field in dispatch.config_fields
    )


# ── Save: persistence and secret semantics ─────────────────────


async def test_put_creates_connection_with_encrypted_write_only_token(session, audit_events):
    from app.api.presenters.integrations import connection_out

    out = await _save(session, enabled=True)

    assert out.configured is True
    assert out.enabled is True
    assert out.token_set is True
    assert out.revision == 1
    assert out.project_id == 11
    assert out.created_by == USER.plex_user_id
    assert TOKEN not in connection_out(out).model_dump_json()

    row = await _row(session)
    assert "token" not in row.config
    assert TOKEN not in row.secrets["token"]
    assert crypto.decrypt_token(row.secrets["token"]) == TOKEN
    assert row.created_by == USER.plex_user_id
    assert row.state == "ok"
    assert [event["event_type"] for event in audit_events] == ["integration.dispatch.saved"]
    assert TOKEN not in json.dumps(audit_events, default=str)
    assert row.secrets["token"] not in json.dumps(audit_events, default=str)


async def test_put_secret_keep_replace_and_clear(session):
    await _save(session, enabled=True)
    row = await _row(session)
    first_ciphertext = row.secrets["token"]

    kept = await _save(session, {"min_unique_tracks_per_artist": 3}, expected=1)
    row = await _row(session)
    assert row.secrets["token"] == first_ciphertext
    assert row.config["min_unique_tracks_per_artist"] == 3
    assert kept.token_set is True
    assert kept.revision == 2

    empty = await _save(session, {"token": ""}, expected=2)
    row = await _row(session)
    assert row.secrets["token"] == first_ciphertext
    assert empty.token_set is True

    replaced = await _save(session, {"token": NEW_TOKEN}, expected=3)
    row = await _row(session)
    assert row.secrets["token"] != first_ciphertext
    assert crypto.decrypt_token(row.secrets["token"]) == NEW_TOKEN
    assert replaced.token_set is True

    cleared = await _save(session, {"token": None}, enabled=False, expected=4)
    row = await _row(session)
    assert row.secrets == {}
    assert cleared.token_set is False


async def test_put_rejects_clearing_token_while_enabled(session):
    await _save(session, enabled=True)

    with pytest.raises(ValidationFailedError, match="token is required"):
        await _save(session, {"token": None}, enabled=True, expected=1)


async def test_put_rejects_enabling_without_any_token(session):
    await _save(session, {"base_url": BASE, "project_id": 11}, enabled=False)

    with pytest.raises(ValidationFailedError, match="token is required"):
        await _save(session, {}, enabled=True, expected=1)


async def test_put_rejects_undeclared_secret_key(session):
    with pytest.raises(ValidationFailedError) as excinfo:
        await _save(
            session,
            {"base_url": BASE, "project_id": 11, "password": "not-a-declared-secret"},
        )

    assert "password" in str(excinfo.value)
    assert "not-a-declared-secret" not in str(excinfo.value)


async def test_put_validates_config_all_or_nothing(session):
    with pytest.raises(ValidationFailedError, match="base URL"):
        await _save(session, {"base_url": "not-a-url", "project_id": 11})

    assert (await session.execute(select(IntegrationConnection))).scalar_one_or_none() is None


# ── Revisioning ───────────────────────────────────────────────


async def test_put_rejects_stale_and_missing_revisions(session):
    await _save(session)

    with pytest.raises(ConflictError) as excinfo:
        await _save(session, {"min_unique_tracks_per_artist": 2}, expected=9)
    assert "settings_revision_conflict" in str(excinfo.value)
    assert excinfo.value.details == {
        "code": "settings_revision_conflict",
        "reload": True,
    }

    with pytest.raises(BadRequestError, match="expected_revision is required"):
        await _save(session, {"min_unique_tracks_per_artist": 2})

    row = await _row(session)
    assert row.revision == 1
    assert row.config["min_unique_tracks_per_artist"] == 1


async def test_put_reports_undecryptable_stored_token_unless_replaced(session):
    await _save(session)
    row = await _row(session)
    row.secrets = {"token": crypto.encrypt_token_with_key("foreign", "z" * 32)}
    await session.commit()

    with pytest.raises(ValidationFailedError, match="cannot be decrypted"):
        await _save(session, {"min_unique_tracks_per_artist": 2}, expected=1)

    out = await _save(session, {"token": NEW_TOKEN}, expected=1)

    assert out.token_set is True
    await session.refresh(row)
    assert crypto.decrypt_token(row.secrets["token"]) == NEW_TOKEN


async def test_put_accepts_if_match_header(session):
    await _save(session)

    out = await _save(session, {"min_unique_tracks_per_artist": 2}, expected=None, if_match='"1"')
    assert out.revision == 2

    with pytest.raises(ConflictError):
        await _save(session, {"min_unique_tracks_per_artist": 3}, if_match="1")

    with pytest.raises(BadRequestError, match="If-Match"):
        await _save(session, {"min_unique_tracks_per_artist": 3}, if_match="not-a-revision")


# ── Project change ───────────────────────────────────────────


async def _seed_managed_rows(session, connection_id: int) -> dict[str, int]:
    task = DispatchArtistTask(
        connection_id=connection_id,
        project_id=11,
        artist_key="ampy3-artist:v1:abc",
        artist_display="Artist",
        dispatch_task_id=100,
        state="active",
    )
    pointer = DispatchTrackPointer(
        connection_id=connection_id,
        sync_id=1,
        track_key="ampy3-track:v1:abc",
        artist_key="ampy3-artist:v1:abc",
        artist_display="Artist",
        state="unmatched",
    )
    delivery = DispatchDelivery(
        connection_id=connection_id,
        kind="run",
        dedupe_key="run:1",
        correlation_id="corr-1",
        state="pending",
    )
    session.add_all([task, pointer, delivery])
    await session.commit()
    return {"task": task.id, "pointer": pointer.id, "delivery": delivery.id}


async def test_project_change_requires_confirmation_and_abandons_old_rows(session):
    await _save(session, enabled=True)
    row = await _row(session)
    ids = await _seed_managed_rows(session, row.id)

    with pytest.raises(ConflictError) as excinfo:
        await _save(session, {"project_id": 12}, expected=1)
    assert "project_change_requires_confirmation" in str(excinfo.value)
    assert excinfo.value.details["code"] == "project_change_requires_confirmation"

    out = await _save(session, {"project_id": 12}, expected=1, confirm=True)

    assert out.project_id == 12
    task = await session.get(DispatchArtistTask, ids["task"])
    pointer = await session.get(DispatchTrackPointer, ids["pointer"])
    delivery = await session.get(DispatchDelivery, ids["delivery"])
    assert task.state == "abandoned"
    assert pointer.state == "abandoned"
    assert delivery.state == "dead"
    assert delivery.last_error_code == "project_changed"


# ── Read projection ──────────────────────────────────────────


async def test_connections_list_one_secret_free_row_per_target(session):
    rows = await integrations_api.list_connections("dispatch", db=session, _user=USER)
    assert {row.target_id for row in rows} == {"Plex", "Jellyfin"}
    assert all(row.configured is False for row in rows)
    assert all(row.token_set is False for row in rows)

    await _save(session, enabled=True)
    rows = await integrations_api.list_connections("dispatch", db=session, _user=USER)
    plex = next(row for row in rows if row.target_id == TARGET)
    assert plex.configured is True
    assert plex.project_id == 11
    assert plex.token_set is True
    assert plex.target_name == "Plex"
    dumped = json.dumps([row.model_dump(mode="json") for row in rows])
    assert TOKEN not in dumped
    row = await _row(session)
    assert row.secrets["token"] not in dumped


async def test_connection_response_roundtrips_generic_config_without_secrets(session):
    await _save(session, enabled=True)
    row = await _row(session)
    row.config = {**row.config, "future_field": "stored-value"}
    await session.commit()

    rows = await integrations_api.list_connections("dispatch", db=session, _user=USER)
    plex = next(row for row in rows if row.target_id == TARGET)

    assert plex.config["base_url"] == BASE
    assert plex.config["project_id"] == 11
    assert plex.config["future_field"] == "stored-value"
    assert "token" not in plex.config
    assert plex.base_url == plex.config["base_url"]
    assert plex.project_id == plex.config["project_id"]
    dumped = json.dumps(plex.model_dump(mode="json"))
    assert TOKEN not in dumped
    assert row.secrets["token"] not in dumped


async def test_validation_failure_details_are_string_keyed_field_map(session):
    with pytest.raises(ValidationFailedError) as excinfo:
        await _save(session, {"base_url": BASE, "project_id": 0, "token": TOKEN})

    assert excinfo.value.status_code == 422
    assert isinstance(excinfo.value.details, dict)
    assert "project_id" in excinfo.value.details
    assert excinfo.value.details["project_id"]
    assert TOKEN not in json.dumps(excinfo.value.details, default=str)

    with pytest.raises(ValidationFailedError) as url_exc:
        await _save(session, {"base_url": "not-a-url", "project_id": 11, "token": TOKEN})
    assert isinstance(url_exc.value.details, dict)
    assert "config" in url_exc.value.details
    assert "base URL" in url_exc.value.details["config"]

    with pytest.raises(ValidationFailedError) as token_exc:
        await _save(session, {"base_url": BASE, "project_id": 11}, enabled=True)
    assert token_exc.value.details == {"token": "Required to enable the connection"}


async def test_connections_list_rejects_unknown_integration(session):
    with pytest.raises(NotFoundError, match="Unknown integration"):
        await integrations_api.list_connections("nope", db=session, _user=USER)


# ── Disconnect ──────────────────────────────────────────────


async def test_delete_soft_disconnects(session, audit_events):
    await _save(session, enabled=True)
    row = await _row(session)
    ids = await _seed_managed_rows(session, row.id)

    response = await integrations_api.disconnect_connection(
        "dispatch", TARGET, db=session, user=USER
    )

    assert response.id == row.id
    await session.refresh(row)
    assert row.enabled is False
    assert row.secrets == {}
    assert row.state == "disconnected"
    assert row.revision == 2
    assert (await session.get(DispatchArtistTask, ids["task"])).state == "abandoned"
    assert (await session.get(DispatchTrackPointer, ids["pointer"])).state == "abandoned"
    assert (await session.get(DispatchDelivery, ids["delivery"])).state == "dead"
    assert "integration.dispatch.token_cleared" in [event["event_type"] for event in audit_events]

    with pytest.raises(NotFoundError):
        await integrations_api.disconnect_connection("dispatch", "Jellyfin", db=session, user=USER)


# ── Draft test ─────────────────────────────────────────────


@pytest.fixture
def captured_drafts(monkeypatch) -> list:
    drafts: list = []

    async def fake_test_connection(cls, draft):  # noqa: ANN001, ANN206
        drafts.append(draft)
        return {
            "ok": True,
            "project_id": draft.project_id,
            "project_name": "Ampy3",
            "resolve_status": None,
            "statuses": [],
            "error_code": None,
            "error_message": None,
        }

    monkeypatch.setattr(DispatchIntegration, "test_connection", classmethod(fake_test_connection))
    return drafts


async def test_test_endpoint_uses_draft_token_then_stored(session, captured_drafts):
    await _save(session, enabled=True)
    row = await _row(session)
    original_secrets = dict(row.secrets)
    original_revision = row.revision

    async def call(config: dict):
        return await integrations_api.test_connection(
            "dispatch",
            TARGET,
            body=IntegrationConnectionTestRequest(config=config),
            db=session,
            _user=USER,
        )

    response = await call({"token": "draft-token"})
    assert response.ok is True
    assert captured_drafts[-1].token.get_secret_value() == "draft-token"

    await call({})
    assert captured_drafts[-1].token.get_secret_value() == TOKEN

    await call({"token": ""})
    assert captured_drafts[-1].token.get_secret_value() == TOKEN

    await session.refresh(row)
    assert row.secrets == original_secrets
    assert row.revision == original_revision


async def test_test_endpoint_works_before_any_saved_connection(session, captured_drafts):
    response = await integrations_api.test_connection(
        "dispatch",
        TARGET,
        body=IntegrationConnectionTestRequest(
            config={"base_url": BASE, "project_id": 5, "token": "draft-token"}
        ),
        db=session,
        _user=USER,
    )

    assert response.ok is True
    assert captured_drafts[-1].project_id == 5
    assert (await session.execute(select(IntegrationConnection))).scalar_one_or_none() is None


async def test_test_endpoint_rejects_malformed_draft(session, captured_drafts):
    with pytest.raises(ValidationFailedError, match="base URL"):
        await integrations_api.test_connection(
            "dispatch",
            TARGET,
            body=IntegrationConnectionTestRequest(
                config={"base_url": "not-a-url", "project_id": 1}
            ),
            db=session,
            _user=USER,
        )


async def test_test_endpoint_reports_peer_failure_without_raising(session, monkeypatch):
    async def failing_test_connection(cls, draft):  # noqa: ANN001, ANN206
        return {
            "ok": False,
            "project_id": None,
            "project_name": None,
            "resolve_status": None,
            "statuses": [],
            "error_code": "authentication_failed",
            "error_message": "invalid token",
        }

    monkeypatch.setattr(
        DispatchIntegration, "test_connection", classmethod(failing_test_connection)
    )
    response = await integrations_api.test_connection(
        "dispatch",
        TARGET,
        body=IntegrationConnectionTestRequest(
            config={"base_url": BASE, "project_id": 1, "token": "bad"}
        ),
        db=session,
        _user=USER,
    )

    assert response.ok is False
    assert response.error_code == "authentication_failed"
    assert "bad" not in response.model_dump_json()


async def test_test_endpoint_reports_undecryptable_stored_token(session):
    await _save(session)
    row = await _row(session)
    row.secrets = {"token": crypto.encrypt_token_with_key("foreign", "z" * 32)}
    await session.commit()

    response = await integrations_api.test_connection(
        "dispatch",
        TARGET,
        body=IntegrationConnectionTestRequest(config={}),
        db=session,
        _user=USER,
    )

    assert response.ok is False
    assert response.error_code == "token_unreadable"
    assert "cannot be decrypted" in response.error_message


# ── Push / retry / tasks stubs ────────────────────────────────


class FrozenDatetime(datetime):
    current = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206
        return cls.current


async def test_push_is_deduped_per_connection_minute(session, monkeypatch):
    monkeypatch.setattr(integration_service, "datetime", FrozenDatetime)
    await _save(session, enabled=True)
    row = await _row(session)

    first = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER)
    second = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER)

    assert first.delivery_id == second.delivery_id
    assert first.correlation_id == second.correlation_id
    delivery = await session.get(DispatchDelivery, first.delivery_id)
    assert delivery.dedupe_key == f"manual:{row.id}:{int(FrozenDatetime.current.timestamp() // 60)}"
    assert delivery.kind == "manual_push"
    assert delivery.payload == {"connection_id": row.id, "target_id": TARGET, "project_id": 11}
    assert TOKEN not in json.dumps(delivery.payload)

    FrozenDatetime.current = FrozenDatetime.current.replace(minute=1)
    third = await integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER)
    assert third.delivery_id != first.delivery_id


async def test_push_requires_enabled_configured_connection(session, monkeypatch):
    monkeypatch.setattr(integration_service, "datetime", FrozenDatetime)
    with pytest.raises(NotFoundError):
        await integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER)

    await _save(session, enabled=False)
    with pytest.raises(ConflictError, match="enabled"):
        await integrations_api.push_connection("dispatch", TARGET, db=session, _user=USER)


async def test_retry_resets_dead_deliveries_only(session):
    await _save(session, enabled=True)
    row = await _row(session)
    dead = [
        DispatchDelivery(
            connection_id=row.id,
            kind="run",
            dedupe_key=f"run:{index}",
            correlation_id=f"corr-{index}",
            state="dead",
            attempts=4,
        )
        for index in (1, 2)
    ]
    untouched = [
        DispatchDelivery(
            connection_id=row.id,
            kind="run",
            dedupe_key=f"run:{state}",
            correlation_id=f"corr-{state}",
            state=state,
        )
        for state in ("done", "pending")
    ]
    session.add_all([*dead, *untouched])
    await session.commit()

    response = await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER)

    assert response.reset == 2
    for delivery in dead:
        await session.refresh(delivery)
        assert delivery.state == "pending"
        assert delivery.attempts == 0
        assert delivery.lease_token is None
    for delivery in untouched:
        await session.refresh(delivery)
        assert delivery.state in ("done", "pending")


async def test_retry_refused_when_connection_disabled_or_token_missing(session):
    await _save(session)  # disabled, token present

    with pytest.raises(ConflictError) as excinfo:
        await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER)
    assert excinfo.value.details == {"code": "connection_not_configured"}

    await _save(session, enabled=True, expected=1)
    row = await _row(session)
    row.secrets = {}
    await session.commit()

    with pytest.raises(ConflictError, match="enabled with a saved token"):
        await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER)


async def test_retry_after_disconnect_does_not_resurrect_delivery(session):
    await _save(session, enabled=True)
    row = await _row(session)
    delivery = DispatchDelivery(
        connection_id=row.id,
        kind="run",
        dedupe_key="run:1",
        correlation_id="corr-1",
        state="pending",
    )
    session.add(delivery)
    await session.commit()

    await integrations_api.disconnect_connection("dispatch", TARGET, db=session, user=USER)
    await session.refresh(delivery)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "connection_disconnected"

    with pytest.raises(ConflictError):
        await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER)

    await session.refresh(delivery)
    assert delivery.state == "dead"


async def test_retry_after_project_change_does_not_resurrect_old_delivery(session):
    await _save(session, enabled=True)
    row = await _row(session)
    delivery = DispatchDelivery(
        connection_id=row.id,
        kind="run",
        dedupe_key="run:1",
        correlation_id="corr-1",
        state="pending",
    )
    session.add(delivery)
    await session.commit()

    await _save(session, {"project_id": 12}, enabled=True, expected=1, confirm=True)
    await session.refresh(delivery)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "project_changed"

    response = await integrations_api.retry_connection("dispatch", TARGET, db=session, _user=USER)

    assert response.reset == 0
    await session.refresh(delivery)
    assert delivery.state == "dead"
    assert delivery.last_error_code == "project_changed"


async def test_tasks_listing_filters_by_state(session):
    await _save(session)
    row = await _row(session)
    session.add_all(
        [
            DispatchArtistTask(
                connection_id=row.id,
                project_id=11,
                artist_key="artist-1",
                artist_display="One",
                dispatch_task_id=1,
                state="active",
            ),
            DispatchArtistTask(
                connection_id=row.id,
                project_id=11,
                artist_key="artist-2",
                artist_display="Two",
                dispatch_task_id=2,
                state="resolved",
            ),
        ]
    )
    await session.commit()

    all_tasks = await integrations_api.list_managed_tasks(
        "dispatch", TARGET, db=session, _user=USER, state=None
    )
    active = await integrations_api.list_managed_tasks(
        "dispatch", TARGET, db=session, _user=USER, state="active"
    )

    assert [task.artist_key for task in all_tasks] == ["artist-2", "artist-1"]
    assert [task.artist_key for task in active] == ["artist-1"]


async def test_mutating_routes_require_csrf(monkeypatch):
    from unittest.mock import AsyncMock

    import httpx

    import app.main as main

    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.put(
            "/api/v1/integrations/dispatch/connections/Plex", json={"config": {}}
        )

    assert response.status_code == 403
    assert "CSRF" in response.json()["detail"]


async def test_generic_secret_metadata_contract_roundtrip_and_operations(
    session, acme_integration, audit_events
):
    """Arbitrary declared sensitive keys project, encrypt, keep/replace/clear."""

    rows = await integrations_api.list_connections("acme", db=session, _user=USER)
    assert all(row.secrets_set == {"api_key": False} for row in rows)
    assert all(row.token_set is False for row in rows)

    saved = await integration_service.save_connection(
        session,
        integration_id="acme",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            enabled=True,
            config={
                "endpoint": "https://acme.example/api",
                "region": "us",
                "api_key": GENERIC_KEY,
            },
        ),
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )
    assert saved.secrets_set == {"api_key": True}
    assert saved.token_set is False
    assert saved.config == {"endpoint": "https://acme.example/api", "region": "us"}
    assert saved.project_id is None
    assert saved.include_ad_hoc is None
    assert saved.min_unique_tracks_per_artist is None
    row = await _row(session)
    assert "api_key" not in row.config
    assert crypto.decrypt_token(row.secrets["api_key"]) == GENERIC_KEY
    from app.api.presenters.integrations import connection_out

    dumped = connection_out(saved).model_dump_json()
    assert GENERIC_KEY not in dumped
    assert row.secrets["api_key"] not in dumped
    assert [event["event_type"] for event in audit_events] == ["integration.acme.saved"]

    first_ciphertext = row.secrets["api_key"]
    kept = await integration_service.save_connection(
        session,
        integration_id="acme",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(config={"api_key": ""}, expected_revision=1),
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )
    assert kept.secrets_set == {"api_key": True}
    await session.refresh(row)
    assert row.secrets["api_key"] == first_ciphertext

    replaced = await integration_service.save_connection(
        session,
        integration_id="acme",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(config={"api_key": GENERIC_NEW_KEY}, expected_revision=2),
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )
    assert replaced.secrets_set == {"api_key": True}
    await session.refresh(row)
    assert row.secrets["api_key"] != first_ciphertext
    assert crypto.decrypt_token(row.secrets["api_key"]) == GENERIC_NEW_KEY

    response = await integrations_api.test_connection(
        "acme",
        TARGET,
        body=IntegrationConnectionTestRequest(config={}),
        db=session,
        _user=USER,
    )
    assert response.ok is True
    assert acme_integration.captured[-1].api_key.get_secret_value() == GENERIC_NEW_KEY
    await integrations_api.test_connection(
        "acme",
        TARGET,
        body=IntegrationConnectionTestRequest(config={"api_key": "draft-key"}),
        db=session,
        _user=USER,
    )
    assert acme_integration.captured[-1].api_key.get_secret_value() == "draft-key"

    accepted = await integrations_api.push_connection("acme", TARGET, db=session, _user=USER)
    assert accepted.delivery_id > 0

    cleared = await integration_service.save_connection(
        session,
        integration_id="acme",
        target_id=TARGET,
        body=IntegrationConnectionUpdate(
            enabled=False, config={"api_key": None}, expected_revision=3
        ),
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )
    assert cleared.secrets_set == {"api_key": False}
    assert cleared.token_set is False
    await session.refresh(row)
    assert row.secrets == {}
    assert "integration.acme.secret_cleared" in [event["event_type"] for event in audit_events]


async def test_token_named_secret_audit_event_is_scoped_to_integration(session, audit_events):
    class OrbitConfig(BaseModel):
        model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

        endpoint: str
        token: SecretStr | None = None

    class OrbitIntegration(BaseIntegration):
        display_name = "Orbit"
        config_model = OrbitConfig
        sensitive_keys = frozenset({"token"})

        @classmethod
        async def test_connection(cls, draft: OrbitConfig) -> dict[str, Any]:
            return {"ok": True, "error_code": None, "error_message": None}

    snapshot = dict(IntegrationRegistry.items())
    register_integration("orbit")(OrbitIntegration)
    try:
        saved = await integration_service.save_connection(
            session,
            integration_id="orbit",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(
                enabled=True,
                config={"endpoint": "https://orbit.example/api", "token": "orbit-secret"},
            ),
            if_match=None,
            actor_user_id=USER.plex_user_id,
        )
        assert saved.secrets_set == {"token": True}
        assert saved.token_set is True

        cleared = await integration_service.save_connection(
            session,
            integration_id="orbit",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(
                enabled=False, config={"token": None}, expected_revision=1
            ),
            if_match=None,
            actor_user_id=USER.plex_user_id,
        )
        assert cleared.secrets_set == {"token": False}
        assert "integration.orbit.token_cleared" in [e["event_type"] for e in audit_events]

        await integration_service.save_connection(
            session,
            integration_id="orbit",
            target_id=TARGET,
            body=IntegrationConnectionUpdate(
                enabled=False, config={"token": "orbit-next"}, expected_revision=2
            ),
            if_match=None,
            actor_user_id=USER.plex_user_id,
        )
        await integrations_api.disconnect_connection("orbit", TARGET, db=session, user=USER)
        event_types = [event["event_type"] for event in audit_events]
        assert event_types.count("integration.orbit.token_cleared") == 2
        assert "integration.dispatch.token_cleared" not in event_types
        dumped_events = json.dumps(audit_events, default=str)
        assert "orbit-next" not in dumped_events
    finally:
        IntegrationRegistry.clear()
        for key, adapter in snapshot.items():
            IntegrationRegistry.register(key, adapter)
