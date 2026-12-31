"""Worker-startup recovery of runs orphaned by a dead worker."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.worker import recovery


class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows, rows_for_all=None):
        self._rows = rows
        self._rows_for_all = rows_for_all if rows_for_all is not None else rows

    def scalars(self):
        return _FakeScalars(self._rows)

    def all(self):
        return list(self._rows_for_all)


class _FakeSession:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount
        self.committed = False
        self.statements: list = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False

    def execute(self, stmt):
        self.statements.append(stmt)
        # RETURNING gives back the updated sync_ids (one row per recovered run).
        if len(self.statements) == 1:
            return _FakeResult(list(range(1, self.rowcount + 1)))
        # Owner lookup for notification: no owners, so no publish.
        return _FakeResult([], rows_for_all=[])

    def commit(self) -> None:
        self.committed = True


def test_reap_marks_stale_running_runs_failed():
    session = _FakeSession(rowcount=3)

    recovered = recovery.reap_orphaned_runs(session_factory=lambda: session)

    assert recovered == 3
    assert session.committed
    stmt = session.statements[0]
    compiled = stmt.compile()
    assert compiled.params["status"] == "failed"
    # Only runs still marked running are touched.
    sql = str(compiled)
    assert "sync_runs.status" in sql
    assert "completed_at" not in compiled.params


def test_reap_cutoff_exceeds_the_hard_time_limit():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    cutoff = recovery._stale_cutoff(now, grace_seconds=60)

    from app.worker.app import celery_app

    limit = int(celery_app.conf.task_time_limit or 3600)
    assert cutoff == now - timedelta(seconds=limit + 60)


def test_reap_is_a_noop_when_nothing_is_stale():
    session = _FakeSession(rowcount=0)

    assert recovery.reap_orphaned_runs(session_factory=lambda: session) == 0


def test_startup_sweep_never_raises(monkeypatch):
    def _boom(**kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(recovery, "reap_orphaned_runs", _boom)

    # A failed sweep must not prevent the worker from starting.
    recovery.reap_orphaned_runs_safely()


def test_cutoff_filters_on_created_at_and_running_status():
    session = _FakeSession(rowcount=1)

    recovery.reap_orphaned_runs(session_factory=lambda: session)

    stmt = session.statements[0]
    where = str(stmt.whereclause)
    assert "sync_runs.status" in where
    assert "sync_runs.created_at" in where
