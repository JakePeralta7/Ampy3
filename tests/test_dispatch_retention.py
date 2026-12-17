"""Task 9: Dispatch retention sweep tests (terminal only, active never pruned)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from src.app.models import (
    DispatchArtistTask,
    DispatchTrackPointer,
    IntegrationConnection,
)
from src.app.services import crypto, integration_service

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
OLD = NOW - timedelta(days=400)
RECENT = NOW - timedelta(days=1)


def _seed_connection(factory, *, days: int = 365) -> int:
    with factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id="Plex",
            enabled=True,
            auto_push=True,
            config={
                "base_url": "https://dispatch.example.test",
                "project_id": 11,
                "history_retention_days": days,
            },
            secrets={"token": crypto.encrypt_token("token")},
            revision=1,
            state="ok",
            created_by="user-1",
        )
        db.add(connection)
        db.commit()
        return connection.id


def _task(
    connection_id: int,
    *,
    artist_key: str,
    state: str,
    updated_at: datetime,
    dispatch_task_id: int,
) -> DispatchArtistTask:
    return DispatchArtistTask(
        connection_id=connection_id,
        project_id=11,
        artist_key=artist_key,
        artist_display=artist_key,
        dispatch_task_id=dispatch_task_id,
        state=state,
        created_at=updated_at,
        updated_at=updated_at,
    )


def _pointer(
    connection_id: int,
    *,
    track_key: str,
    state: str,
    updated_at: datetime,
    parent_id: int | None = None,
) -> DispatchTrackPointer:
    return DispatchTrackPointer(
        connection_id=connection_id,
        sync_id=1,
        track_key=track_key,
        artist_key="artist",
        artist_display="Artist",
        track_metadata={},
        state=state,
        parent_artist_task_id=parent_id,
        updated_at=updated_at,
        created_at=updated_at,
    )


def test_retention_prunes_old_terminal_tasks_and_pointers_but_never_active(
    sync_db_factory,
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    with sync_db_factory() as db:
        old_terminal = _task(
            connection_id,
            artist_key="old-terminal",
            state="resolved",
            updated_at=OLD,
            dispatch_task_id=1,
        )
        old_active = _task(
            connection_id,
            artist_key="old-active",
            state="active",
            updated_at=OLD,
            dispatch_task_id=2,
        )
        recent_terminal = _task(
            connection_id,
            artist_key="recent-terminal",
            state="closed_externally",
            updated_at=RECENT,
            dispatch_task_id=3,
        )
        db.add_all([old_terminal, old_active, recent_terminal])
        db.flush()
        db.add_all(
            [
                _pointer(
                    connection_id,
                    track_key="ptr-old-terminated",
                    state="matched",
                    updated_at=OLD,
                    parent_id=old_terminal.id,
                ),
                _pointer(
                    connection_id,
                    track_key="ptr-old-suppressed",
                    state="suppressed",
                    updated_at=OLD,
                    parent_id=None,
                ),
                _pointer(
                    connection_id,
                    track_key="ptr-old-active",
                    state="suppressed",
                    updated_at=OLD,
                    parent_id=old_active.id,
                ),
                _pointer(
                    connection_id,
                    track_key="ptr-old-orphan-current",
                    state="unmatched",
                    updated_at=OLD,
                    parent_id=None,
                ),
                _pointer(
                    connection_id,
                    track_key="ptr-recent-terminated",
                    state="matched",
                    updated_at=RECENT,
                    parent_id=recent_terminal.id,
                ),
            ]
        )
        db.commit()
        old_terminal_id = old_terminal.id
        old_active_id = old_active.id
        recent_terminal_id = recent_terminal.id

    counts = integration_service.run_dispatch_retention_sweep(
        now=NOW, session_factory=sync_db_factory
    )

    assert counts == {"artist_tasks": 1, "track_pointers": 2}
    with sync_db_factory() as db:
        tasks = db.execute(select(DispatchArtistTask)).scalars().all()
        pointers = db.execute(select(DispatchTrackPointer)).scalars().all()
    assert {task.id for task in tasks} == {old_active_id, recent_terminal_id}
    assert old_terminal_id not in {task.id for task in tasks}
    remaining = {pointer.track_key: pointer for pointer in pointers}
    assert set(remaining) == {
        "ptr-old-active",
        "ptr-old-orphan-current",
        "ptr-recent-terminated",
    }
    # Active rows are never pruned.
    assert remaining["ptr-old-active"].state == "suppressed"
    assert remaining["ptr-old-orphan-current"].state == "unmatched"
    assert remaining["ptr-old-active"].parent_artist_task_id == old_active_id


def test_retention_respects_per_connection_history_retention_days(sync_db_factory) -> None:
    connection_id = _seed_connection(sync_db_factory, days=30)
    old_but_within_custom = NOW - timedelta(days=25)
    too_old = NOW - timedelta(days=35)
    with sync_db_factory() as db:
        db.add_all(
            [
                _task(
                    connection_id,
                    artist_key="within-custom",
                    state="resolved",
                    updated_at=old_but_within_custom,
                    dispatch_task_id=1,
                ),
                _task(
                    connection_id,
                    artist_key="past-custom",
                    state="resolved",
                    updated_at=too_old,
                    dispatch_task_id=2,
                ),
            ]
        )
        db.commit()

    counts = integration_service.run_dispatch_retention_sweep(
        now=NOW, session_factory=sync_db_factory
    )

    assert counts == {"artist_tasks": 1, "track_pointers": 0}
    with sync_db_factory() as db:
        artists = [task.artist_key for task in db.execute(select(DispatchArtistTask)).scalars()]
    assert artists == ["within-custom"]


def test_retention_defaults_to_365_days_and_batches(sync_db_factory) -> None:
    connection_id = _seed_connection(sync_db_factory)
    with sync_db_factory() as db:
        for index in range(5):
            db.add(
                _task(
                    connection_id,
                    artist_key=f"old-{index}",
                    state="abandoned",
                    updated_at=NOW - timedelta(days=366),
                    dispatch_task_id=index,
                )
            )
        db.commit()

    counts = integration_service.run_dispatch_retention_sweep(
        now=NOW, session_factory=sync_db_factory, batch_size=2
    )
    assert counts == {"artist_tasks": 5, "track_pointers": 0}
