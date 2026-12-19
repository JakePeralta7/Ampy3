"""Dispatch lock ownership and release semantics (review fix 2 follow-up)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app.services import scheduler as scheduler_service
from src.app.services.scheduler import (
    _ACQUIRE_LOCK_SCRIPT,
    _CHILD_FINISHED_SCRIPT,
    _RELEASE_LOCK_SCRIPT,
)
from src.app.services.sync_service import SyncConflictError
from src.app.worker import tasks as worker_tasks


class FakeValkey:
    """In-memory stand-in for the Valkey client, including the two lock Lua scripts."""

    def __init__(self, store=None, fail=False):
        self.store = store or {}
        self.fail = fail

    def set(self, name, value, nx=False, ex=None):
        if self.fail:
            raise RuntimeError("valkey down")
        if nx and name in self.store:
            return False
        self.store[name] = value
        return True

    def get(self, name):
        if self.fail:
            raise RuntimeError("valkey down")
        return self.store.get(name)

    def delete(self, name):
        if self.fail:
            raise RuntimeError("valkey down")
        self.store.pop(name, None)
        return True

    def eval(self, script, numkeys, *args):
        if self.fail:
            raise RuntimeError("valkey down")
        keys = list(args[:numkeys])
        argv = list(args[numkeys:])
        if script == _ACQUIRE_LOCK_SCRIPT:
            return self._acquire(keys[0], keys[1], argv[0], argv[2])
        if script == _CHILD_FINISHED_SCRIPT:
            return self._child_finished(keys[0], keys[1], argv[0], int(argv[1]))
        if script == _RELEASE_LOCK_SCRIPT:
            return self._release(keys[0], keys[1], argv[0])
        raise AssertionError(f"Unexpected Lua script: {script[:40]}...")

    def _acquire(self, lock_key, counter_key, token, initial):
        if lock_key in self.store:
            return 0
        self.store[lock_key] = token
        self.store[counter_key] = f"{token}:{initial}"
        return 1

    def _release(self, lock_key, counter_key, token):
        current = self.store.get(lock_key)
        if current is None or current != token:
            return 0
        self.store.pop(lock_key, None)
        self.store.pop(counter_key, None)
        return 1

    def _child_finished(self, lock_key, counter_key, token, ttl):
        val = self.store.get(counter_key)
        if val is None:
            return 0
        stored_token, _, raw_n = val.partition(":")
        if stored_token != token or not raw_n.isdigit():
            return 0
        n = int(raw_n) - 1
        if n <= 0:
            self.store.pop(counter_key, None)
            self.store.pop(lock_key, None)
            return 1
        self.store[counter_key] = f"{stored_token}:{n}"
        return 0


class FakeValkeyService:
    client = None

    @classmethod
    def get_sync_instance(cls):
        return cls.client

    @classmethod
    def get_instance(cls):
        return AsyncFakeValkeyAdapter(cls.client)


class AsyncFakeValkeyAdapter:
    """Async facade over the synchronous FakeValkey store."""

    def __init__(self, inner):
        self.inner = inner

    async def eval(self, script, numkeys, *args):
        return self.inner.eval(script, numkeys, *args)

    async def set(self, name, value, **kwargs):
        return self.inner.set(name, value, **kwargs)

    async def get(self, name):
        return self.inner.get(name)


def _patch_valkey(monkeypatch, valkey):
    monkeypatch.setattr(scheduler_service, "ValkeyService", FakeValkeyService)
    FakeValkeyService.client = valkey


def test_acquire_returns_owner_token_and_initializes_counter_upfront(monkeypatch):
    valkey = FakeValkey()
    _patch_valkey(monkeypatch, valkey)

    token = scheduler_service.acquire_dispatch_lock(7, child_count=3)
    assert token
    assert valkey.store["ampy3:dispatch_lock:7"] == token
    # Atomic init: the counter exists from the same script, already holding
    # every target slot of this dispatch — no per-child increments follow.
    assert valkey.store["ampy3:dispatch_counter:7"] == f"{token}:3"
    # The per-child increment path is gone with the upfront model.
    assert not hasattr(scheduler_service, "increment_dispatch_counter")

    # A stale token cannot retire another owner's slots.
    scheduler_service.decrement_dispatch_counter(7, "some-other-token")
    assert valkey.store["ampy3:dispatch_counter:7"] == f"{token}:3"


def test_acquire_returns_none_when_locked(monkeypatch):
    valkey = FakeValkey({"ampy3:dispatch_lock:7": "other-owner"})
    _patch_valkey(monkeypatch, valkey)

    assert scheduler_service.acquire_dispatch_lock(7) is None
    assert "ampy3:dispatch_counter:7" not in valkey.store


def test_acquire_fails_closed_on_valkey_outage(monkeypatch):
    """Without the lock there is no duplicate-dispatch protection, so skip."""
    valkey = FakeValkey(fail=True)
    _patch_valkey(monkeypatch, valkey)

    assert scheduler_service.acquire_dispatch_lock(7) is None
    assert "ampy3:dispatch_lock:7" not in valkey.store
    assert "ampy3:dispatch_counter:7" not in valkey.store


def test_release_only_deletes_matching_owner_token(monkeypatch):
    valkey = FakeValkey(
        {
            "ampy3:dispatch_lock:8": "expected-token",
            "ampy3:dispatch_counter:8": "expected-token:1",
        }
    )
    _patch_valkey(monkeypatch, valkey)

    scheduler_service.release_dispatch_lock(8, "other-token")
    assert valkey.store["ampy3:dispatch_lock:8"] == "expected-token"

    scheduler_service.release_dispatch_lock(8, "expected-token")
    assert "ampy3:dispatch_lock:8" not in valkey.store
    assert "ampy3:dispatch_counter:8" not in valkey.store


def test_release_noops_without_token_or_missing_key(monkeypatch):
    _patch_valkey(monkeypatch, FakeValkey())

    scheduler_service.release_dispatch_lock(9, None)
    scheduler_service.release_dispatch_lock(9, "token")  # key absent -> no-op


def test_release_swallows_valkey_errors(monkeypatch):
    valkey = FakeValkey({"ampy3:dispatch_lock:10": "t"}, fail=True)
    _patch_valkey(monkeypatch, valkey)

    scheduler_service.release_dispatch_lock(10, "t")  # must not raise


def test_child_finish_decrements_and_last_child_releases(monkeypatch):
    valkey = FakeValkey()
    _patch_valkey(monkeypatch, valkey)

    token = scheduler_service.acquire_dispatch_lock(11, child_count=2)

    scheduler_service._child_finished_dispatch_lock(11, token)
    assert valkey.store["ampy3:dispatch_counter:11"] == f"{token}:1"
    assert "ampy3:dispatch_lock:11" in valkey.store

    scheduler_service._child_finished_dispatch_lock(11, token)
    assert "ampy3:dispatch_counter:11" not in valkey.store
    assert "ampy3:dispatch_lock:11" not in valkey.store
    # A further decrement against the deleted counter is inert (no resurrection).
    scheduler_service.decrement_dispatch_counter(11, token)
    assert "ampy3:dispatch_lock:11" not in valkey.store
    assert "ampy3:dispatch_counter:11" not in valkey.store


def test_fast_first_child_cannot_transiently_zero_counter_mid_spawn(monkeypatch):
    """Regression: upfront counting keeps the lock while the parent still spawns."""
    valkey = FakeValkey()
    _patch_valkey(monkeypatch, valkey)

    token = scheduler_service.acquire_dispatch_lock(14, child_count=3)

    # First child (fast-fail connection test) finishes before the parent has
    # claimed/spawned targets 2..3: counter drops 3 -> 2, lock stays held.
    scheduler_service._child_finished_dispatch_lock(14, token)
    assert valkey.store["ampy3:dispatch_counter:14"] == f"{token}:2"
    assert valkey.store["ampy3:dispatch_lock:14"] == token
    # A new dispatch cannot slip in during the remaining spawn window.
    assert scheduler_service.acquire_dispatch_lock(14, child_count=3) is None

    scheduler_service._child_finished_dispatch_lock(14, token)
    assert valkey.store["ampy3:dispatch_lock:14"] == token
    scheduler_service._child_finished_dispatch_lock(14, token)
    assert "ampy3:dispatch_lock:14" not in valkey.store
    assert "ampy3:dispatch_counter:14" not in valkey.store


def test_child_finish_ignores_stale_token(monkeypatch):
    valkey = FakeValkey()
    _patch_valkey(monkeypatch, valkey)

    token = scheduler_service.acquire_dispatch_lock(12, child_count=1)
    scheduler_service._child_finished_dispatch_lock(12, "some-other-token")
    assert valkey.store["ampy3:dispatch_counter:12"] == f"{token}:1"
    assert "ampy3:dispatch_lock:12" in valkey.store


def test_child_finish_swallows_valkey_errors(monkeypatch):
    valkey = FakeValkey({"ampy3:dispatch_counter:13": "t:1"}, fail=True)
    _patch_valkey(monkeypatch, valkey)

    scheduler_service._child_finished_dispatch_lock(13, "t")  # must not raise


async def test_trigger_sync_now_passes_owner_token_to_dispatch(monkeypatch):
    calls = []

    class FakeDispatcher:
        def enqueue_sync(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(id="task-1")

    monkeypatch.setattr(scheduler_service, "get_task_dispatcher", lambda: FakeDispatcher())
    monkeypatch.setattr(scheduler_service, "register_sync_task_async", AsyncMock())
    valkey = FakeValkey()
    _patch_valkey(monkeypatch, valkey)

    sync = SimpleNamespace(
        id=7,
        source_url="https://music.youtube.com/playlist?list=PLabc",
        source="youtube_music",
        target_ids=["Plex"],
        target_playlist_name="Mix",
        user_id="user-1",
    )
    result = await scheduler_service.SchedulerService.trigger_sync_now(sync)
    assert result is not None
    assert calls and calls[0]["schedule_id"] == 7
    assert calls[0]["dispatch_token"]
    # The owner is forwarded so the worker can attribute its audit events.
    assert calls[0]["user_id"] == "user-1"
    # One target => one upfront-counted slot from acquire.
    assert valkey.store["ampy3:dispatch_counter:7"] == f"{calls[0]['dispatch_token']}:1"
    # The task→sync mapping is written before the client can poll for it.
    scheduler_service.register_sync_task_async.assert_awaited_once_with(7, "task-1")


def test_dispatch_sync_task_forwards_the_full_kwarg_set(monkeypatch):
    captured = {}

    class FakeDispatcher:
        def enqueue_sync(self, **kwargs):
            captured.update(kwargs)
            return object()

    monkeypatch.setattr(scheduler_service, "get_task_dispatcher", lambda: FakeDispatcher())

    scheduler_service.dispatch_sync_task(
        playlist_url="https://www.deezer.com/playlist/1",
        source="deezer",
        target_ids=["Plex"],
        target_playlist_name="Mix",
        user_id="user-1",
        schedule_id=5,
        sync_id=9,
        execution_id="exec-1",
        dispatch_token="token-1",
    )

    # Every dispatch path shares this call, so the kwarg set is the contract.
    assert captured == {
        "playlist_url": "https://www.deezer.com/playlist/1",
        "source": "deezer",
        "target_ids": ["Plex"],
        "schedule_id": 5,
        "target_playlist_name": "Mix",
        "dispatch_token": "token-1",
        "execution_id": "exec-1",
        "user_id": "user-1",
        "sync_id": 9,
    }


async def test_api_trigger_refuses_when_a_run_is_in_flight(monkeypatch):
    from src.app.services import sync_service as sync_service_module

    monkeypatch.setattr(
        sync_service_module,
        "list_sync_targets",
        AsyncMock(return_value=[{"id": "Plex"}]),
    )
    # The lock is taken (asynchronously) only after the idempotency and
    # ownership checks, so the test supplies the rows those checks read:
    # no existing execution, then the owned schedule.
    monkeypatch.setattr(
        scheduler_service,
        "acquire_dispatch_lock_async",
        AsyncMock(return_value=None),
    )

    class _Result:
        def __init__(self, row):
            self._row = row

        def scalar_one_or_none(self):
            return self._row

    class _Session:
        def __init__(self):
            self._results = [_Result(None), _Result(SimpleNamespace(id=5, execution_id=None))]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            return self._results.pop(0)

        async def commit(self):
            pass

        async def rollback(self):
            pass

    monkeypatch.setattr(sync_service_module, "AsyncSessionLocal", lambda: _Session())

    body = SimpleNamespace(
        schedule_id=5,
        source="deezer",
        playlist_url="https://www.deezer.com/playlist/1",
        target_id="Plex",
        target_playlist_name="Mix",
        execution_id=None,
    )

    with pytest.raises(SyncConflictError):
        await sync_service_module.SyncService().trigger_sync(body, "user-1")


def test_dispatch_lock_failure_records_failed_runs_without_an_event_loop(monkeypatch):
    """The failure path must not call asyncio.run from the dispatch thread."""
    recorded = []

    monkeypatch.setattr(scheduler_service, "acquire_dispatch_lock", lambda *a, **k: None)
    monkeypatch.setattr(
        scheduler_service,
        "_create_failed_run_sync",
        lambda *args: recorded.append(args),
    )

    scheduler_service._dispatch_targets(
        sync_id=21,
        source_url="https://www.deezer.com/playlist/1",
        source="deezer",
        target_ids=["Plex", "Jellyfin"],
        target_playlist_name="Mix",
        user_id="user-1",
    )

    assert len(recorded) == 1
    sync_id, target_ids, _execution_id, message = recorded[0]
    assert sync_id == 21
    assert target_ids == ["Plex", "Jellyfin"]
    assert "lock" in message


def test_dispatch_targets_releases_lock_when_broker_refuses(monkeypatch):
    """A failed enqueue must not leak the acquired dispatch lock."""
    released = []
    monkeypatch.setattr(scheduler_service, "acquire_dispatch_lock", lambda *a, **k: "token-1")
    monkeypatch.setattr(
        scheduler_service, "release_dispatch_lock", lambda sid, tok: released.append((sid, tok))
    )

    def boom(**kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr(scheduler_service, "dispatch_sync_task", boom)

    with pytest.raises(RuntimeError, match="broker down"):
        scheduler_service._dispatch_targets(
            sync_id=21,
            source_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex"],
            target_playlist_name="Mix",
            user_id="user-1",
        )
    assert released == [(21, "token-1")]


def test_dispatch_targets_register_failure_after_broker_accept_keeps_lock(monkeypatch, caplog):
    """Broker accepted the task: a register failure must not release the lock.

    The enqueued run owns the lock from broker-accept onward; releasing it
    here would lose the counter the child's terminal decrement targets and
    let the next tick dispatch an overlapping run.
    """
    import logging

    released = []
    monkeypatch.setattr(scheduler_service, "acquire_dispatch_lock", lambda *a, **k: "token-1")
    monkeypatch.setattr(
        scheduler_service, "release_dispatch_lock", lambda sid, tok: released.append((sid, tok))
    )
    monkeypatch.setattr(
        scheduler_service,
        "dispatch_sync_task",
        lambda **kwargs: SimpleNamespace(id="task-accepted"),
    )

    def register_boom(sync_id, task_id):
        raise RuntimeError("valkey down")

    monkeypatch.setattr(scheduler_service, "register_sync_task", register_boom)

    with caplog.at_level(logging.ERROR):
        # Must not raise: dispatch succeeded; registration is best-effort
        # (the worker re-registers when it picks the task up).
        scheduler_service._dispatch_targets(
            sync_id=21,
            source_url="https://www.deezer.com/playlist/1",
            source="deezer",
            target_ids=["Plex"],
            target_playlist_name="Mix",
            user_id="user-1",
        )
    assert released == []
    assert "task-accepted" in caplog.text


async def test_trigger_sync_now_releases_lock_when_broker_refuses(monkeypatch):
    released = []
    monkeypatch.setattr(
        scheduler_service, "acquire_dispatch_lock_async", AsyncMock(return_value="token-1")
    )

    async def fake_release(schedule_id, token):
        released.append((schedule_id, token))

    monkeypatch.setattr(scheduler_service, "release_dispatch_lock_async", fake_release)

    def boom(**kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr(scheduler_service, "dispatch_sync_task", boom)

    sync = SimpleNamespace(
        id=7,
        source_url="https://music.youtube.com/playlist?list=PLabc",
        source="youtube_music",
        target_ids=["Plex"],
        target_playlist_name="Mix",
        user_id="user-1",
    )
    with pytest.raises(RuntimeError, match="broker down"):
        await scheduler_service.SchedulerService.trigger_sync_now(sync)
    assert released == [(7, "token-1")]


def test_postrun_parent_releases_when_never_spawned(monkeypatch):
    released = []

    def fake_release(schedule_id, token):
        released.append((schedule_id, token))

    def fake_child_release(schedule_id, token):
        raise AssertionError("child release must not fire for the parent")

    monkeypatch.setattr(scheduler_service, "release_dispatch_lock", fake_release)
    monkeypatch.setattr(scheduler_service, "_child_finished_dispatch_lock", fake_child_release)

    sender = SimpleNamespace()
    kwargs = {"schedule_id": 7, "dispatch_token": "token-1", "target_ids": ["Plex"]}
    monkeypatch.setitem(
        worker_tasks._dispatch_outcomes, "", worker_tasks.SyncDispatchOutcome(spawned_targets=False)
    )

    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="SUCCESS")
    assert released == [(7, "token-1")]

    # A retry keeps the lock held until the final attempt completes.
    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="RETRY")
    assert released == [(7, "token-1")]


def test_postrun_parent_keeps_lock_when_children_spawned(monkeypatch):
    def fake_release(schedule_id, token):
        raise AssertionError("parent released despite spawning children")

    def fake_child_release(schedule_id, token):
        raise AssertionError("child release must not fire for the parent")

    monkeypatch.setattr(scheduler_service, "release_dispatch_lock", fake_release)
    monkeypatch.setattr(scheduler_service, "_child_finished_dispatch_lock", fake_child_release)

    sender = SimpleNamespace()
    kwargs = {"schedule_id": 7, "dispatch_token": "token-1", "target_ids": ["Plex"]}
    monkeypatch.setitem(
        worker_tasks._dispatch_outcomes, "", worker_tasks.SyncDispatchOutcome(spawned_targets=True)
    )

    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="SUCCESS")


def test_postrun_retry_clears_outcome_without_releasing(monkeypatch):
    released = []
    monkeypatch.setattr(
        scheduler_service, "release_dispatch_lock", lambda sid, tok: released.append((sid, tok))
    )
    sender = SimpleNamespace()
    monkeypatch.setitem(
        worker_tasks._dispatch_outcomes, "", worker_tasks.SyncDispatchOutcome(spawned_targets=True)
    )
    kwargs = {"schedule_id": 7, "dispatch_token": "token-1", "target_ids": ["Plex"]}

    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="RETRY")

    # The retry keeps the lock but must not leave this attempt's outcome behind.
    assert released == []
    assert "" not in worker_tasks._dispatch_outcomes


def test_postrun_parent_db_backstop_keeps_lock_under_dispatched_child(monkeypatch):
    """spawned_targets=False on a retry exit still must not release the lock.

    The sender flag is per-attempt state (reset on task entry); the DB
    re-derivation in the postrun is the backstop for exits that never got
    to set it from an earlier attempt's dispatch.
    """
    from src.app.worker import pipeline as pipeline_module

    released = []
    monkeypatch.setattr(
        scheduler_service, "release_dispatch_lock", lambda sid, tok: released.append((sid, tok))
    )

    def fail_child_release(sid, tok):
        raise AssertionError("child release must not fire")

    monkeypatch.setattr(scheduler_service, "_child_finished_dispatch_lock", fail_child_release)

    sender = SimpleNamespace()
    monkeypatch.setitem(
        worker_tasks._dispatch_outcomes, "", worker_tasks.SyncDispatchOutcome(spawned_targets=False)
    )
    kwargs = {
        "schedule_id": 7,
        "dispatch_token": "token-1",
        "target_ids": ["Plex"],
        "sync_id": 55,
        "execution_id": "exec-1",
    }

    monkeypatch.setattr(pipeline_module, "has_dispatched_child", lambda *a, **k: True)
    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="FAILURE")
    assert released == []

    monkeypatch.setattr(pipeline_module, "has_dispatched_child", lambda *a, **k: False)
    worker_tasks._release_dispatch_lock_on_postrun(sender=sender, kwargs=kwargs, state="FAILURE")
    assert released == [(7, "token-1")]


def test_postrun_child_releases_via_counter(monkeypatch):
    def fake_release(schedule_id, token):
        raise AssertionError("parent release must not fire for a child")

    calls = []

    def fake_child_release(schedule_id, token):
        calls.append((schedule_id, token))

    monkeypatch.setattr(scheduler_service, "release_dispatch_lock", fake_release)
    monkeypatch.setattr(scheduler_service, "_child_finished_dispatch_lock", fake_child_release)

    kwargs = {"schedule_id": 7, "dispatch_token": "token-1", "target_id": "Plex"}

    worker_tasks._release_dispatch_lock_on_postrun(sender=None, kwargs=kwargs, state="SUCCESS")
    assert calls == [(7, "token-1")]

    # A retrying child keeps the lock held.
    worker_tasks._release_dispatch_lock_on_postrun(sender=None, kwargs=kwargs, state="RETRY")
    assert calls == [(7, "token-1")]


def test_postrun_noops_without_token(monkeypatch):
    def fake_release(schedule_id, token):
        raise AssertionError("must not release")

    def fake_child_release(schedule_id, token):
        raise AssertionError("must not release")

    monkeypatch.setattr(scheduler_service, "release_dispatch_lock", fake_release)
    monkeypatch.setattr(scheduler_service, "_child_finished_dispatch_lock", fake_child_release)

    worker_tasks._release_dispatch_lock_on_postrun(sender=None, kwargs={}, state="FAILURE")
    worker_tasks._release_dispatch_lock_on_postrun(
        sender=None, kwargs={"schedule_id": 7}, state="SUCCESS"
    )
