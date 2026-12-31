"""Worker-side dashboard lifecycle signals (after durable commit)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import ScheduledPlaylistSync, SyncRun
from app.services import dashboard_realtime
from app.services.scheduler import _create_failed_run_sync
from app.worker import recovery, tasks
from app.worker.context import SyncContext


@pytest.fixture(autouse=True)
def _capture_publish(monkeypatch):
    calls: list[dict] = []

    def _fake_publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        calls.append(
            {
                "user_id": user_id,
                "schedule_ids": list(schedule_ids),
                "deleted_ids": list(deleted_ids),
            }
        )

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _fake_publish)
    return calls


def _seed_schedule(factory, *, user_id="user-1", name="Mix") -> int:
    with factory() as db:
        sync = ScheduledPlaylistSync(
            user_id=user_id,
            source="youtube_music",
            source_url="https://music.youtube.com/playlist?list=PL1",
            target_playlist_name=name,
            schedule_interval="daily",
            is_active=True,
            next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        db.add(sync)
        db.commit()
        return sync.id


def test_record_failed_run_publishes_after_commit(sync_db_factory, monkeypatch):
    monkeypatch.setattr("app.worker.session.SessionLocal", sync_db_factory)
    sync_id = _seed_schedule(sync_db_factory)
    seen: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        # The failed row must already be durable when the signal goes out.
        with sync_db_factory() as db:
            run = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalar_one()
            assert run.status == "failed"
        seen.append(
            {
                "user_id": user_id,
                "schedule_ids": list(schedule_ids),
                "deleted_ids": list(deleted_ids),
            }
        )

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)
    ctx = SyncContext(sync_id=sync_id, target_id="Plex", execution_id="exec-1", user_id="user-1")

    tasks._record_failed_run(ctx, "boom")

    assert seen == [{"user_id": "user-1", "schedule_ids": [sync_id], "deleted_ids": []}]


def test_record_failed_run_does_not_publish_when_commit_fails(sync_db_factory, monkeypatch):
    calls: list[dict] = []

    @contextmanager
    def _boom():
        raise RuntimeError("database down")
        yield  # pragma: no cover

    monkeypatch.setattr(tasks, "session_scope", _boom)
    monkeypatch.setattr(
        dashboard_realtime,
        "publish_dashboard_change_sync",
        lambda **kwargs: calls.append(kwargs),
    )
    ctx = SyncContext(sync_id=99, target_id="Plex", execution_id="exec-1", user_id="user-1")
    tasks._record_failed_run(ctx, "boom")
    assert calls == []


def test_sync_target_success_publishes_schedule_change(sync_db_factory, monkeypatch):
    sync_id = _seed_schedule(sync_db_factory)
    calls: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        calls.append(
            {
                "user_id": user_id,
                "schedule_ids": list(schedule_ids),
                "deleted_ids": list(deleted_ids),
            }
        )

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)
    monkeypatch.setattr(tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(tasks, "register_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "unregister_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "log_event_sync", lambda **k: None)
    monkeypatch.setattr(
        tasks.SyncPipeline, "run_target", lambda self, track_items: {"matched": 1, "failed": 0}
    )
    monkeypatch.setattr(tasks.integration_service, "after_sync_completed", lambda **k: 0)

    result = tasks.sync_target_task.run(
        sync_id=sync_id,
        target_id="Plex",
        track_items=[],
        user_id="user-1",
    )

    assert result["status"] == "SUCCESS"
    assert calls == [{"user_id": "user-1", "schedule_ids": [sync_id], "deleted_ids": []}]


def test_reap_orphaned_runs_publishes_owner_scoped_signal(sync_db_factory, monkeypatch):
    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    with sync_db_factory() as db:
        db.add(
            SyncRun(
                sync_id=sync_id,
                target_id="Plex",
                status="running",
                matched_count=0,
                failed_count=0,
                execution_id="exec-stale",
                created_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
        db.commit()

    calls: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        with sync_db_factory() as db:
            run = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalar_one()
            assert run.status == "failed"
        calls.append({"user_id": user_id, "schedule_ids": list(schedule_ids)})

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)
    recovered = recovery.reap_orphaned_runs(session_factory=sync_db_factory)

    assert recovered == 1
    assert calls == [{"user_id": "owner-1", "schedule_ids": [sync_id]}]


def test_scheduler_failed_dispatch_publishes_after_commit(sync_db_factory, monkeypatch):
    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    calls: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        with sync_db_factory() as db:
            runs = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().all()
            assert runs and all(run.status == "failed" for run in runs)
        calls.append({"user_id": user_id, "schedule_ids": list(schedule_ids)})

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)
    _create_failed_run_sync(
        sync_id,
        ["Plex", "Jellyfin"],
        "exec-fail",
        "dispatch lock unavailable",
        session_factory=sync_db_factory,
    )
    assert calls == [{"user_id": "owner-1", "schedule_ids": [sync_id]}]


def test_scheduler_failed_dispatch_rollback_does_not_publish(sync_db_factory, monkeypatch):
    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    calls: list[dict] = []
    monkeypatch.setattr(
        dashboard_realtime,
        "publish_dashboard_change_sync",
        lambda **kwargs: calls.append(kwargs),
    )
    with pytest.raises(IntegrityError):
        _create_failed_run_sync(
            sync_id,
            ["Plex", None],  # type: ignore[list-item]
            "exec-fail",
            "boom",
            session_factory=sync_db_factory,
        )
    assert calls == []


def test_reap_orphaned_runs_zero_stale_rows_no_publish(sync_db_factory, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        dashboard_realtime,
        "publish_dashboard_change_sync",
        lambda **kwargs: calls.append(kwargs),
    )
    recovered = recovery.reap_orphaned_runs(session_factory=sync_db_factory)
    assert recovered == 0
    assert calls == []


def test_claim_and_dispatch_publish_pending_running_lifecycle(sync_db_factory, monkeypatch):
    from app.worker import pipeline

    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    calls: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        with sync_db_factory() as db:
            rows = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().all()
            calls.append(
                {
                    "user_id": user_id,
                    "schedule_ids": list(schedule_ids),
                    "statuses": sorted(r.status for r in rows),
                }
            )

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)

    run_id, disposition = pipeline.claim_target_run(
        sync_id,
        "Plex",
        "exec-1",
        session_factory=sync_db_factory,
        owner_user_id="owner-1",
    )
    assert disposition == "pending"
    assert run_id is not None
    assert calls[-1]["user_id"] == "owner-1"
    assert calls[-1]["schedule_ids"] == [sync_id]
    assert "pending" in calls[-1]["statuses"]

    dispatched = pipeline.mark_run_dispatched(
        run_id,
        session_factory=sync_db_factory,
        owner_user_id="owner-1",
        sync_id=sync_id,
    )
    assert dispatched is True
    assert calls[-1]["statuses"] == ["running"]
    # no per-track flood: only 2 lifecycle signals (pending + running)
    assert len(calls) == 2


def test_create_failed_run_sync_joined_commit_publishes_after_outer_commit(
    sync_db_factory, monkeypatch
):
    from app.worker.session import unit_of_work

    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    calls: list[dict] = []

    def _publish(*, user_id=None, schedule_ids=(), deleted_ids=()):
        with sync_db_factory() as db:
            runs = db.execute(select(SyncRun).where(SyncRun.sync_id == sync_id)).scalars().all()
            assert len(runs) == 1
            assert runs[0].status == "failed"
        calls.append({"user_id": user_id, "schedule_ids": list(schedule_ids)})

    monkeypatch.setattr(dashboard_realtime, "publish_dashboard_change_sync", _publish)

    with unit_of_work(sync_db_factory):
        _create_failed_run_sync(
            sync_id,
            ["Plex"],
            "exec-joined",
            "dispatch failed",
            session_factory=sync_db_factory,
        )
        # joined: not published before outer commit
        assert calls == []

    assert calls == [{"user_id": "owner-1", "schedule_ids": [sync_id]}]


def test_create_failed_run_sync_joined_rollback_does_not_publish(sync_db_factory, monkeypatch):
    from app.worker.session import unit_of_work

    sync_id = _seed_schedule(sync_db_factory, user_id="owner-1")
    calls: list[dict] = []
    monkeypatch.setattr(
        dashboard_realtime,
        "publish_dashboard_change_sync",
        lambda **kwargs: calls.append(kwargs),
    )

    with pytest.raises(RuntimeError), unit_of_work(sync_db_factory):
        _create_failed_run_sync(
            sync_id,
            ["Plex"],
            "exec-joined",
            "dispatch failed",
            session_factory=sync_db_factory,
        )
        raise RuntimeError("boom")

    assert calls == []
