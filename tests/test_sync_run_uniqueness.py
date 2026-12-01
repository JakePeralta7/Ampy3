"""Concurrency guarantees around SyncRun creation.

The pipeline used to check-then-insert the active run for an execution, which
races two workers into duplicate runs; ``_ensure_sync_run`` now inserts with
ON CONFLICT DO NOTHING against a partial unique index.
"""

from contextlib import nullcontext
from types import SimpleNamespace

from src.app.models import ScheduledPlaylistSync, SyncRun
from src.app.worker.pipeline import SyncPipeline


class _FakeResult:
    def __init__(self, rows: list, rowcount: int = 0) -> None:
        self._rows = rows
        self.rowcount = rowcount

    def scalars(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(
        self,
        active_runs: list | None = None,
        insert_rowcount: int = 1,
        select_sequence: list[list] | None = None,
    ) -> None:
        self.active_runs = active_runs or []
        self.insert_rowcount = insert_rowcount
        self.select_sequence = select_sequence or []
        self.statements: list = []

    def get(self, model, _id):  # noqa: ANN001
        return SimpleNamespace(id=1) if model is ScheduledPlaylistSync else None

    def execute(self, stmt):
        self.statements.append(stmt)
        if stmt.is_select:
            rows = self.select_sequence.pop(0) if self.select_sequence else self.active_runs
            return _FakeResult(rows)
        return _FakeResult([], rowcount=self.insert_rowcount)


def _ctx(session: _FakeSession, execution_id: str | None = "exec-1"):  # noqa: ANN001
    return SimpleNamespace(
        sync_id=1,
        target_id="Plex",
        execution_id=execution_id,
        session=lambda: nullcontext(session),
    )


def _run(run_id: int = 42) -> SyncRun:
    run = SyncRun(id=run_id, sync_id=1, target_id="Plex", status="running", execution_id="exec-1")
    return run


def test_new_run_is_inserted_with_on_conflict_do_nothing():
    session = _FakeSession(insert_rowcount=1, select_sequence=[[], [_run()]])

    created = SyncPipeline(_ctx(session))._ensure_sync_run()

    assert created is True
    inserts = [s for s in session.statements if not s.is_select]
    assert len(inserts) == 1
    sql = str(inserts[0].compile(compile_kwargs={"literal_binds": True}))
    assert "INSERT INTO sync_runs" in sql
    assert "ON CONFLICT (sync_id, target_id, execution_id)" in sql
    assert "DO NOTHING" in sql
    # The conflict target is the partial index, so a finished run does not
    # block the next attempt.
    assert "status IN ('running', 'pending')" in sql


def test_existing_active_run_is_reused_without_inserting():
    existing = _run(7)
    session = _FakeSession(active_runs=[existing])

    created = SyncPipeline(_ctx(session))._ensure_sync_run()

    assert created is False
    # One SELECT to look for the active run, and no INSERT at all.
    assert all(stmt.is_select for stmt in session.statements)


def test_conflicting_insert_marks_the_run_as_reused():
    # Another worker won the insert race: the SELECT afterwards still resolves
    # the row, and the caller must not duplicate the history batch.
    session = _FakeSession(insert_rowcount=0, select_sequence=[[], [_run(9)]])

    assert SyncPipeline(_ctx(session))._ensure_sync_run() is False
    assert any(not stmt.is_select for stmt in session.statements)


def test_retry_after_terminal_run_creates_a_new_attempt():
    # A failed/completed run is outside the partial index, so the insert is
    # attempted again; the fake returns the new active row only once inserted.
    session = _FakeSession(insert_rowcount=1, select_sequence=[[], [_run(11)]])

    assert SyncPipeline(_ctx(session))._ensure_sync_run() is True
