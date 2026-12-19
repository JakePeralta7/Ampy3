"""Task 7: dispatch idempotency, lock accounting, finalize run-scoping.

Unit/simulated-redelivery tests run anywhere; the constraint-backed tests
(second finalize, execution-scoped failure marking, claim dedupe) run
against real PostgreSQL when ``AMPY3_TEST_DATABASE_URL`` is set (the CI
migration job), following the Task 6 pattern — filter-blind fakes cannot
prove those paths.
"""

import os
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

import src.app.models  # noqa: F401
from src.app.db import Base
from src.app.models import (
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
    SyncRunTrack,
    SyncRunTrackTarget,
    UserSession,
)
from src.app.worker import tasks as worker_tasks

SKIP_REASON = (
    "AMPY3_TEST_DATABASE_URL not set: PostgreSQL constraint tests run in the CI migration job"
)


def _pg_engine():
    raw = os.environ.get("AMPY3_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not raw:
        pytest.skip(SKIP_REASON)
    url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    url = url.replace("postgres://", "postgresql+psycopg://", 1)
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return engine


@contextmanager
def _committing_session(engine):
    session = Session(engine)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _seed_sync(session) -> int:
    session.add(
        UserSession(
            id="sess-1",
            plex_user_id="user-1",
            username="User One",
            plex_token="token",
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
    )
    sync = ScheduledPlaylistSync(
        user_id="user-1",
        source="deezer",
        source_url="https://www.deezer.com/playlist/1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=datetime(2099, 1, 1, tzinfo=UTC),
    )
    session.add(sync)
    session.flush()
    return sync.id


# ─── Spawn claim: no duplicate children after partial failure ─────────────


class _ClaimStore:
    """In-memory claim/mark semantics mirroring pipeline.claim_target_run."""

    def __init__(self):
        self.by_target: dict[str, dict] = {}
        self._next_id = 1

    def claim(self, sync_id, target_id, execution_id, **_kwargs):
        existing = self.by_target.get(target_id)
        if existing is not None:
            status = existing["status"]
            disposition = (
                "pending"
                if status == "pending"
                else "dispatched"
                if status == "running"
                else "terminal"
            )
            return existing["id"], disposition
        run = {"id": self._next_id, "status": "pending"}
        self._next_id += 1
        self.by_target[target_id] = run
        return run["id"], "pending"

    def mark_dispatched(self, run_id):
        for run in self.by_target.values():
            if run["id"] == run_id and run["status"] == "pending":
                run["status"] = "running"
                return True
        return False

    def rollback_dispatched(self, run_id):
        for run in self.by_target.values():
            if run["id"] == run_id and run["status"] == "running":
                run["status"] = "pending"
                return True
        return False

    def fail_pending(self, run_ids, error, **_kwargs):
        count = 0
        for run_id in run_ids:
            for run in self.by_target.values():
                if run["id"] == run_id and run["status"] == "pending":
                    run["status"] = "failed"
                    count += 1
        return count

    def has_dispatched(self, sync_id, execution_id, **_kwargs):
        return any(run["status"] == "running" for run in self.by_target.values())

    def fail_pending_for_execution(self, sync_id, execution_id, error, **_kwargs):
        compensable = []
        for run in sorted(self.by_target.values(), key=lambda r: r["id"]):
            if run["status"] == "pending" and self.fail_pending([run["id"]], error) == 1:
                compensable.append(run["id"])
        return compensable


def test_spawn_retry_after_mid_loop_broker_failure_does_not_duplicate(monkeypatch):
    from src.app.services import scheduler as scheduler_module
    from src.app.worker import pipeline as pipeline_module

    store = _ClaimStore()
    monkeypatch.setattr(pipeline_module, "claim_target_run", store.claim)
    monkeypatch.setattr(pipeline_module, "mark_run_dispatched", store.mark_dispatched)
    monkeypatch.setattr(pipeline_module, "rollback_run_dispatched", store.rollback_dispatched)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a: None)

    # Upfront counting: the spawn loop performs no per-child increments.
    assert not hasattr(scheduler_module, "increment_dispatch_counter")

    enqueued: list[str] = []
    failing = {"Jellyfin"}

    class FakeResult:
        def __init__(self, task_id):
            self.id = task_id

    def fake_delay(**kwargs):
        if kwargs["target_id"] in failing:
            raise RuntimeError("broker down mid-loop")
        enqueued.append(kwargs["target_id"])
        return FakeResult(f"child-{kwargs['target_id']}")

    monkeypatch.setattr(worker_tasks.sync_target_task, "delay", fake_delay)

    kwargs = dict(
        sync_id=7,
        target_ids=["Plex", "Jellyfin", "Youtube"],
        playlist_title="Mix",
        track_items=["t1"],
        source="deezer",
        playlist_url="https://www.deezer.com/playlist/1",
        resource_id=None,
        execution_id="exec-1",
        user_id="user-1",
        schedule_id=7,
        dispatch_token="token-1",
    )

    # Attempt 1: Plex dispatched, broker dies on Jellyfin.
    progress: dict = {}
    with pytest.raises(RuntimeError, match="broker down"):
        worker_tasks._spawn_target_children(**kwargs, progress=progress)
    assert progress["spawned_any"] is True
    assert len(progress["pending_run_ids"]) == 1  # Jellyfin claimed, not enqueued
    # Broker refusal rolled the flip back: Jellyfin is pending again (its
    # upfront slot stays counted for the retry), Plex stays dispatched.
    assert store.by_target["Plex"]["status"] == "running"
    assert store.by_target["Jellyfin"]["status"] == "pending"

    # Attempt 2 (parent retry/redelivery): only Jellyfin + Youtube spawn.
    failing.clear()
    spawned_any, pending = worker_tasks._spawn_target_children(**kwargs, progress=progress)
    assert spawned_any is True
    assert pending == []
    assert enqueued == ["Plex", "Jellyfin", "Youtube"]

    # Attempt 3 (redelivery after full dispatch): nothing respawns.
    spawned_any, pending = worker_tasks._spawn_target_children(**kwargs, progress=progress)
    assert spawned_any is True
    assert enqueued == ["Plex", "Jellyfin", "Youtube"]
    assert all(run["status"] == "running" for run in store.by_target.values())


class _SimulatedCrash(BaseException):
    """Worker kill: unlike a broker refusal, no cleanup code can run."""


class _MiniFakeValkey:
    """Eval fake for the acquire / child-finished scripts (upfront model)."""

    def __init__(self):
        self.store: dict[str, str] = {}

    def eval(self, script, numkeys, *args):
        from src.app.services.scheduler import _ACQUIRE_LOCK_SCRIPT, _CHILD_FINISHED_SCRIPT

        keys = list(args[:numkeys])
        argv = list(args[numkeys:])
        if script == _ACQUIRE_LOCK_SCRIPT:
            if keys[0] in self.store:
                return 0
            self.store[keys[0]] = argv[0]
            self.store[keys[1]] = f"{argv[0]}:{argv[2]}"
            return 1
        if script == _CHILD_FINISHED_SCRIPT:
            val = self.store.get(keys[1])
            if val is None:
                return 0
            tok, _, raw = val.partition(":")
            if tok != argv[0] or not raw.isdigit():
                return 0
            n = int(raw) - 1
            if n <= 0:
                self.store.pop(keys[1], None)
                self.store.pop(keys[0], None)
                return 1
            self.store[keys[1]] = f"{tok}:{n}"
            return 0
        raise AssertionError(f"Unexpected Lua script: {script[:40]}...")


def test_fast_first_child_and_broker_refusal_keep_lock_until_all_slots_retire(monkeypatch):
    """Transient-zero regression, integrated with the real spawn loop.

    Child 1 finishes (fast-fail) while the parent is still spawning target
    2; target 2 then hits a broker refusal and is rolled back; the parent
    retry spawns 2 and 3. The lock must survive until all three upfront
    slots retire — and retire exactly once each.
    """
    from src.app.services import scheduler as scheduler_module
    from src.app.worker import pipeline as pipeline_module

    fake = _MiniFakeValkey()

    class FakeService:
        @classmethod
        def get_sync_instance(cls):
            return fake

    monkeypatch.setattr(scheduler_module, "ValkeyService", FakeService)
    token = scheduler_module.acquire_dispatch_lock(7, child_count=3)
    assert token
    assert fake.store["ampy3:dispatch_counter:7"] == f"{token}:3"

    store = _ClaimStore()
    monkeypatch.setattr(pipeline_module, "claim_target_run", store.claim)
    monkeypatch.setattr(pipeline_module, "mark_run_dispatched", store.mark_dispatched)
    monkeypatch.setattr(pipeline_module, "rollback_run_dispatched", store.rollback_dispatched)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a: None)

    enqueued: list[str] = []
    failing = {"Jellyfin"}
    finish_first_child = {"Plex"}

    class FakeResult:
        def __init__(self, task_id):
            self.id = task_id

    def fake_delay(**kwargs):
        tid = kwargs["target_id"]
        if tid in failing:
            raise RuntimeError("broker refused Jellyfin")
        enqueued.append(tid)
        if tid in finish_first_child:
            # Child 1 runs to completion before the parent claims target 2.
            finish_first_child.discard(tid)
            scheduler_module._child_finished_dispatch_lock(7, token)
        return FakeResult(f"child-{tid}")

    monkeypatch.setattr(worker_tasks.sync_target_task, "delay", fake_delay)

    kwargs = dict(
        sync_id=7,
        target_ids=["Plex", "Jellyfin", "Youtube"],
        playlist_title="Mix",
        track_items=["t1"],
        source="deezer",
        playlist_url="https://www.deezer.com/playlist/1",
        resource_id=None,
        execution_id="exec-1",
        user_id="user-1",
        schedule_id=7,
        dispatch_token=token,
    )

    # Attempt 1: Plex spawns and finishes mid-loop; Jellyfin broker-refused.
    with pytest.raises(RuntimeError, match="broker refused"):
        worker_tasks._spawn_target_children(**kwargs, progress={})
    # Counter dropped only by Plex's finish (3 -> 2); the refusal rollback
    # performed no decrement, and the lock was never transiently released.
    assert fake.store["ampy3:dispatch_counter:7"] == f"{token}:2"
    assert fake.store["ampy3:dispatch_lock:7"] == token
    assert store.by_target["Jellyfin"]["status"] == "pending"

    # Attempt 2 (retry): Jellyfin + Youtube spawn; slots retire as their
    # children finish, exactly once each.
    failing.clear()
    spawned_any, pending = worker_tasks._spawn_target_children(**kwargs, progress={})
    assert spawned_any is True and pending == []
    assert enqueued == ["Plex", "Jellyfin", "Youtube"]
    assert fake.store["ampy3:dispatch_counter:7"] == f"{token}:2"

    scheduler_module._child_finished_dispatch_lock(7, token)
    assert fake.store["ampy3:dispatch_lock:7"] == token
    scheduler_module._child_finished_dispatch_lock(7, token)
    assert "ampy3:dispatch_lock:7" not in fake.store
    assert "ampy3:dispatch_counter:7" not in fake.store


def test_crash_after_broker_accept_before_delay_return_does_not_duplicate(monkeypatch):
    """Kill in the old delay→flip window: flip-first means no duplicate spawn.

    The fake broker accepts Plex's child, then the parent is killed
    (BaseException — no rollback/cleanup can run, as in a real kill) before
    ``.delay()`` returns. Redelivery must see Plex as dispatched.
    """
    from src.app.worker import pipeline as pipeline_module

    store = _ClaimStore()
    monkeypatch.setattr(pipeline_module, "claim_target_run", store.claim)
    monkeypatch.setattr(pipeline_module, "mark_run_dispatched", store.mark_dispatched)
    monkeypatch.setattr(pipeline_module, "rollback_run_dispatched", store.rollback_dispatched)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a: None)

    enqueued: list[str] = []
    crash_on = {"Plex"}

    class FakeResult:
        def __init__(self, task_id):
            self.id = task_id

    def fake_delay(**kwargs):
        tid = kwargs["target_id"]
        enqueued.append(tid)
        if tid in crash_on:
            crash_on.discard(tid)
            raise _SimulatedCrash("worker killed after broker accept")
        return FakeResult(f"child-{tid}")

    monkeypatch.setattr(worker_tasks.sync_target_task, "delay", fake_delay)

    kwargs = dict(
        sync_id=7,
        target_ids=["Plex", "Youtube"],
        playlist_title="Mix",
        track_items=["t1"],
        source="deezer",
        playlist_url="https://www.deezer.com/playlist/1",
        resource_id=None,
        execution_id="exec-1",
        user_id="user-1",
        schedule_id=7,
        dispatch_token="token-1",
    )

    with pytest.raises(_SimulatedCrash):
        worker_tasks._spawn_target_children(**kwargs, progress={})
    # The flip-first claim survived the kill: still running, not pending,
    # so the redelivered parent cannot spawn a second Plex child.
    assert store.by_target["Plex"]["status"] == "running"

    spawned_any, pending = worker_tasks._spawn_target_children(**kwargs, progress={})
    assert spawned_any is True and pending == []
    assert enqueued == ["Plex", "Youtube"]  # each exactly once


def test_fail_unspawned_runs_compensates_exactly_once(monkeypatch):
    """Permanent failure: pending + never-claimed fail once; dispatched keep slots."""
    from src.app.worker import pipeline as pipeline_module

    store = _ClaimStore()
    monkeypatch.setattr(pipeline_module, "claim_target_run", store.claim)
    monkeypatch.setattr(pipeline_module, "fail_pending_runs", store.fail_pending)

    # Plex dispatched in an earlier attempt; Jellyfin claimed + rolled back
    # (pending); Youtube never reached.
    plex_id, _ = store.claim(7, "Plex", "exec-1")
    store.mark_dispatched(plex_id)
    jellyfin_id, _ = store.claim(7, "Jellyfin", "exec-1")

    compensable, has_dispatched = pipeline_module.fail_unspawned_target_runs(
        7, ["Plex", "Jellyfin", "Youtube"], "exec-1", "broker down"
    )
    assert has_dispatched is True
    assert set(compensable) == {jellyfin_id, store.by_target["Youtube"]["id"]}
    assert store.by_target["Plex"]["status"] == "running"
    assert store.by_target["Jellyfin"]["status"] == "failed"
    assert store.by_target["Youtube"]["status"] == "failed"

    # Redelivered permanent-failure handling: nothing left to compensate.
    compensable2, has_dispatched2 = pipeline_module.fail_unspawned_target_runs(
        7, ["Plex", "Jellyfin", "Youtube"], "exec-1", "broker down"
    )
    assert compensable2 == []
    assert has_dispatched2 is True


def test_permanent_parent_failure_decrements_once_per_unspawned_slot(monkeypatch):
    """Wiring: permanent branch compensates each unspawned slot exactly once."""
    from src.app.services import scheduler as scheduler_module
    from src.app.worker import pipeline as pipeline_module

    _patch_parent(
        monkeypatch,
        {"sync_id": 55, "track_items": ["t1"], "playlist_title": "Mix"},
    )
    monkeypatch.setattr(worker_tasks, "set_fetch_phase", lambda *a, **k: None)
    monkeypatch.setattr(worker_tasks.sync_playlists_task, "max_retries", 0)

    def fake_spawn(**kwargs):
        kwargs["progress"]["started"] = True
        kwargs["progress"]["spawned_any"] = True
        kwargs["progress"]["pending_run_ids"] = [101]
        raise RuntimeError("broker down mid-loop")

    monkeypatch.setattr(worker_tasks, "_spawn_target_children", fake_spawn)

    helper_calls = []

    def fake_fail_unspawned(sync_id, target_ids, execution_id, error):
        helper_calls.append((sync_id, list(target_ids), execution_id))
        return [101, 102], True

    monkeypatch.setattr(pipeline_module, "fail_unspawned_target_runs", fake_fail_unspawned)

    decrements: list[tuple[int, str]] = []
    monkeypatch.setattr(
        scheduler_module,
        "decrement_dispatch_counter",
        lambda sid, tok: decrements.append((sid, tok)) or True,
    )

    with pytest.raises(RuntimeError, match="broker down"):
        worker_tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex", "Jellyfin"],
            schedule_id=7,
            dispatch_token="token-1",
            sync_id=55,
            execution_id="exec-1",
        )

    assert helper_calls == [(55, ["Plex", "Jellyfin"], "exec-1")]
    assert decrements == [(7, "token-1"), (7, "token-1")]
    # A dispatched child remains outstanding, so the parent postrun must not
    # release the lock outright.
    assert _parent_outcome().spawned_targets is True


# ─── Retried parent must not release the lock under an in-flight child ────


def test_retry_fetch_permanent_failure_keeps_lock_until_dispatched_child_finishes(monkeypatch):
    """Attempt 2 exits before spawning; attempt 1's child still owns its slot.

    The DB says Plex was dispatched (running) and Jellyfin is a pending
    claim from the earlier attempt. The permanent failure must fail
    Jellyfin's claim DB-scoped with one compensating decrement, leave
    Plex's slot to its child, and keep lock+counter intact until the
    child finishes.
    """
    from src.app.services import scheduler as scheduler_module
    from src.app.worker import pipeline as pipeline_module

    fake = _MiniFakeValkey()

    class FakeService:
        @classmethod
        def get_sync_instance(cls):
            return fake

    monkeypatch.setattr(scheduler_module, "ValkeyService", FakeService)
    token = scheduler_module.acquire_dispatch_lock(7, child_count=2)
    assert token

    _patch_parent(
        monkeypatch,
        {"sync_id": 55, "track_items": ["t1"], "playlist_title": "Mix"},
    )

    store = _ClaimStore()
    plex_id, _ = store.claim(55, "Plex", "exec-1")
    store.mark_dispatched(plex_id)  # attempt 1 dispatched Plex; child running
    jellyfin_id, _ = store.claim(55, "Jellyfin", "exec-1")  # claimed, rolled back
    monkeypatch.setattr(pipeline_module, "claim_target_run", store.claim)
    monkeypatch.setattr(pipeline_module, "mark_run_dispatched", store.mark_dispatched)
    monkeypatch.setattr(pipeline_module, "rollback_run_dispatched", store.rollback_dispatched)
    monkeypatch.setattr(pipeline_module, "fail_pending_runs", store.fail_pending)
    monkeypatch.setattr(pipeline_module, "has_dispatched_child", store.has_dispatched)
    monkeypatch.setattr(
        pipeline_module, "fail_pending_runs_for_execution", store.fail_pending_for_execution
    )

    def fetch_boom(*a, **k):
        raise RuntimeError("fetch permanently down")

    monkeypatch.setattr(worker_tasks.SyncPipeline, "fetch_source", staticmethod(fetch_boom))
    monkeypatch.setattr(worker_tasks.sync_playlists_task, "max_retries", 0)

    released = []
    monkeypatch.setattr(
        scheduler_module, "release_dispatch_lock", lambda sid, tok: released.append((sid, tok))
    )

    with pytest.raises(RuntimeError, match="fetch permanently down"):
        worker_tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex", "Jellyfin"],
            schedule_id=7,
            dispatch_token=token,
            sync_id=55,
            execution_id="exec-1",
        )

    # Parent postrun must not release outright while Plex's child runs.
    assert _parent_outcome().spawned_targets is True
    worker_tasks._release_dispatch_lock_on_postrun(
        sender=worker_tasks.sync_playlists_task,
        kwargs={
            "schedule_id": 7,
            "dispatch_token": token,
            "target_ids": ["Plex", "Jellyfin"],
            "sync_id": 55,
            "execution_id": "exec-1",
        },
        state="FAILURE",
    )
    assert released == []

    # Jellyfin's earlier pending claim was failed terminally (one
    # compensating decrement: counter 2 -> 1); Plex's dispatched run and
    # its slot are untouched, so lock + counter stay intact.
    assert store.by_target["Plex"]["status"] == "running"
    assert store.by_target["Jellyfin"]["status"] == "failed"
    assert fake.store["ampy3:dispatch_counter:7"] == f"{token}:1"
    assert fake.store["ampy3:dispatch_lock:7"] == token

    # The child finishing retires the last slot and releases the lock.
    scheduler_module._child_finished_dispatch_lock(7, token)
    assert "ampy3:dispatch_lock:7" not in fake.store
    assert "ampy3:dispatch_counter:7" not in fake.store


def test_permanent_failure_helper_raising_preserves_original_and_spawned_state(monkeypatch):
    """fail_unspawned_target_runs raising must not mask the original error.

    spawned_targets is assigned BEFORE the helper runs (from DB-dispatched
    state), so the helper failure still leaves the postrun lock-safe.
    """
    from src.app.services import scheduler as scheduler_module
    from src.app.worker import pipeline as pipeline_module

    _patch_parent(
        monkeypatch,
        {"sync_id": 55, "track_items": ["t1"], "playlist_title": "Mix"},
    )
    monkeypatch.setattr(worker_tasks.sync_playlists_task, "max_retries", 0)
    # An earlier attempt dispatched a child (DB truth); this attempt's own
    # spawn progress knows nothing of it.
    monkeypatch.setattr(pipeline_module, "has_dispatched_child", lambda *a, **k: True)

    def fake_spawn(**kwargs):
        kwargs["progress"]["started"] = True
        kwargs["progress"]["spawned_any"] = False
        kwargs["progress"]["pending_run_ids"] = [101]
        raise RuntimeError("broker down mid-loop")

    monkeypatch.setattr(worker_tasks, "_spawn_target_children", fake_spawn)

    def exploding_fail_unspawned(sync_id, target_ids, execution_id, error):
        raise RuntimeError("db exploded in helper")

    monkeypatch.setattr(pipeline_module, "fail_unspawned_target_runs", exploding_fail_unspawned)

    decrements: list[tuple[int, str]] = []
    monkeypatch.setattr(
        scheduler_module,
        "decrement_dispatch_counter",
        lambda sid, tok: decrements.append((sid, tok)) or True,
    )

    with pytest.raises(RuntimeError) as excinfo:
        worker_tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex", "Jellyfin"],
            schedule_id=7,
            dispatch_token="token-1",
            sync_id=55,
            execution_id="exec-1",
        )

    # The original broker error propagates; the helper's error is logged,
    # not substituted. No compensable ids are known, so nothing decrements.
    assert "broker down mid-loop" in str(excinfo.value)
    assert "db exploded" not in str(excinfo.value)
    assert decrements == []
    assert _parent_outcome().spawned_targets is True


def test_early_parent_exits_derive_spawned_from_db(monkeypatch):
    """Empty/DROPPED/VALIDATION retry exits keep the lock under a live child."""
    from src.app.worker import pipeline as pipeline_module
    from src.app.worker.errors import SyncScheduleMissingError, SyncValidationError

    _patch_parent(
        monkeypatch,
        {"sync_id": 55, "track_items": [], "playlist_title": "Mix"},
    )

    store = _ClaimStore()
    plex_id, _ = store.claim(55, "Plex", "exec-1")
    store.mark_dispatched(plex_id)
    monkeypatch.setattr(pipeline_module, "has_dispatched_child", store.has_dispatched)

    def run_parent():
        return worker_tasks.sync_playlists_task.run(
            playlist_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex"],
            schedule_id=7,
            dispatch_token="token-1",
            sync_id=55,
            execution_id="exec-1",
        )

    def empty_fetch(*a, **k):
        return {"sync_id": 55, "track_items": [], "playlist_title": "Mix"}

    def dropped_fetch(*a, **k):
        raise SyncScheduleMissingError(55)

    def validation_fetch(*a, **k):
        raise SyncValidationError("bad source")

    for fetch, expected_status in [
        (empty_fetch, "SUCCESS"),
        (dropped_fetch, "DROPPED"),
        (validation_fetch, "VALIDATION_ERROR"),
    ]:
        monkeypatch.setattr(worker_tasks.SyncPipeline, "fetch_source", staticmethod(fetch))
        result = run_parent()
        assert result["status"] == expected_status
        assert _parent_outcome().spawned_targets is True

    # Once the DB no longer shows a running child, the same exits release.
    store.by_target["Plex"]["status"] = "completed"
    monkeypatch.setattr(worker_tasks.SyncPipeline, "fetch_source", staticmethod(empty_fetch))
    assert run_parent()["status"] == "SUCCESS"
    assert _parent_outcome().spawned_targets is False


def test_db_dispatched_check_fails_safe_on_lookup_error(monkeypatch):
    """A DB lookup failure assumes dispatched (keeps the lock) rather than releasing."""
    from src.app.worker import pipeline as pipeline_module

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(pipeline_module, "has_dispatched_child", boom)
    assert worker_tasks._db_has_dispatched_child(55, "exec-1") is True
    assert worker_tasks._db_has_dispatched_child(None, "exec-1") is False


# ─── Worker-lost retry adoption (bounded, per-task) ───────────────────────


def test_worker_lost_retry_is_bounded_per_task():
    for task in (
        worker_tasks.sync_playlists_task,
        worker_tasks.sync_target_task,
        worker_tasks.match_track_task,
    ):
        assert task.retry_on_worker_lost is True
        assert task.max_retries == 3
        # Aligned with the first _retry_countdown backoff step (60s + jitter).
        assert task.default_retry_delay == 60


def test_dispatch_mints_stable_execution_id_when_omitted(monkeypatch):
    from src.app.services import scheduler as scheduler_module

    captured = {}

    class FakeDispatcher:
        def enqueue_sync(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(id="task-1")

    monkeypatch.setattr(scheduler_module, "get_task_dispatcher", lambda: FakeDispatcher())
    scheduler_module.dispatch_sync_task(
        playlist_url="https://www.deezer.com/playlist/1",
        source="deezer",
        target_ids=["Plex"],
        target_playlist_name="Mix",
        user_id="user-1",
    )
    # Minted at enqueue time so retries/redeliveries of the same message
    # carry the identical id into the claim dedupe.
    assert captured["execution_id"]
    assert len(captured["execution_id"]) == 32


# ─── Parent fetch-phase keying + spawned-flag reset order ─────────────────


def _parent_outcome():
    key = worker_tasks._dispatch_task_key(worker_tasks.sync_playlists_task)
    return worker_tasks._dispatch_outcomes[key]


def _patch_parent(monkeypatch, fetch_result):
    from src.app.worker import pipeline as pipeline_module

    monkeypatch.setattr(worker_tasks, "_refresh_config_if_changed", lambda: None)
    monkeypatch.setattr(worker_tasks, "register_sync_task", lambda *a: None)
    monkeypatch.setattr(worker_tasks, "unregister_sync_task", lambda *a: None)
    monkeypatch.setattr(worker_tasks, "log_event_sync", lambda **k: None)
    monkeypatch.setattr(worker_tasks, "task_scope", lambda **k: nullcontext())
    # Hermetic DB-dispatched defaults for the retried-parent checks; tests
    # for those paths override these with store-backed implementations.
    monkeypatch.setattr(pipeline_module, "has_dispatched_child", lambda *a, **k: False)
    monkeypatch.setattr(pipeline_module, "fail_pending_runs_for_execution", lambda *a, **k: [])
    monkeypatch.setattr(worker_tasks, "set_fetch_phase", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_tasks.SyncPipeline, "fetch_source", staticmethod(lambda *a, **k: fetch_result)
    )


def test_ad_hoc_fetch_phase_keyed_by_sync_id(monkeypatch):
    phases: list[tuple] = []
    _patch_parent(
        monkeypatch,
        {"sync_id": 55, "track_items": [], "playlist_title": "Mix"},
    )
    monkeypatch.setattr(
        worker_tasks, "set_fetch_phase", lambda sid, status, **k: phases.append((sid, status))
    )

    result = worker_tasks.sync_playlists_task.run(
        playlist_url="https://www.deezer.com/playlist/1",
        source="deezer",
        target_ids=["Plex"],
        sync_id=55,
        execution_id="exec-1",
    )

    assert result["status"] == "SUCCESS"
    assert phases[0] == (55, "running")


def test_spawned_flag_reset_before_config_refresh(monkeypatch):
    """A stale spawned_targets=True must not survive a fail-closed refresh error."""

    def boom():
        raise RuntimeError("secret_key could not be unwrapped")

    monkeypatch.setattr(worker_tasks, "_refresh_config_if_changed", boom)
    key = worker_tasks._dispatch_task_key(worker_tasks.sync_playlists_task)
    worker_tasks._dispatch_outcomes[key] = worker_tasks.SyncDispatchOutcome(spawned_targets=True)

    with pytest.raises(RuntimeError, match="unwrapped"):
        worker_tasks.sync_playlists_task.run(playlist_url="https://example.test/pl")

    # The stale outcome is cleared on entry and nothing replaces it when the
    # fail-closed config refresh raises before orchestration starts.
    assert worker_tasks._dispatch_outcomes.get(key) is None


# ─── Revocation set at async enqueue time ─────────────────────────────────


async def test_register_sync_task_async_writes_revocation_set(monkeypatch):
    from src.app.services import sync_tasks

    class FakeAsyncValkey:
        def __init__(self):
            self.sets: dict[str, set] = {}
            self.expires: dict[str, int] = {}
            self.strings: dict[str, str] = {}

        async def sadd(self, key, value):
            self.sets.setdefault(key, set()).add(value)

        async def expire(self, key, ttl):
            self.expires[key] = ttl

        async def set(self, key, value, ex=None):
            self.strings[key] = value

    fake = FakeAsyncValkey()

    class FakeService:
        @classmethod
        def get_instance(cls):
            return fake

    monkeypatch.setattr(sync_tasks, "ValkeyService", FakeService)
    await sync_tasks.register_sync_task_async(42, "task-a")

    assert fake.sets["ampy3:sync-tasks:42"] == {"task-a"}
    assert fake.expires["ampy3:sync-tasks:42"] == sync_tasks.KEY_TTL_SECONDS
    assert fake.strings["ampy3:task-to-sync:task-a"] == "42"


# ─── Deleted schedule while queued: drop before source fetch ──────────────


def test_fetch_phase_drops_deleted_schedule_before_fetch(monkeypatch):
    from src.app.worker import phases as phases_module
    from src.app.worker.errors import SyncScheduleMissingError
    from src.app.worker.phases import FetchPhase

    fetched = []

    class FakeDb:
        def get(self, model, pk):
            return None

    class FakeSource:
        source_id = "deezer"

        @classmethod
        def supports_url(cls, url):
            return True

        async def get_playlist(self, url):
            fetched.append(url)
            raise AssertionError("source must not be fetched for a deleted schedule")

    monkeypatch.setattr(phases_module, "session_scope", lambda: nullcontext(FakeDb()))
    monkeypatch.setattr(phases_module.SourceRegistry, "get", lambda source_id: FakeSource)

    ctx = SimpleNamespace(playlist_title=None, target_id="Plex")
    with pytest.raises(SyncScheduleMissingError):
        FetchPhase().execute(
            ctx,
            {
                "source_url": "https://www.deezer.com/playlist/1",
                "source": "deezer",
                "schedule_id": 999,
                "target_ids": ["Plex"],
            },
        )
    assert fetched == []


# ─── DISPATCHED parent status is not terminal ─────────────────────────────


def _run_row(run_id, target_id, status, execution_id="exec-1"):
    return SimpleNamespace(
        id=run_id,
        target_id=target_id,
        status=status,
        execution_id=execution_id,
        matched_count=0,
        failed_count=0,
        error_message=None,
    )


async def _status_for_runs(monkeypatch, runs):
    from src.app.services import sync_task_status

    dispatched = {
        "task_id": "parent-1",
        "status": "SUCCESS",
        "ready": True,
        "result": {"status": "DISPATCHED", "sync_id": 42, "execution_id": "exec-1"},
    }
    monkeypatch.setattr(sync_task_status, "get_sync_id_for_task_async", AsyncMock(return_value=42))
    monkeypatch.setattr(sync_task_status, "_get_sync_status_task", lambda task_id: dispatched)

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def scalar_one_or_none(self):
            return self._rows[0] if self._rows else None

        def scalars(self):
            return SimpleNamespace(all=lambda: self._rows)

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            entity = stmt.column_descriptions[0]["type"]
            if entity is SyncRun:
                return _Result(runs)
            return _Result([SimpleNamespace(id=42, user_id="user-1")])

    monkeypatch.setattr(sync_task_status, "AsyncSessionLocal", lambda: _Session())
    return await sync_task_status.get_task_status("parent-1", "user-1")


async def test_dispatched_parent_with_running_child_is_not_ready(monkeypatch):
    result = await _status_for_runs(
        monkeypatch,
        [_run_row(1, "Plex", "completed"), _run_row(2, "Jellyfin", "running")],
    )
    assert result["status"] == "RUNNING"
    assert result["ready"] is False
    assert {t["target_id"] for t in result["result"]["targets"]} == {"Plex", "Jellyfin"}


async def test_dispatched_parent_with_all_children_terminal_is_ready(monkeypatch):
    result = await _status_for_runs(
        monkeypatch,
        [_run_row(1, "Plex", "completed"), _run_row(2, "Jellyfin", "failed")],
    )
    assert result["ready"] is True
    assert result["result"]["status"] == "DISPATCHED"


async def test_dispatched_parent_without_children_is_not_ready(monkeypatch):
    result = await _status_for_runs(monkeypatch, [])
    assert result["status"] == "RUNNING"
    assert result["ready"] is False


# ─── PostgreSQL-enforced constraint paths ─────────────────────────────────


def test_second_finalize_snapshot_is_idempotent_postgres():
    from src.app.worker.phases import FinalizePhase

    engine = _pg_engine()
    try:
        with _committing_session(engine) as db:
            sync_id = _seed_sync(db)
            run = SyncRun(
                sync_id=sync_id, target_id="jellyfin", status="running", execution_id="exec-1"
            )
            db.add(run)
            db.flush()
            run_track = SyncRunTrack(
                run_id=run.id, position=0, item_id="src1", source_title="Song 1"
            )
            db.add(run_track)
            track = PlaylistTrack(
                sync_id=sync_id, position=0, item_id="src1", source_title="Song 1"
            )
            db.add(track)
            db.flush()
            db.add(
                PlaylistTrackTarget(
                    playlist_track_id=track.id,
                    target_id="jellyfin",
                    item_id="plex-1",
                    title="Song 1",
                )
            )
            db.flush()
            run_id, run_track_id = run.id, run_track.id

        ctx = SimpleNamespace(
            sync_id=sync_id, target_id="jellyfin", sync_run_id=run_id, execution_id="exec-1"
        )
        with _committing_session(engine) as db:
            FinalizePhase()._snapshot_history(db, ctx)
        # Second finalize of the same run hits the unique constraint path:
        # ON CONFLICT DO UPDATE keeps exactly one snapshot row.
        with _committing_session(engine) as db:
            FinalizePhase()._snapshot_history(db, ctx)

        with engine.connect() as conn:
            count = conn.execute(
                select(func.count())
                .select_from(SyncRunTrackTarget)
                .where(SyncRunTrackTarget.sync_run_track_id == run_track_id)
            ).scalar_one()
        assert count == 1
    finally:
        engine.dispose()


def test_record_failed_run_scopes_to_execution_postgres(monkeypatch):
    from src.app.worker.context import SyncContext

    engine = _pg_engine()
    try:
        with _committing_session(engine) as db:
            sync_id = _seed_sync(db)
            run_a = SyncRun(
                sync_id=sync_id, target_id="Plex", status="running", execution_id="exec-a"
            )
            run_b = SyncRun(
                sync_id=sync_id, target_id="Plex", status="running", execution_id="exec-b"
            )
            db.add_all([run_a, run_b])
            db.flush()
            a_id, b_id = run_a.id, run_b.id

        ctx = SyncContext(
            sync_id=sync_id,
            target_id="Plex",
            execution_id="exec-a",
            sync_run_id=a_id,
        )
        # _record_failed_run is post-UoW compensation: it now opens its
        # standalone session_scope() boundary directly (T61a tripwire),
        # so the test seam is the tasks-module session_scope.
        monkeypatch.setattr(worker_tasks, "session_scope", lambda: _committing_session(engine))
        worker_tasks._record_failed_run(ctx, "boom")

        with engine.connect() as conn:
            rows = {
                r.id: (r.status, r.error_message)
                for r in conn.execute(select(SyncRun.id, SyncRun.status, SyncRun.error_message))
            }
        assert rows[a_id] == ("failed", "boom")
        assert rows[b_id][0] == "running"
    finally:
        engine.dispose()


def test_claim_target_run_dedupes_postgres():
    from src.app.worker.pipeline import claim_target_run, fail_pending_runs, mark_run_dispatched

    engine = _pg_engine()
    try:
        with _committing_session(engine) as db:
            sync_id = _seed_sync(db)
            db.add(
                PlaylistTrack(sync_id=sync_id, position=0, item_id="src1", source_title="Song 1")
            )
            db.flush()
        factory = lambda: Session(engine)  # noqa: E731

        run_id, disposition = claim_target_run(sync_id, "Plex", "exec-1", session_factory=factory)
        assert disposition == "pending"
        assert run_id is not None
        # Re-claim before dispatch: same pending run, no duplicate row.
        again_id, again_disposition = claim_target_run(
            sync_id, "Plex", "exec-1", session_factory=factory
        )
        assert (again_id, again_disposition) == (run_id, "pending")

        assert mark_run_dispatched(run_id, session_factory=factory) is True
        # Exactly-once flip gate.
        assert mark_run_dispatched(run_id, session_factory=factory) is False
        # After dispatch the claim reports dispatched: parent must not respawn.
        third_id, third_disposition = claim_target_run(
            sync_id, "Plex", "exec-1", session_factory=factory
        )
        assert (third_id, third_disposition) == (run_id, "dispatched")

        # Claimed-but-unspawned on permanent parent failure: terminally failed.
        other_id, other_disposition = claim_target_run(
            sync_id, "Jellyfin", "exec-1", session_factory=factory
        )
        assert other_disposition == "pending"
        assert fail_pending_runs([other_id], "broker down", session_factory=factory) == 1
        with engine.connect() as conn:
            row = conn.execute(
                select(SyncRun.status, SyncRun.error_message).where(SyncRun.id == other_id)
            ).one()
        assert row == ("failed", "broker down")
        # A later claim for that target/execution is terminal, not respawned.
        late_id, late_disposition = claim_target_run(
            sync_id, "Jellyfin", "exec-1", session_factory=factory
        )
        assert (late_id, late_disposition) == (other_id, "terminal")
    finally:
        engine.dispose()


def test_rollback_and_fail_unspawned_exactly_once_postgres():
    from src.app.worker.pipeline import (
        claim_target_run,
        fail_unspawned_target_runs,
        mark_run_dispatched,
        rollback_run_dispatched,
    )

    engine = _pg_engine()
    try:
        with _committing_session(engine) as db:
            sync_id = _seed_sync(db)
            db.add(
                PlaylistTrack(sync_id=sync_id, position=0, item_id="src1", source_title="Song 1")
            )
            db.flush()
        factory = lambda: Session(engine)  # noqa: E731

        # Broker-refusal rollback: flip at claim time, undo on refusal,
        # re-flip on retry — each transition wins exactly once.
        run_id, disposition = claim_target_run(sync_id, "Plex", "exec-1", session_factory=factory)
        assert disposition == "pending"
        assert mark_run_dispatched(run_id, session_factory=factory) is True
        assert rollback_run_dispatched(run_id, session_factory=factory) is True
        assert rollback_run_dispatched(run_id, session_factory=factory) is False
        assert claim_target_run(sync_id, "Plex", "exec-1", session_factory=factory) == (
            run_id,
            "pending",
        )
        assert mark_run_dispatched(run_id, session_factory=factory) is True

        # Permanent failure: Youtube was claimed but never enqueued (still
        # pending after a rollback); Deezer was never reached by the loop.
        yt_id, yt_disposition = claim_target_run(
            sync_id, "Youtube", "exec-1", session_factory=factory
        )
        assert yt_disposition == "pending"

        compensable, has_dispatched = fail_unspawned_target_runs(
            sync_id,
            ["Plex", "Youtube", "Deezer"],
            "exec-1",
            "broker down",
            session_factory=factory,
        )
        assert has_dispatched is True
        assert yt_id in compensable
        assert len(compensable) == 2
        with engine.connect() as conn:
            statuses = {
                r.target_id: r.status
                for r in conn.execute(
                    select(SyncRun.target_id, SyncRun.status).where(
                        SyncRun.execution_id == "exec-1"
                    )
                )
            }
        assert statuses == {"Plex": "running", "Youtube": "failed", "Deezer": "failed"}

        # Re-entry (redelivered permanent failure) compensates nothing twice.
        compensable2, has_dispatched2 = fail_unspawned_target_runs(
            sync_id,
            ["Plex", "Youtube", "Deezer"],
            "exec-1",
            "broker down",
            session_factory=factory,
        )
        assert compensable2 == []
        assert has_dispatched2 is True
    finally:
        engine.dispose()


def test_has_dispatched_and_fail_pending_for_execution_postgres():
    from src.app.worker.pipeline import (
        claim_target_run,
        fail_pending_runs_for_execution,
        has_dispatched_child,
        mark_run_dispatched,
    )

    engine = _pg_engine()
    try:
        with _committing_session(engine) as db:
            sync_id = _seed_sync(db)
            db.add(
                PlaylistTrack(sync_id=sync_id, position=0, item_id="src1", source_title="Song 1")
            )
            db.flush()
        factory = lambda: Session(engine)  # noqa: E731

        plex_id, _ = claim_target_run(sync_id, "Plex", "exec-1", session_factory=factory)
        assert mark_run_dispatched(plex_id, session_factory=factory) is True
        jellyfin_id, _ = claim_target_run(sync_id, "Jellyfin", "exec-1", session_factory=factory)

        # DB-derived dispatched state is execution-scoped.
        assert has_dispatched_child(sync_id, "exec-1", session_factory=factory) is True
        assert has_dispatched_child(sync_id, "exec-other", session_factory=factory) is False
        assert has_dispatched_child(sync_id, None, session_factory=factory) is False

        # Earlier attempts' pending claims fail terminally, exactly once;
        # the dispatched run is untouched.
        assert fail_pending_runs_for_execution(
            sync_id, "exec-1", "fetch down", session_factory=factory
        ) == [jellyfin_id]
        assert (
            fail_pending_runs_for_execution(
                sync_id, "exec-1", "fetch down", session_factory=factory
            )
            == []
        )
        with engine.connect() as conn:
            statuses = {
                r.target_id: r.status
                for r in conn.execute(
                    select(SyncRun.target_id, SyncRun.status).where(
                        SyncRun.execution_id == "exec-1"
                    )
                )
            }
        assert statuses == {"Plex": "running", "Jellyfin": "failed"}
    finally:
        engine.dispose()
