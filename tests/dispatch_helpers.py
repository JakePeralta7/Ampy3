"""Shared builders/helpers for Dispatch integration tests.

Centralizes the duplicated wire-format builders and DB seed helpers used by
the dispatch test suites. Tests may still define local wrappers when they need
module-specific defaults.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from dispatch_client import DispatchClient, RetryPolicy
from dispatch_client.testing import FakeTransport, make_response
from pydantic import SecretStr

from app.core.integrations.dispatch.audit_plugin import Ampy3CorrelationPlugin
from app.core.integrations.dispatch.grouping import TrackEntry
from app.models import IntegrationConnection, PlaylistTrack, ScheduledPlaylistSync, SyncRun
from app.services import crypto

BASE_URL = "https://93.184.216.34"
APP_URL = "https://ampy3.example"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TS = "2026-12-18T12:00:00Z"
PROJECT_ID = 11
CONNECTION_ID = 5
TARGET = "Plex"
USER = "user-1"
DISPATCH_USER_ID = 7
TOKEN_VALUE = "super-secret-dispatch-token-value"


def user_json(user_id: int = DISPATCH_USER_ID) -> dict[str, Any]:
    return {
        "id": user_id,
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


def status_summary(status_id: int, category: str, name: str) -> dict[str, Any]:
    return {
        "id": status_id,
        "name": name,
        "color": None,
        "position_key": "a",
        "category": category,
        "wip_limit": None,
        "is_default": False,
    }


def status_json(status_id: int, category: str, name: str) -> dict[str, Any]:
    return {
        "id": status_id,
        "project_id": PROJECT_ID,
        "name": name,
        "color": None,
        "position_key": "a",
        "category": category,
        "wip_limit": None,
        "is_default": False,
        "created_at": TS,
        "updated_at": TS,
    }


def statuses_response(*statuses: tuple[int, str, str]) -> Any:
    return make_response(200, {"items": [status_json(*s) for s in statuses]})


def task_json(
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
    created_at: str = TS,
    project_id: int = PROJECT_ID,
) -> dict[str, Any]:
    status_name = {"todo": "Todo", "in_progress": "Doing", "done": "Done"}.get(category, "Todo")
    payload: dict[str, Any] = {
        "id": task_id,
        "key": f"AMP-{task_id}",
        "task_number": task_id,
        "project_id": project_id,
        "workspace_id": 1,
        "board_id": None,
        "parent_task_id": parent_task_id,
        "title": title,
        "description_json": description_json,
        "description_text": "",
        "priority": "none",
        "status": status_summary(status_id, category, status_name),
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
        "created_at": created_at,
        "updated_at": created_at,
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


def items_response(tasks: list[dict[str, Any]]) -> Any:
    return make_response(200, {"items": tasks})


def task_response(**kwargs: Any) -> Any:
    headers = kwargs.pop("headers", None)
    return make_response(200, task_json(**kwargs), headers=headers)


def detail_response(**kwargs: Any) -> Any:
    headers = kwargs.pop("headers", None)
    return make_response(200, task_json(detail=True, **kwargs), headers=headers)


def error_response(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> Any:
    return make_response(status, {"code": code, "message": message}, headers=headers)


def header(request: Any, name: str) -> str | None:
    for key, value in request.headers.items():
        if key.lower() == name.lower():
            return value
    return None


def make_client(
    *responses: Any, token: str | SecretStr = TOKEN_VALUE
) -> tuple[DispatchClient, FakeTransport]:
    transport = FakeTransport(responses)
    client = DispatchClient(
        BASE_URL,
        SecretStr(token) if isinstance(token, str) else token,
        transport=transport,
        retry=RetryPolicy(max_attempts=1),
    )
    return client, transport


def patch_client(
    monkeypatch,
    transport: FakeTransport,
    *,
    token: str = TOKEN_VALUE,
    client_factory_module=None,
    with_audit_plugin: bool = True,
) -> None:
    """Patch dispatch client_factory.build_client to return a fake-backed client."""
    from app.core.integrations.dispatch import client_factory as default_factory

    factory = client_factory_module or default_factory

    def fake_build(connection: IntegrationConnection, *, async_: bool = False) -> DispatchClient:
        assert async_ is False
        plugins = [Ampy3CorrelationPlugin()] if with_audit_plugin else []
        return DispatchClient(
            BASE_URL,
            SecretStr(token),
            transport=transport,
            retry=RetryPolicy(max_attempts=1),
            plugins=plugins,
        )

    monkeypatch.setattr(factory, "build_client", fake_build)


def seed_connection(
    factory,
    *,
    enabled: bool = True,
    auto_push: bool = True,
    project_id: int = PROJECT_ID,
    token: str | None = TOKEN_VALUE,
    extras: dict[str, Any] | None = None,
    created_by: str = USER,
    state: str = "ok",
    target_id: str = TARGET,
    integration_id: str = "dispatch",
) -> int:
    config = {"base_url": BASE_URL, "project_id": project_id, **(extras or {})}
    secrets = {"token": crypto.encrypt_token(token)} if token else {}
    with factory() as db:
        connection = IntegrationConnection(
            integration_id=integration_id,
            target_id=target_id,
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


def seed_sync(
    factory,
    *,
    user_id: str = USER,
    schedule_interval: str = "daily",
    tracks: list[dict[str, Any]] | None = None,
    last_synced_at: datetime | None = NOW,
    source: str = "deezer",
    source_url: str = "https://www.deezer.com/playlist/1",
    target_playlist_name: str = "Mix",
) -> int:
    if tracks is None:
        tracks = [{"item_id": "t1", "title": "Alpha", "artist": "Example Artist", "album": "First"}]
    with factory() as db:
        sync = ScheduledPlaylistSync(
            user_id=user_id,
            source=source,
            source_url=source_url,
            target_playlist_name=target_playlist_name,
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


def seed_run(
    factory,
    sync_id: int,
    *,
    target_id: str = TARGET,
    status: str = "completed",
    created_at: datetime = NOW,
    execution_id: str | None = None,
) -> int:
    with factory() as db:
        run = SyncRun(
            sync_id=sync_id,
            target_id=target_id,
            status=status,
            matched_count=0,
            failed_count=0,
            execution_id=execution_id or f"exec-{status}",
            created_at=created_at,
        )
        db.add(run)
        db.commit()
        return run.id


def entry(
    *,
    sync_id: int = 42,
    track_id: int = 1,
    item_id: str | None = "t1",
    title: str = "Alpha",
    artist: str | None = "Example Artist",
    album: str = "First Record",
    playlist_name: str = "Morning Mix",
    duration_ms: int | None = 180_000,
    matched: bool = False,
) -> TrackEntry:
    return TrackEntry(
        sync_id=sync_id,
        playlist_track_id=track_id,
        source="deezer",
        playlist_name=playlist_name,
        item_id=item_id,
        title=title,
        artist=artist,
        album=album,
        duration_ms=duration_ms,
        matched=matched,
    )
