"""T68a retention wiring: code defaults, env opt-out, prune semantics, scheduling.

Covers the DP8 flip (prune scheduled ON, 365-day horizon): Settings/code
defaults enabled at 365d for both tables, the explicit
HISTORY_RETENTION_ENABLED=false opt-out (env + task gate + scheduler
dispatch gate), strictly-older-than-cutoff deletion with the
newest-per-target and active-run rails, per-batch commits, FK cascade
of run children, and the daily APScheduler registration that enqueues
prune_history_task from the web process (no Celery beat in compose).
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from src.app.models import (
    AuditLog,
    Base,
    ScheduledPlaylistSync,
    SyncRun,
    SyncRunTrack,
    SyncRunTrackTarget,
    UserSession,
)
from src.app.services import scheduler as scheduler_mod
from src.app.services.retention import prune_audit_log, run_retention_sweep
from src.app.services.scheduler import SchedulerService, _dispatch_prune_history
from src.app.settings import Settings, settings

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
CUTOFF = NOW - timedelta(days=365)


def _sqlite_factory(*tables: str):
    engine = create_engine("sqlite:///:memory:")
    for table in tables:
        Base.metadata.tables[table].create(engine)
    return sessionmaker(bind=engine), engine


# ── Code defaults + env opt-out ──────────────────────────────────────


def test_code_defaults_enabled_with_365_day_horizons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "HISTORY_RETENTION_ENABLED",
        "SYNC_RUN_RETENTION_DAYS",
        "AUDIT_LOG_RETENTION_DAYS",
        "RETENTION_BATCH_SIZE",
    ):
        monkeypatch.delenv(name, raising=False)
    fresh = Settings()
    assert fresh.history_retention_enabled is True
    assert fresh.sync_run_retention_days == 365
    assert fresh.audit_log_retention_days == 365


def test_history_retention_env_is_ignored_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Retention is UI-owned now: legacy env vars are imported once at startup
    # into the config table and never read live by Settings.
    monkeypatch.setenv("HISTORY_RETENTION_ENABLED", "false")
    assert Settings().history_retention_enabled is True
    monkeypatch.setenv("HISTORY_RETENTION_ENABLED", "true")
    assert Settings().history_retention_enabled is True


def test_compose_stops_forwarding_ui_owned_retention_env() -> None:
    compose = (REPO_ROOT / "compose.yaml").read_text()
    # Retention knobs are UI-owned runtime settings persisted in Postgres;
    # compose forwards bootstrap env only, so these legacy variables are
    # never wired into the containers (they are only one-time imported when
    # absent from the config table and ignored afterwards).
    for name in (
        "HISTORY_RETENTION_ENABLED",
        "SYNC_RUN_RETENTION_DAYS",
        "AUDIT_LOG_RETENTION_DAYS",
        "RETENTION_BATCH_SIZE",
        "YTMUSIC_EXPLORE_TIMEOUT_SECONDS",
    ):
        assert f"\n      - {name}=" not in compose
        assert f"{name}:-" not in compose
    # Code defaults remain the flipped values (enabled, 365d).
    fresh = Settings()
    assert fresh.history_retention_enabled is True
    assert fresh.sync_run_retention_days == 365
    assert fresh.audit_log_retention_days == 365
    assert fresh.retention_batch_size == 500


# ── Sweep semantics at the 365d horizon ──────────────────────────────


def test_prune_deletes_strictly_older_than_365d_keeps_boundary_recent_and_rails() -> None:
    factory, engine = _sqlite_factory("sync_runs", "audit_log")
    old = NOW - timedelta(days=400)
    with factory() as session:
        session.add_all(
            [
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="completed",
                    execution_id="exec-old",
                    created_at=old,
                ),
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="completed",
                    execution_id="exec-boundary",
                    created_at=CUTOFF,
                ),
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="completed",
                    execution_id="exec-recent",
                    created_at=NOW - timedelta(days=1),
                ),
                # Newest (only) run for its target: kept regardless of age.
                SyncRun(
                    sync_id=2,
                    target_id="Jellyfin",
                    status="completed",
                    execution_id="exec-dormant-latest",
                    created_at=old,
                ),
                # Active runs are never pruned.
                SyncRun(
                    sync_id=1,
                    target_id="Jellyfin",
                    status="running",
                    execution_id="exec-running",
                    created_at=old,
                ),
                AuditLog(event_type="sync.started", summary="audit-old", created_at=old),
                AuditLog(event_type="sync.completed", summary="audit-boundary", created_at=CUTOFF),
                AuditLog(
                    event_type="sync.completed",
                    summary="audit-recent",
                    created_at=NOW - timedelta(days=1),
                ),
            ]
        )
        session.commit()

    counts = run_retention_sweep(
        session_factory=factory,
        now=NOW,
        sync_run_days=365,
        audit_log_days=365,
        batch_size=500,
    )

    assert counts == {"sync_runs": 1, "audit_log": 1}
    with factory() as session:
        remaining_runs = set(
            session.execute(text("SELECT execution_id FROM sync_runs")).scalars().all()
        )
        assert remaining_runs == {
            "exec-boundary",
            "exec-recent",
            "exec-dormant-latest",
            "exec-running",
        }
        remaining_audit = set(
            session.execute(text("SELECT summary FROM audit_log")).scalars().all()
        )
        assert remaining_audit == {"audit-boundary", "audit-recent"}
    engine.dispose()


def test_prune_audit_batches_commit_per_batch() -> None:
    """Batch bound: one commit (and one bounded DELETE) per batch of rows."""
    factory, engine = _sqlite_factory("audit_log")
    old = NOW - timedelta(days=400)
    with factory() as session:
        session.add_all(
            AuditLog(event_type="sync.started", summary=f"old-{i}", created_at=old)
            for i in range(5)
        )
        session.commit()

    class _CountingSession:
        def __init__(self, real) -> None:  # noqa: ANN001
            self._real = real
            self.commits = 0

        def execute(self, *args, **kwargs):  # noqa: ANN001, ANN202
            return self._real.execute(*args, **kwargs)

        def commit(self) -> None:
            self.commits += 1
            self._real.commit()

    with factory() as real_session:
        counting = _CountingSession(real_session)
        deleted = prune_audit_log(counting, older_than=CUTOFF, batch_size=2)

    assert deleted == 5
    assert counting.commits == 3  # batches of 2 + 2 + 1
    with factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM audit_log")).scalar() == 0
    engine.dispose()


def test_prune_cascades_run_children_with_fk_enforced() -> None:
    """Children of a pruned run go away via ON DELETE CASCADE (FK-safe)."""
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _record) -> None:  # noqa: ANN001, ANN202
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    for table in (
        "user_sessions",
        "scheduled_playlist_syncs",
        "sync_runs",
        "sync_run_tracks",
        "sync_run_track_targets",
        "audit_log",
    ):
        Base.metadata.tables[table].create(engine)
    factory = sessionmaker(bind=engine)
    old = NOW - timedelta(days=400)
    with factory() as session:
        session.add(
            UserSession(
                id="u-t68a",
                plex_user_id="plex-t68a",
                username="u",
                plex_token="tok",
                expires_at=datetime(2099, 1, 1, tzinfo=UTC),
            )
        )
        session.flush()
        session.add(
            ScheduledPlaylistSync(
                # user_id FKs user_sessions.plex_user_id (not its PK).
                user_id="plex-t68a",
                source="youtube_music",
                source_url="https://music.youtube.com/playlist?list=PL1",
                target_playlist_name="Mix",
                schedule_interval="daily",
                next_sync_at=NOW,
            )
        )
        session.flush()
        sync_id = session.execute(text("SELECT id FROM scheduled_playlist_syncs")).scalar()
        pruned_run = SyncRun(
            sync_id=sync_id,
            target_id="Plex",
            status="completed",
            execution_id="exec-old",
            created_at=old,
        )
        kept_run = SyncRun(
            sync_id=sync_id,
            target_id="Plex",
            status="completed",
            execution_id="exec-latest",
            created_at=NOW - timedelta(days=1),
        )
        session.add_all([pruned_run, kept_run])
        session.flush()
        for run, item in ((pruned_run, "m-old"), (kept_run, "m-latest")):
            track = SyncRunTrack(run_id=run.id, position=0, source_title="Song", item_id=item)
            session.add(track)
            session.flush()
            session.add(
                SyncRunTrackTarget(
                    sync_run_track_id=track.id, target_id="Plex", item_id=f"matched-{item}"
                )
            )
        session.commit()

    counts = run_retention_sweep(
        session_factory=factory,
        now=NOW,
        sync_run_days=365,
        audit_log_days=365,
        batch_size=500,
    )

    assert counts["sync_runs"] == 1
    with factory() as session:
        assert session.execute(text("SELECT item_id FROM sync_run_tracks")).scalars().all() == [
            "m-latest"
        ]
        assert session.execute(
            text("SELECT item_id FROM sync_run_track_targets")
        ).scalars().all() == ["matched-m-latest"]
    engine.dispose()


# ── Disabled via env: task and scheduler dispatch both no-op ────────


def test_prune_history_task_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services import retention as retention_mod
    from src.app.worker import tasks as tasks_mod

    calls: list[dict] = []
    monkeypatch.setattr(retention_mod, "run_retention_sweep", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(tasks_mod, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(settings, "history_retention_enabled", False)

    assert tasks_mod.prune_history_task() == {"status": "DISABLED"}
    assert calls == []


def test_prune_history_task_runs_sweep_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services import retention as retention_mod
    from src.app.worker import tasks as tasks_mod

    monkeypatch.setattr(
        retention_mod,
        "run_retention_sweep",
        lambda **kwargs: {"sync_runs": 2, "audit_log": 3},
    )
    monkeypatch.setattr(tasks_mod, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(settings, "history_retention_enabled", True)

    assert tasks_mod.prune_history_task() == {
        "status": "SUCCESS",
        "deleted": {"sync_runs": 2, "audit_log": 3},
    }


def test_dispatch_prune_history_enqueues_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    def _delay(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="tid-1")

    monkeypatch.setattr(
        scheduler_mod, "get_task_dispatcher", lambda: SimpleNamespace(enqueue_prune=_delay)
    )
    monkeypatch.setattr(settings, "history_retention_enabled", True)

    assert _dispatch_prune_history() == "tid-1"
    assert calls == [{}]


def test_dispatch_prune_history_skips_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    def _delay(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="tid-never")

    monkeypatch.setattr(
        scheduler_mod, "get_task_dispatcher", lambda: SimpleNamespace(enqueue_prune=_delay)
    )
    monkeypatch.setattr(settings, "history_retention_enabled", False)

    assert _dispatch_prune_history() is None
    assert calls == []


def test_dispatch_prune_history_swallows_broker_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _delay(**kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr(
        scheduler_mod, "get_task_dispatcher", lambda: SimpleNamespace(enqueue_prune=_delay)
    )
    monkeypatch.setattr(settings, "history_retention_enabled", True)

    assert _dispatch_prune_history() is None


# ── Scheduled entry: static spec + registration ─────────────────────


def test_prune_history_spec_is_daily_and_survives_sync_reload() -> None:
    spec = SchedulerService._prune_history_spec()
    assert spec["id"] == scheduler_mod._PRUNE_HISTORY_SCHEDULE_ID == "prune_history"
    assert spec["kwargs"] == {}
    trigger = spec["trigger"]
    assert trigger.days == 1
    assert trigger._interval == timedelta(days=1)
    assert trigger.start_time == scheduler_mod._PRUNE_HISTORY_START_TIME
    # reload_schedules purges only managed sync_ jobs; the prune job must
    # not carry that prefix or the next reload would remove it.
    assert SchedulerService._is_managed_schedule_id(spec["id"]) is False


class _RecordingScheduler:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def add_schedule(self, func, **kwargs) -> None:  # noqa: ANN001, ANN202
        self.calls.append((func, kwargs))


async def test_register_prune_history_adds_daily_schedule() -> None:
    from apscheduler import ConflictPolicy

    fake = _RecordingScheduler()
    await SchedulerService._register_prune_history(fake)  # type: ignore[arg-type]

    assert len(fake.calls) == 1
    func, kwargs = fake.calls[0]
    assert func is _dispatch_prune_history
    assert kwargs["id"] == "prune_history"
    assert kwargs["conflict_policy"] is ConflictPolicy.replace
    assert kwargs["trigger"].days == 1
    assert kwargs["trigger"]._interval == timedelta(days=1)


async def test_register_prune_history_failure_is_logged_not_raised() -> None:
    class _FailingScheduler:
        async def add_schedule(self, func, **kwargs) -> None:  # noqa: ANN001, ANN202
            raise RuntimeError("datastore down")

    # Logged-and-continued: registration problems must not block syncs.
    await SchedulerService._register_prune_history(_FailingScheduler())  # type: ignore[arg-type]
