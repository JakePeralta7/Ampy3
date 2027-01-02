"""Task 9: post-sync hook wiring from worker and durable delivery insertion."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import (
    DispatchDelivery,
    IntegrationConnection,
    PlaylistTrack,
    ScheduledPlaylistSync,
    SyncRun,
)
from app.services import crypto, integration_service
from app.worker import tasks as worker_tasks

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TOKEN = "hook-secret-token-value"
USER = "user-1"
TARGET = "Plex"


def _seed_sync_and_run(factory, *, run_status: str = "completed") -> tuple[int, int]:
    with factory() as db:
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
        db.add(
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
        run = SyncRun(
            sync_id=sync.id,
            target_id=TARGET,
            status=run_status,
            matched_count=0,
            failed_count=0,
            execution_id="exec-1",
            created_at=NOW,
        )
        db.add(run)
        db.commit()
        return sync.id, run.id


def _seed_connection(
    factory, *, enabled: bool = True, auto_push: bool = True, token: str | None = TOKEN
) -> int:
    with factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id=TARGET,
            enabled=enabled,
            auto_push=auto_push,
            config={
                "base_url": "https://93.184.216.34",
                "project_id": 11,
            },
            secrets={"token": crypto.encrypt_token(token)} if token else {},
            revision=1,
            state="ok",
            created_by=USER,
        )
        db.add(connection)
        db.commit()
        return connection.id


@pytest.fixture
def audit_events(monkeypatch) -> list[dict]:
    events: list[dict] = []

    def fake_log(event_type: str, summary: str, **kwargs) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event_sync", fake_log)
    return events


def test_sync_target_task_calls_hook_and_keeps_success_result(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_hook(*, sync_id: int, target_id: str, user_id: str | None) -> int:
        calls.append({"sync_id": sync_id, "target_id": target_id, "user_id": user_id})
        return 1

    monkeypatch.setattr(worker_tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "unregister_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "_verify_target_connection", lambda ctx: None)
    monkeypatch.setattr(worker_tasks, "log_event_sync", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_tasks.SyncPipeline,
        "run_target",
        lambda self, track_items: {"matched": 2, "failed": 0},
    )
    monkeypatch.setattr(worker_tasks.integration_service, "after_sync_completed", fake_hook)

    result = worker_tasks.sync_target_task.run(
        sync_id=42,
        target_id=TARGET,
        track_items=["t1"],
        user_id=USER,
    )

    assert result == {"status": "SUCCESS", "stats": {"matched": 2, "failed": 0}}
    assert calls == [{"sync_id": 42, "target_id": TARGET, "user_id": USER}]


def test_sync_target_task_swallows_hook_exception_and_never_changes_result(
    monkeypatch,
) -> None:
    def failing_hook(**_kwargs) -> int:
        raise RuntimeError("adapter exploded " + TOKEN)

    warnings: list[str] = []
    monkeypatch.setattr(worker_tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "unregister_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks, "_verify_target_connection", lambda ctx: None)
    monkeypatch.setattr(worker_tasks, "log_event_sync", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_tasks.SyncPipeline,
        "run_target",
        lambda self, track_items: {"matched": 1, "failed": 0},
    )
    monkeypatch.setattr(worker_tasks.integration_service, "after_sync_completed", failing_hook)
    monkeypatch.setattr(
        worker_tasks.logger,
        "warning",
        lambda msg, *a, **k: warnings.append(str(msg)),
    )

    result = worker_tasks.sync_target_task.run(
        sync_id=42,
        target_id=TARGET,
        track_items=["t1"],
        user_id=USER,
    )

    assert result == {"status": "SUCCESS", "stats": {"matched": 1, "failed": 0}}
    assert any("after-sync hook failed" in message for message in warnings)
    # The token/error text is not echoed into logs by the worker wrapper.
    assert all(TOKEN not in message for message in warnings)


def test_worker_tasks_does_not_import_dispatch_adapter() -> None:
    source = (Path(__file__).resolve().parents[1] / "app" / "worker" / "tasks.py").read_text(
        encoding="utf-8"
    )
    assert "core.integrations.dispatch" not in source
    assert "import dispatch_client" not in source


def test_after_sync_completed_inserts_delivery_and_enqueues_best_effort(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    sync_id, run_id = _seed_sync_and_run(sync_db_factory)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    enqueued: list[int] = []
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda delivery_id, **_k: enqueued.append(delivery_id) or True,
    )

    count = integration_service.after_sync_completed(
        sync_id=sync_id, target_id=TARGET, user_id=USER
    )

    assert count == 1
    with sync_db_factory() as db:
        delivery = db.execute(select(DispatchDelivery)).scalar_one()
    assert delivery.connection_id == connection_id
    assert delivery.kind == "run"
    assert delivery.dedupe_key == f"run:{run_id}"
    assert delivery.state == "pending"
    assert delivery.correlation_id
    assert delivery.payload == {
        "connection_id": connection_id,
        "target_id": TARGET,
        "project_id": 11,
        "run_id": run_id,
        "sync_id": sync_id,
    }
    assert enqueued == [delivery.id]

    # Repeating for the same completed run is deduped.
    assert (
        integration_service.after_sync_completed(sync_id=sync_id, target_id=TARGET, user_id=USER)
        == 0
    )
    assert enqueued == [delivery.id]


def test_after_sync_completed_ignores_failed_run_and_disabled_connections(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    monkeypatch.setattr(integration_service, "_enqueue_delivery", lambda *_a, **_k: True)

    sync_id, _ = _seed_sync_and_run(sync_db_factory, run_status="failed")
    _seed_connection(sync_db_factory)
    assert (
        integration_service.after_sync_completed(sync_id=sync_id, target_id=TARGET, user_id=USER)
        == 0
    )

    # Completed run but disabled/tokenless/auto_push-off connections do nothing.
    with sync_db_factory() as db:
        connection = db.execute(select(IntegrationConnection)).scalar_one()
        connection.enabled = False
        db.commit()
    sync2, _ = _seed_sync_and_run(sync_db_factory, run_status="completed")
    assert (
        integration_service.after_sync_completed(sync_id=sync2, target_id=TARGET, user_id=USER) == 0
    )


def test_after_sync_completed_inserts_delivery_while_circuit_open(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    with sync_db_factory() as db:
        connection = db.get(IntegrationConnection, connection_id)
        connection.state = "circuit_open"
        connection.last_error_code = "server_error"
        connection.last_error_summary = "peer down"
        db.commit()
    sync_id, run_id = _seed_sync_and_run(sync_db_factory)
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    enqueued: list[int] = []
    monkeypatch.setattr(
        integration_service,
        "_enqueue_delivery",
        lambda delivery_id, **_k: enqueued.append(delivery_id) or True,
    )

    count = integration_service.after_sync_completed(
        sync_id=sync_id, target_id=TARGET, user_id=USER
    )

    assert count == 1
    with sync_db_factory() as db:
        delivery = db.execute(select(DispatchDelivery)).scalar_one()
    assert delivery.dedupe_key == f"run:{run_id}"
    assert delivery.payload["run_id"] == run_id
    assert delivery.state == "pending"
    assert enqueued == [delivery.id]


def test_after_sync_completed_handles_missing_sync_without_error(
    sync_db_factory, monkeypatch, audit_events
) -> None:
    monkeypatch.setattr(
        integration_service, "_sync_session_factory", lambda *_a, **_k: sync_db_factory
    )
    assert (
        integration_service.after_sync_completed(sync_id=999, target_id=TARGET, user_id=USER) == 0
    )


@pytest.mark.slow
def test_worker_bootstrap_registers_dispatch_tasks_from_celery_entrypoint() -> None:
    """The production `celery -A app.worker.app` entrypoint must know our tasks."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    env.setdefault("DATABASE_USERNAME", "ampy3-test")
    env.setdefault("DATABASE_PASSWORD", "ampy3-test-password")
    env.setdefault("APP_ENV", "development")
    script = (
        "from app.worker.app import celery_app\n"
        "names = set(celery_app.tasks)\n"
        "assert 'dispatch_reconcile_task' in names, sorted(names)\n"
        "assert 'dispatch_integration_sweep_task' in names, sorted(names)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_dispatch_reconcile_task_calls_service_in_sync_worker(monkeypatch) -> None:
    from app.worker import integration_tasks

    calls: list[int] = []
    monkeypatch.setattr(integration_tasks, "_refresh_integration_config", lambda: None)
    monkeypatch.setattr(
        integration_service,
        "process_delivery",
        lambda delivery_id: calls.append(delivery_id) or "done",
    )
    result = integration_tasks.dispatch_reconcile_task.run(delivery_id=17)
    assert result == {"status": "SUCCESS", "delivery_id": 17, "outcome": "done"}
    assert calls == [17]


def test_dispatch_integration_sweep_task_runs_sweep_and_retention(monkeypatch) -> None:
    from app.worker import integration_tasks

    monkeypatch.setattr(integration_tasks, "_refresh_integration_config", lambda: None)
    monkeypatch.setattr(
        integration_service,
        "sweep_dispatch_deliveries",
        lambda: {"recovered": 1, "due": 0, "outcomes": {}},
    )
    monkeypatch.setattr(
        integration_service,
        "run_dispatch_retention_sweep",
        lambda: {"artist_tasks": 2, "track_pointers": 3},
    )
    from app.services import lidarr_service

    monkeypatch.setattr(
        lidarr_service,
        "sweep_lidarr_add_runs",
        lambda: {"recovered": 0, "due": 0, "outcomes": {}},
    )
    result = integration_tasks.dispatch_integration_sweep_task.run()
    assert result == {
        "status": "SUCCESS",
        "sweep": {"recovered": 1, "due": 0, "outcomes": {}},
        "retention": {"artist_tasks": 2, "track_pointers": 3},
        "lidarr": {"recovered": 0, "due": 0, "outcomes": {}},
    }


async def test_daily_dispatch_sweep_job_is_registered_and_enqueues(monkeypatch) -> None:
    from types import SimpleNamespace

    from apscheduler import ConflictPolicy

    from app.services import schedule_service
    from app.services import scheduler as scheduler_module
    from app.services.scheduler import (
        SchedulerService,
        _dispatch_integration_sweep,
    )
    from app.worker import integration_tasks

    spec = SchedulerService._dispatch_integration_sweep_spec()
    assert spec["id"] == scheduler_module._DISPATCH_INTEGRATION_SWEEP_SCHEDULE_ID
    assert spec["id"] == "dispatch_integration_sweep"
    assert spec["trigger"].days == 1
    assert SchedulerService._is_managed_schedule_id(spec["id"]) is False

    class RecordingScheduler:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        async def add_schedule(self, func, **kwargs) -> None:  # noqa: ANN001, ANN202
            self.calls.append((func, kwargs))

    fake = RecordingScheduler()
    await SchedulerService._register_dispatch_integration_sweep(fake)  # type: ignore[arg-type]
    assert len(fake.calls) == 1
    func, kwargs = fake.calls[0]
    assert func is _dispatch_integration_sweep
    assert kwargs["id"] == "dispatch_integration_sweep"
    assert kwargs["conflict_policy"] is ConflictPolicy.replace

    calls: list[dict] = []

    def fake_delay():
        calls.append({})
        return SimpleNamespace(id="sweep-task-1")

    monkeypatch.setattr(
        integration_tasks,
        "dispatch_integration_sweep_task",
        SimpleNamespace(delay=fake_delay),
    )
    assert schedule_service.enqueue_dispatch_integration_sweep() == "sweep-task-1"
    assert calls == [{}]


def test_enqueue_dispatch_integration_sweep_swallows_broker_failure(monkeypatch) -> None:
    from app.services import schedule_service
    from app.worker import integration_tasks

    def failing_delay():
        raise RuntimeError("broker down")

    monkeypatch.setattr(
        integration_tasks,
        "dispatch_integration_sweep_task",
        SimpleNamespace(delay=failing_delay),
    )
    assert schedule_service.enqueue_dispatch_integration_sweep() is None
