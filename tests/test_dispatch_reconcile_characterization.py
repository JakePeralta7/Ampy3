# ruff: noqa: E501
"""Characterization snapshots for ReconcileEngine behavior (AMP-22).

Each test drives the engine through a scripted fake Dispatch transport and pins
the complete observable outcome - report counters and events plus task and
pointer fields - as one snapshot. The snapshots were recorded against the
engine before the collaborator extraction, so any silent behavior change in the
refactor fails here even when the narrower behavior tests still pass.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from dispatch_client.testing import FakeTransport, make_response

from src.app.core.integrations.dispatch.grouping import compute_track_key
from src.app.core.integrations.dispatch.reconcile import (
    ArtistTaskRecord,
    PointerState,
    ReconcileReport,
    TaskState,
    TrackPointerRecord,
)
from tests.test_dispatch_reconcile import (
    _active_answer,
    _detail_response,
    _entry,
    _expected_document,
    _items_response,
    _make_engine,
    _pointer,
    _request_json,
    _statuses_response,
    _task_response,
    _user_json,
)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _enum(value: object) -> str | None:
    return str(value) if value is not None else None


def _snapshot(
    report: ReconcileReport,
    tasks: list[ArtistTaskRecord],
    pointers: list[TrackPointerRecord],
) -> dict[str, object]:
    """Whole-run outcome: every non-default report field plus record state."""
    report_fields = asdict(report)
    return {
        "report": {
            key: value for key, value in report_fields.items() if value not in (0, [], None)
        },
        "tasks": [
            {
                "artist": task.artist_key,
                "episode": task.episode,
                "state": _enum(task.state),
                "dispatch_task_id": task.dispatch_task_id,
                "last_status": [task.last_status_id, task.last_status_category],
                "version": task.last_task_version,
                "content_hash": task.content_hash,
                "listed_count": task.listed_count,
                "attempts": task.attempts,
                "terminal_at": task.terminal_at,
                "updated_at": task.updated_at,
            }
            for task in tasks
        ],
        "pointers": [
            {
                "track": pointer.track_key,
                "state": _enum(pointer.state),
                "runs": pointer.unmatched_run_count,
                "parent": pointer.parent_artist_task_id,
                "subtask": pointer.dispatch_subtask_id,
                "subtask_state": _enum(pointer.subtask_state),
                "reason": pointer.subtask_decision_reason,
                "subtask_status": pointer.subtask_status_id,
                "subtask_hash": pointer.subtask_content_hash,
                "subtask_version": pointer.subtask_last_version,
            }
            for pointer in pointers
        ],
    }


def _track_key(entry: object) -> str:
    return compute_track_key(
        source=entry.source,
        item_id=entry.item_id,
        title=entry.title,
        artist=entry.artist,
        album=entry.album,
        duration_ms=entry.duration_ms,
    )


CREATE_THEN_REPEAT = {
    "first": {
        "report": {
            "artists_scanned": 1,
            "created": 1,
            "artist_writes": 1,
            "events": [
                {
                    "event": "task_created",
                    "artist_key": "ampy3-artist:v1:22e50db50e494af909fb0665d515e7411be42b055d7fa9d43f8bc2f78fb77383",
                    "task_id": 101,
                    "episode": 1,
                }
            ],
        },
        "tasks": [
            {
                "artist": "ampy3-artist:v1:22e50db50e494af909fb0665d515e7411be42b055d7fa9d43f8bc2f78fb77383",
                "episode": 1,
                "state": "active",
                "dispatch_task_id": 101,
                "last_status": [1, "todo"],
                "version": 1,
                "content_hash": "9e4ad1f442c0283cfe946ac62b76de92aeda479a7b18c990e149f97285897dcb",
                "listed_count": 2,
                "attempts": 0,
                "terminal_at": None,
                "updated_at": NOW,
            }
        ],
        "pointers": [
            {
                "track": "ampy3-track:v1:c19f17a452e04a0c98fb4197443da1ce7d3a8017403f88b77a272a3d54c1e79d",
                "state": "unmatched",
                "runs": 1,
                "parent": None,
                "subtask": None,
                "subtask_state": None,
                "reason": "mode_off",
                "subtask_status": None,
                "subtask_hash": None,
                "subtask_version": None,
            },
            {
                "track": "ampy3-track:v1:2660eb6e48bfe69ce7d9916644eb50767ef0385afe9ecf491d55258e6a94efed",
                "state": "unmatched",
                "runs": 1,
                "parent": None,
                "subtask": None,
                "subtask_state": None,
                "reason": "mode_off",
                "subtask_status": None,
                "subtask_hash": None,
                "subtask_version": None,
            },
        ],
    },
    "second": {
        "report": {"artists_scanned": 1, "unchanged": 1},
        "tasks": [
            {
                "artist": "ampy3-artist:v1:22e50db50e494af909fb0665d515e7411be42b055d7fa9d43f8bc2f78fb77383",
                "episode": 1,
                "state": "active",
                "dispatch_task_id": 101,
                "last_status": [1, "todo"],
                "version": 1,
                "content_hash": "9e4ad1f442c0283cfe946ac62b76de92aeda479a7b18c990e149f97285897dcb",
                "listed_count": 2,
                "attempts": 0,
                "terminal_at": None,
                "updated_at": NOW,
            }
        ],
        "pointers": [
            {
                "track": "ampy3-track:v1:c19f17a452e04a0c98fb4197443da1ce7d3a8017403f88b77a272a3d54c1e79d",
                "state": "unmatched",
                "runs": 2,
                "parent": None,
                "subtask": None,
                "subtask_state": None,
                "reason": "mode_off",
                "subtask_status": None,
                "subtask_hash": None,
                "subtask_version": None,
            },
            {
                "track": "ampy3-track:v1:2660eb6e48bfe69ce7d9916644eb50767ef0385afe9ecf491d55258e6a94efed",
                "state": "unmatched",
                "runs": 2,
                "parent": None,
                "subtask": None,
                "subtask_state": None,
                "reason": "mode_off",
                "subtask_status": None,
                "subtask_hash": None,
                "subtask_version": None,
            },
        ],
    },
}

UPDATE_EXISTING = {
    "report": {
        "artists_scanned": 1,
        "updated": 1,
        "artist_writes": 1,
        "events": [
            {
                "event": "task_updated",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
                "task_id": 101,
            }
        ],
    },
    "tasks": [
        {
            "artist": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            "episode": 1,
            "state": "active",
            "dispatch_task_id": 101,
            "last_status": [1, "todo"],
            "version": 3,
            "content_hash": "9e4ad1f442c0283cfe946ac62b76de92aeda479a7b18c990e149f97285897dcb",
            "listed_count": 2,
            "attempts": 0,
            "terminal_at": None,
            "updated_at": None,
        }
    ],
    "pointers": [
        {
            "track": "ampy3-track:v1:alpha",
            "state": "source_removed",
            "runs": 0,
            "parent": 1,
            "subtask": None,
            "subtask_state": None,
            "reason": None,
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        },
        {
            "track": "ampy3-track:v1:9e2d99cf40f74b5f3437135e174cdbcddc406dc34c99b7c646e9b51eb5dcf480",
            "state": "unmatched",
            "runs": 1,
            "parent": 1,
            "subtask": None,
            "subtask_state": None,
            "reason": "mode_off",
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        },
        {
            "track": "ampy3-track:v1:9de21b2c02cc61a1dd7bca35db38f98c7fdfc93aba0c9376fd93e771157adb7e",
            "state": "unmatched",
            "runs": 1,
            "parent": 1,
            "subtask": None,
            "subtask_state": None,
            "reason": "mode_off",
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        },
    ],
}

RESOLVE_PARENT = {
    "report": {
        "artists_scanned": 1,
        "resolved": 1,
        "artist_writes": 1,
        "events": [
            {
                "event": "task_resolved",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
                "status_id": 5,
            }
        ],
    },
    "tasks": [
        {
            "artist": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            "episode": 1,
            "state": "resolved",
            "dispatch_task_id": 101,
            "last_status": [5, "done"],
            "version": 4,
            "content_hash": None,
            "listed_count": 0,
            "attempts": 0,
            "terminal_at": NOW,
            "updated_at": NOW,
        }
    ],
    "pointers": [
        {
            "track": "ampy3-track:v1:1",
            "state": "source_removed",
            "runs": 0,
            "parent": 1,
            "subtask": None,
            "subtask_state": None,
            "reason": None,
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        }
    ],
}

EXTERNAL_CLOSE = {
    "report": {
        "artists_scanned": 1,
        "closed_externally": 1,
        "events": [
            {
                "event": "task_closed_externally",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            }
        ],
    },
    "tasks": [
        {
            "artist": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            "episode": 1,
            "state": "closed_externally",
            "dispatch_task_id": 101,
            "last_status": [1, "todo"],
            "version": 1,
            "content_hash": None,
            "listed_count": 1,
            "attempts": 0,
            "terminal_at": NOW,
            "updated_at": NOW,
        }
    ],
    "pointers": [
        {
            "track": "ampy3-track:v1:3f71179361bf1b8744165a97dd26e3b36820dba1fa36391bf248324e3e4971f1",
            "state": "suppressed",
            "runs": 2,
            "parent": 1,
            "subtask": None,
            "subtask_state": None,
            "reason": None,
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        }
    ],
}

SUBTASK_ALWAYS_CREATE = {
    "report": {
        "artists_scanned": 1,
        "created": 1,
        "subtasks_created": 1,
        "artist_writes": 1,
        "subtask_writes": 1,
        "events": [
            {
                "event": "task_created",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
                "task_id": 710,
                "episode": 1,
            },
            {
                "event": "subtask_created",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
                "subtask_id": 711,
            },
        ],
    },
    "tasks": [
        {
            "artist": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            "episode": 1,
            "state": "active",
            "dispatch_task_id": 710,
            "last_status": [1, "todo"],
            "version": 1,
            "content_hash": "cd9de41717aa22f67d44debe6ca3700211f4eb13a28c6e5ddf38b510663dd96d",
            "listed_count": 1,
            "attempts": 0,
            "terminal_at": None,
            "updated_at": NOW,
        }
    ],
    "pointers": [
        {
            "track": "ampy3-track:v1:2e4606038ca3d392950ea168a8166316c0fab896517c928eb5f97c8e9774c7d6",
            "state": "unmatched",
            "runs": 1,
            "parent": None,
            "subtask": 711,
            "subtask_state": "active",
            "reason": None,
            "subtask_status": 1,
            "subtask_hash": "3b71be8d478d4d335275d8c53fb7263da210edd45c98ce20ce18d6990b1a258e",
            "subtask_version": 1,
        }
    ],
}

COOLDOWN_FLAPPING = {
    "report": {
        "artists_scanned": 1,
        "flapping": 1,
        "events": [
            {
                "event": "episode_cooldown",
                "artist_key": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            }
        ],
    },
    "tasks": [
        {
            "artist": "ampy3-artist:v1:564548455aa50c292f5cd3793b848c4b15d3807b2f0e9bfc3f35384cb02cacbe",
            "episode": 1,
            "state": "resolved",
            "dispatch_task_id": 101,
            "last_status": [5, "done"],
            "version": 1,
            "content_hash": None,
            "listed_count": 1,
            "attempts": 0,
            "terminal_at": NOW - timedelta(days=2),
            "updated_at": NOW - timedelta(days=2),
        }
    ],
    "pointers": [
        {
            "track": "ampy3-track:v1:3f71179361bf1b8744165a97dd26e3b36820dba1fa36391bf248324e3e4971f1",
            "state": "flapping",
            "runs": 1,
            "parent": None,
            "subtask": None,
            "subtask_state": None,
            "reason": None,
            "subtask_status": None,
            "subtask_hash": None,
            "subtask_version": None,
        }
    ],
}


def test_create_then_repeat_snapshot() -> None:
    entries = [
        _entry(track_id=1, item_id="a1", title="Alpha", artist="Artist One"),
        _entry(track_id=2, item_id="a2", title="Beta", artist="Artist One"),
    ]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(
                task_id=101, title="Add Artist One to library", version=1, category="todo"
            ),
        ]
    )
    engine = _make_engine(transport)
    tasks: list[ArtistTaskRecord] = []
    pointers: list[TrackPointerRecord] = []
    first = _snapshot(
        engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers), tasks, pointers
    )
    body = _request_json(next(req for req in transport.requests if req.method == "POST"))
    transport.queue(
        _detail_response(
            task_id=101,
            title=body["title"],
            description_json=body["description_json"],
            custom_fields=body["custom_fields"],
            version=1,
            category="todo",
            subtasks=[],
        )
    )
    second = _snapshot(
        engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers), tasks, pointers
    )
    assert {"first": first, "second": second} == CREATE_THEN_REPEAT


def test_update_existing_snapshot() -> None:
    alpha = _entry(track_id=1, item_id="alpha", title="Alpha")
    beta = _entry(track_id=2, item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:alpha")]
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=2),
            _task_response(version=3),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=pointers)
    assert _snapshot(report, [task], pointers) == UPDATE_EXISTING


def test_resolve_parent_snapshot() -> None:
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:1", state=PointerState.MATCHED)]
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=3),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=4),
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=pointers)
    assert _snapshot(report, [task], pointers) == RESOLVE_PARENT


def test_external_close_snapshot() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    task = _active_answer()
    pointers = [_pointer(track_key=_track_key(entries[0]))]
    transport = FakeTransport(
        [_detail_response(task_id=101, status_id=5, category="done", version=2)]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=pointers)
    assert _snapshot(report, [task], pointers) == EXTERNAL_CLOSE


def test_subtask_always_create_snapshot() -> None:
    entries = [_entry(track_id=1, item_id="a", title="Alpha")]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=710, version=1),
            _items_response([]),
            _task_response(task_id=711, parent_task_id=710, version=1),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    tasks: list[ArtistTaskRecord] = []
    pointers: list[TrackPointerRecord] = []
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert _snapshot(report, tasks, pointers) == SUBTASK_ALWAYS_CREATE


def test_cooldown_flapping_snapshot() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    terminal = _active_answer(
        state=TaskState.RESOLVED,
        terminal_at=NOW - timedelta(days=2),
        updated_at=NOW - timedelta(days=2),
        last_status_id=5,
        last_status_category="done",
    )
    pointer = _pointer(
        track_key=_track_key(entries[0]),
        state=PointerState.MATCHED,
        parent_artist_task_id=None,
        unmatched_run_count=0,
    )
    transport = FakeTransport([])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[terminal], pointers=[pointer])
    assert _snapshot(report, [terminal], [pointer]) == COOLDOWN_FLAPPING
