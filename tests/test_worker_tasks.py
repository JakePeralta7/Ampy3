"""Tests for worker task helpers (pre-flight connection check, failed runs).

The pre-flight check uses a fake target. The failed-run recorder is
scoping-critical — it must never touch another execution's or target's run —
so it runs against a real (SQLite) database via the conftest
``sync_db_factory`` fixture, with the production ``SyncContext`` and
``session_scope`` wired to the test engine.
"""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.app.models import SyncRun
from src.app.worker import tasks
from src.app.worker.context import SyncContext
from src.app.worker.errors import SyncTargetConnectionError


def _run_coro(coro):
    """run_async replacement that actually awaits the coroutine."""
    if asyncio.iscoroutine(coro):
        return asyncio.run(coro)
    raise TypeError(f"expected coroutine, got {type(coro)!r}")


class _FakeTarget:
    def __init__(self, test_connection):
        self.test_connection = test_connection


class TestVerifyTargetConnection:
    def test_passes_when_target_reachable(self, monkeypatch):
        async def ok():
            return None

        ctx = SimpleNamespace(target=_FakeTarget(ok), target_id="Plex")
        monkeypatch.setattr("src.app.worker.session.run_async", _run_coro)

        tasks._verify_target_connection(ctx)  # no exception

    def test_wraps_target_error(self, monkeypatch):
        async def boom():
            raise RuntimeError("connection refused")

        ctx = SimpleNamespace(target=_FakeTarget(boom), target_id="Plex")
        monkeypatch.setattr("src.app.worker.session.run_async", _run_coro)

        with pytest.raises(SyncTargetConnectionError) as excinfo:
            tasks._verify_target_connection(ctx)

        assert "connection refused" in str(excinfo.value)
        assert "Plex" in str(excinfo.value)


@pytest.fixture
def real_ctx(sync_db_factory, monkeypatch):
    """Real SyncContext whose session_scope opens sync_db_factory sessions."""
    monkeypatch.setattr("src.app.worker.session.SessionLocal", sync_db_factory)
    return sync_db_factory


def _seed_run(factory, *, sync_id=42, target_id="Plex", execution_id="exec-1", status="running"):
    with factory() as db:
        run = SyncRun(
            sync_id=sync_id,
            target_id=target_id,
            status=status,
            matched_count=0,
            failed_count=0,
            execution_id=execution_id,
        )
        db.add(run)
        db.commit()
        return run.id


def _all_runs(factory):
    with factory() as db:
        return db.execute(select(SyncRun)).scalars().all()


def _ctx(**kwargs):
    kwargs.setdefault("target_id", "Plex")
    kwargs.setdefault("sync_id", 42)
    kwargs.setdefault("execution_id", "exec-1")
    return SyncContext(**kwargs)


class TestRecordFailedRun:
    """Scoping-critical: failure recording must stay within its execution."""

    def test_creates_run_when_none_exists(self, real_ctx):
        tasks._record_failed_run(_ctx(), "boom")

        runs = _all_runs(real_ctx)
        assert len(runs) == 1
        assert runs[0].status == "failed"
        assert runs[0].error_message == "boom"
        assert runs[0].matched_count == 0
        assert runs[0].execution_id == "exec-1"

    def test_does_not_touch_another_executions_run(self, real_ctx):
        other_id = _seed_run(real_ctx, execution_id="exec-other")

        tasks._record_failed_run(_ctx(), "boom")

        runs = {run.id: run for run in _all_runs(real_ctx)}
        assert runs[other_id].status == "running"
        assert runs[other_id].error_message is None
        created = [run for run in runs.values() if run.id != other_id]
        assert len(created) == 1
        assert created[0].status == "failed"
        assert created[0].execution_id == "exec-1"

    def test_reuses_own_running_run_by_execution(self, real_ctx):
        own_id = _seed_run(real_ctx, execution_id="exec-1")
        _seed_run(real_ctx, execution_id="exec-other")

        tasks._record_failed_run(_ctx(), "target unreachable")

        runs = {run.id: run for run in _all_runs(real_ctx)}
        assert len(runs) == 2
        assert runs[own_id].status == "failed"
        assert runs[own_id].error_message == "target unreachable"

    def test_reuses_run_by_concrete_sync_run_id(self, real_ctx):
        own_id = _seed_run(real_ctx, execution_id="exec-1", status="pending")

        tasks._record_failed_run(_ctx(sync_run_id=own_id), "boom")

        runs = _all_runs(real_ctx)
        assert len(runs) == 1
        assert runs[0].status == "failed"
        assert runs[0].error_message == "boom"

    def test_ignores_sync_run_id_belonging_to_another_target(self, real_ctx):
        other_id = _seed_run(real_ctx, target_id="Jellyfin", execution_id="exec-1")

        tasks._record_failed_run(_ctx(sync_run_id=other_id), "boom")

        runs = {run.id: run for run in _all_runs(real_ctx)}
        assert runs[other_id].status == "running"
        assert runs[other_id].error_message is None
        created = [run for run in runs.values() if run.id != other_id]
        assert len(created) == 1
        assert created[0].target_id == "Plex"
        assert created[0].status == "failed"

    def test_truncates_long_errors(self, real_ctx):
        tasks._record_failed_run(_ctx(), "x" * 5000)

        runs = _all_runs(real_ctx)
        assert runs[0].error_message == "x" * 2000
