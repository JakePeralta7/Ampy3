"""T61a: pipeline unit-of-work-lite (worker/session.py pipeline_uow).

SQLite tests exercise the UoW mechanics against real sessions (outermost
commit/rollback, nested join via savepoint, ctx.session() tripwire).
PostgreSQL-gated tests drive the real SyncPipeline.run_target boundary
with duck-typed phases: uncheckpointed phase writes roll back with the
run, while an explicit checkpoint commit (the MatchPhase batch-promotion
and FinalizePhase auditable-counts idiom) is durable by design.
"""

import os

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from src.app.models import SyncRun, SyncRunTrack
from src.app.worker.context import SyncContext
from src.app.worker.phases import PhaseResult
from src.app.worker.pipeline import SyncPipeline
from src.app.worker.session import (
    PipelineUOWError,
    active_pipeline_session,
    pipeline_uow,
    unit_of_work,
)


def _run_row(execution_id: str) -> SyncRun:
    return SyncRun(
        sync_id=1,
        target_id="Plex",
        status="running",
        matched_count=0,
        failed_count=0,
        execution_id=execution_id,
    )


def _execution_ids(factory) -> list[str]:  # noqa: ANN001
    with factory() as db:
        rows = db.execute(select(SyncRun.execution_id).order_by(SyncRun.id)).scalars().all()
        return list(rows)


def _count(factory, model, execution_id=None) -> int:  # noqa: ANN001, ANN202
    with factory() as db:
        stmt = select(func.count()).select_from(model)
        if execution_id is not None:
            stmt = stmt.where(model.execution_id == execution_id)
        return db.execute(stmt).scalar_one()


class TestPipelineUOWMechanics:
    """Real-session SQLite proof of commit/rollback/join/tripwire."""

    def test_outermost_commits_on_success(self, sync_db_factory):
        with pipeline_uow(sync_db_factory) as db:
            db.add(_run_row("exec-commit"))
            db.flush()
        assert _execution_ids(sync_db_factory) == ["exec-commit"]

    def test_outermost_rolls_back_on_exception(self, sync_db_factory):
        with pytest.raises(RuntimeError, match="boom"), pipeline_uow(sync_db_factory) as db:
            db.add(_run_row("exec-rollback"))
            db.flush()
            raise RuntimeError("boom")
        assert _execution_ids(sync_db_factory) == []

    def test_nested_join_has_no_inner_commit(self, sync_db_factory):
        # Inner block exits cleanly, then the outer fails: if the inner
        # entry had committed, its row would survive the outer rollback.
        with (
            pytest.raises(RuntimeError, match="outer boom"),
            pipeline_uow(sync_db_factory) as outer,
        ):
            outer.add(_run_row("exec-outer"))
            outer.flush()
            with pipeline_uow() as inner:
                assert inner is outer
                inner.add(_run_row("exec-inner"))
                inner.flush()
            raise RuntimeError("outer boom")
        assert _execution_ids(sync_db_factory) == []

    def test_nested_exception_rolls_back_to_savepoint_only(self, sync_db_factory):
        with pipeline_uow(sync_db_factory) as outer:
            outer.add(_run_row("exec-keep-a"))
            outer.flush()
            with pytest.raises(RuntimeError, match="inner boom"), pipeline_uow() as inner:
                inner.add(_run_row("exec-drop-b"))
                inner.flush()
                raise RuntimeError("inner boom")
            # Outer session is usable again after the savepoint rollback.
            outer.add(_run_row("exec-keep-c"))
            outer.flush()
        assert _execution_ids(sync_db_factory) == ["exec-keep-a", "exec-keep-c"]

    def test_ctx_session_joins_without_committing_on_block_exit(self, sync_db_factory):
        ctx = SyncContext(sync_id=1, target_id="Plex", execution_id="exec-ctx")
        with (
            pytest.raises(RuntimeError, match="after block"),
            pipeline_uow(sync_db_factory) as outer,
        ):
            with ctx.session() as db:
                assert db is outer
                db.add(_run_row("exec-ctx"))
                db.flush()
            # Block exit is a join, not a boundary: still uncommitted.
            raise RuntimeError("after block")
        assert _execution_ids(sync_db_factory) == []

    def test_ctx_session_outside_uow_raises_loudly(self):
        ctx = SyncContext(sync_id=1, target_id="Plex")
        with (
            pytest.raises(PipelineUOWError, match="outside an active pipeline unit of work"),
            ctx.session(),
        ):
            pass

    def test_active_pipeline_session_outside_uow_raises_loudly(self):
        with pytest.raises(PipelineUOWError, match="outside an active pipeline unit of work"):
            active_pipeline_session()

    def test_unit_of_work_is_the_same_boundary(self):
        assert unit_of_work is pipeline_uow

    def test_global_expire_on_commit_default_untouched(self):
        # T61a keeps expire_on_commit=True globally (Task 13 audit); the
        # pipeline boundary must not flip the production sync factory.
        from src.app.db import SessionLocal

        assert SessionLocal.kw.get("expire_on_commit") is True


# ─── PostgreSQL-gated SyncPipeline.run_target integration ─────────────────


def _pg_url() -> str:
    return os.environ["AMPY3_TEST_DATABASE_URL"].replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


@pytest.fixture
def pg_uow_factory(monkeypatch):  # noqa: ANN001, ANN202
    if not os.environ.get("AMPY3_TEST_DATABASE_URL"):
        pytest.skip("AMPY3_TEST_DATABASE_URL not set: PG-gated UoW pipeline test")
    from src.app.db import Base

    engine = create_engine(_pg_url())
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        db.execute(
            text(
                "INSERT INTO user_sessions "
                "(id, plex_user_id, username, plex_token, expires_at) "
                "VALUES ('s1', 'user1', 'U', 't', now())"
            )
        )
        db.execute(
            text(
                "INSERT INTO scheduled_playlist_syncs (id, user_id, source, source_url, "
                "target_playlist_name, schedule_interval, is_active, next_sync_at, "
                "matched_count, failed_count) VALUES (1, 'user1', 'deezer', "
                "'https://example.test/p', 'Mix', 'once', TRUE, now(), 0, 0)"
            )
        )
        db.commit()
    # pipeline_uow() with no factory resolves this module global at entry.
    monkeypatch.setattr("src.app.worker.session.SessionLocal", factory)
    yield factory
    engine.dispose()


class _WritePhase:
    """Duck-typed phase writing one SyncRunTrack through ctx.session()."""

    def __init__(self, checkpoint: bool = False) -> None:
        self.checkpoint = checkpoint

    def execute(self, ctx, input_data):  # noqa: ANN001, ANN202
        with ctx.session() as db:
            db.add(
                SyncRunTrack(
                    run_id=ctx.sync_run_id,
                    position=0,
                    source_title="Song",
                    item_id="src-1",
                )
            )
            db.flush()
            if self.checkpoint:
                db.commit()
        return PhaseResult(data={"wrote": True})


class _BoomPhase:
    def execute(self, ctx, input_data):  # noqa: ANN001, ANN202
        raise RuntimeError("phase boom")


def _ctx(execution_id: str) -> SyncContext:
    return SyncContext(sync_id=1, target_id="Plex", execution_id=execution_id)


class TestRunTargetUOWPostgres:
    def test_successful_run_commits_run_and_phase_writes(self, pg_uow_factory):
        SyncPipeline(_ctx("exec-pg-ok"), phases=[_WritePhase()]).run_target(["src-1"])
        assert _count(pg_uow_factory, SyncRun, "exec-pg-ok") == 1
        assert _count(pg_uow_factory, SyncRunTrack) == 1

    def test_mid_pipeline_failure_rolls_back_uncheckpointed_writes(self, pg_uow_factory):
        with pytest.raises(RuntimeError, match="phase boom"):
            SyncPipeline(_ctx("exec-pg-boom"), phases=[_WritePhase(), _BoomPhase()]).run_target(
                ["src-1"]
            )
        # Zero partial run rows: the _ensure_sync_run row and the phase
        # write were uncommitted segment writes and rolled back together.
        assert _count(pg_uow_factory, SyncRun, "exec-pg-boom") == 0
        assert _count(pg_uow_factory, SyncRunTrack) == 0

    def test_intentional_checkpoint_is_durable_despite_later_failure(self, pg_uow_factory):
        # Preserved intentional semantics (MatchPhase batch promotion):
        # an explicit checkpoint commit is a durability boundary, so the
        # run row and checkpointed write survive a later phase failure.
        with pytest.raises(RuntimeError, match="phase boom"):
            SyncPipeline(
                _ctx("exec-pg-ckpt"), phases=[_WritePhase(checkpoint=True), _BoomPhase()]
            ).run_target(["src-1"])
        assert _count(pg_uow_factory, SyncRun, "exec-pg-ckpt") == 1
        assert _count(pg_uow_factory, SyncRunTrack) == 1
