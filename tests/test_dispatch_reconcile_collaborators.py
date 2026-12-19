"""Unit tests for the collaborators extracted from ReconcileEngine (AMP-22).

Each collaborator is exercised directly with a frozen ReconcileContext and a
fake Dispatch client, independent of the full engine run.
"""

from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError
from datetime import timedelta

import pytest
from dispatch_client.testing import FakeTransport, make_response

from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
from src.app.core.integrations.dispatch.grouping import group_unmatched_tracks
from src.app.core.integrations.dispatch.reconcile import (
    RECONCILE_ENGINE_LINE_BUDGET,
    ArtistTaskReconciler,
    OwnerResolver,
    PointerBookkeeping,
    PointerState,
    ReconcileContext,
    ReconcileEngine,
    ReconcileReport,
    ReconcileTrigger,
    ResolveCoordinator,
    SubtaskReconciler,
    SubtaskState,
    TaskState,
    TrackPointerRecord,
)
from src.app.core.integrations.dispatch.subtasks import REASON_OPERATOR_OWNED
from tests.test_dispatch_reconcile import (
    APP_URL,
    BASE_URL,
    CONNECTION_ID,
    NOW,
    PROJECT_ID,
    USER_ID,
    _active_answer,
    _entry,
    _error,
    _make_client,
    _make_engine,
    _pointer,
    _statuses_response,
    _user_json,
)


def _context(
    *,
    pointers: list[TrackPointerRecord] | None = None,
    **overrides: object,
) -> ReconcileContext:
    pointer_list = [] if pointers is None else pointers
    values: dict[str, object] = {
        "now": NOW,
        "trigger": ReconcileTrigger.COMPLETED_RUN,
        "connection_id": CONNECTION_ID,
        "config": DispatchConnectionConfig(base_url=BASE_URL, project_id=PROJECT_ID),
        "target_id": "Plex",
        "target_display": "Plex",
        "app_url": APP_URL,
        "project_connection_count": 1,
        "cooldown": timedelta(days=7),
        "report": ReconcileReport(),
        "tasks": [],
        "pointers": pointer_list,
        "connection_pointers": list(pointer_list),
    }
    values.update(overrides)
    return ReconcileContext(**values)  # type: ignore[arg-type]


def _collaborators(
    context: ReconcileContext, *responses: object
) -> tuple[ArtistTaskReconciler, FakeTransport]:
    client, transport = _make_client(*responses)
    bookkeeping = PointerBookkeeping(context, client=client)
    resolve = ResolveCoordinator(context, client=client, bookkeeping=bookkeeping)
    owner = OwnerResolver(client)
    subtasks = SubtaskReconciler(context, client=client, bookkeeping=bookkeeping, owner=owner)
    artist = ArtistTaskReconciler(
        context,
        client=client,
        bookkeeping=bookkeeping,
        resolve=resolve,
        subtasks=subtasks,
        owner=owner,
    )
    return artist, transport


def test_reconcile_context_is_frozen_and_slotted() -> None:
    context = _context()
    with pytest.raises(FrozenInstanceError):
        context.now = NOW  # type: ignore[misc]
    assert not hasattr(context, "__dict__")


def test_pointer_bookkeeping_prepare_marks_and_groups_tracks() -> None:
    entries = [
        _entry(track_id=1, item_id="a", title="Alpha"),
        _entry(track_id=2, item_id="b", title="Beta"),
    ]
    pointers: list[TrackPointerRecord] = []
    context = _context(pointers=pointers)
    client, transport = _make_client()
    bookkeeping = PointerBookkeeping(context, client=client)

    bookkeeping.begin_run()
    groups = bookkeeping.prepare(entries)

    assert len(pointers) == 2
    assert [pointer.unmatched_run_count for pointer in pointers] == [1, 1]
    assert [pointer.state for pointer in pointers] == [PointerState.UNMATCHED] * 2
    artist_key = pointers[0].artist_key
    assert set(groups) == {artist_key}
    assert len(groups[artist_key].tracks) == 2
    assert transport.requests == []

    # A second run counts again; suppressed pointers are retention memory and
    # drop out of the listed group without refreshing their metadata.
    pointers[1].state = PointerState.SUPPRESSED
    groups = bookkeeping.prepare(entries)
    assert pointers[0].unmatched_run_count == 2
    assert pointers[1].unmatched_run_count == 1
    assert len(groups[artist_key].tracks) == 1


def test_pointer_bookkeeping_suppression_skips_same_delivery_pointers() -> None:
    task = _active_answer()
    prior = _pointer(track_key="ampy3-track:v1:prior")
    fresh = _pointer(track_key="ampy3-track:v1:fresh", parent_artist_task_id=None)
    pointers = [prior, fresh]
    context = _context(pointers=pointers)
    client, _ = _make_client()
    bookkeeping = PointerBookkeeping(context, client=client)

    bookkeeping.begin_run()
    bookkeeping._suppress_task_pointers(task, pointers)

    assert prior.state == PointerState.SUPPRESSED
    assert fresh.state == PointerState.UNMATCHED
    assert fresh.parent_artist_task_id is None


def test_subtask_reconciler_marks_missing_subtask_operator_owned() -> None:
    entries = [_entry(item_id="a", title="Alpha")]
    track = group_unmatched_tracks(entries).artists[0].tracks[0]
    pointer = _pointer(
        track_key=track.track_key,
        dispatch_subtask_id=77,
        subtask_state="active",
    )
    context = _context(pointers=[pointer])
    client, transport = _make_client()
    bookkeeping = PointerBookkeeping(context, client=client)
    owner = OwnerResolver(client)
    subtasks = SubtaskReconciler(context, client=client, bookkeeping=bookkeeping, owner=owner)
    task = _active_answer()

    subtasks._update_existing_subtask(
        task=task,
        track=track,
        track_pointers=[pointer],
        representative=pointer,
        report=context.report,
        budget=None,
        now=NOW,
    )

    assert pointer.subtask_state == SubtaskState.OPERATOR_OWNED
    assert pointer.subtask_decision_reason == REASON_OPERATOR_OWNED
    assert context.report.subtasks_operator_owned == 1
    assert transport.requests == []


def test_resolve_coordinator_caches_status_lookup() -> None:
    client, transport = _make_client(_statuses_response((1, "todo", "Todo"), (5, "done", "Done")))
    context = _context()
    bookkeeping = PointerBookkeeping(context, client=client)
    resolve = ResolveCoordinator(context, client=client, bookkeeping=bookkeeping)

    first = resolve._get_resolve_target()
    second = resolve._get_resolve_target()

    assert first == second
    assert first.available
    assert first.status_id == 5
    assert len(transport.requests) == 1


def test_owner_resolver_caches_user_lookup() -> None:
    client, transport = _make_client(make_response(200, _user_json()))
    owner = OwnerResolver(client)
    assert owner.get() == USER_ID
    assert owner.get() == USER_ID
    assert len(transport.requests) == 1

    cached_client, cached_transport = _make_client()
    assert OwnerResolver(cached_client, owner_user_id=99).get() == 99
    assert cached_transport.requests == []


def test_artist_reconciler_marks_pointers_operator_owned_without_calls() -> None:
    entries = [_entry(item_id="a", title="Alpha")]
    group = group_unmatched_tracks(entries).artists[0]
    pointer = _pointer(track_key=group.tracks[0].track_key)
    context = _context(pointers=[pointer])
    artist, transport = _collaborators(context)
    task = _active_answer(state=TaskState.OPERATOR_OWNED)

    artist.reconcile_artist(group.artist_key, group, [task])

    assert context.report.skipped_operator_owned == 1
    assert pointer.state == PointerState.OPERATOR_OWNED
    assert transport.requests == []


def test_artist_reconciler_marks_live_task_failed_on_client_error() -> None:
    task = _active_answer()
    context = _context()
    artist, _ = _collaborators(context, _error(500, "server_error", "boom"))

    artist.reconcile_artist(task.artist_key, None, [task])

    assert task.state == TaskState.FAILED
    assert task.attempts == 1
    assert context.report.failed == 1
    assert context.report.connection_error_code == "server_error"


def test_engine_keeps_no_per_run_state() -> None:
    engine = _make_engine(FakeTransport([]))
    engine.reconcile(tracks=[], tasks=[], pointers=[])
    for name in ("_subtask_map", "_resolve_target_cache", "_created_pointer_ids"):
        assert not hasattr(engine, name)


def test_reconcile_engine_stays_within_size_budget() -> None:
    source = inspect.getsource(ReconcileEngine)
    assert len(source.splitlines()) <= RECONCILE_ENGINE_LINE_BUDGET
