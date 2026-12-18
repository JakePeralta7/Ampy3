"""Reconcile state machine against a scripted fake Dispatch transport."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from dispatch_client import DispatchClient, RetryPolicy, TransportError
from dispatch_client.testing import FakeTransport, make_response
from pydantic import SecretStr

from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
from src.app.core.integrations.dispatch.grouping import (
    TrackEntry,
    group_unmatched_tracks,
    make_artist_key,
)
from src.app.core.integrations.dispatch.managed_block import (
    BEGIN_MARKER,
    END_MARKER,
    build_initial_description,
    build_managed_content,
    description_hash,
    document_node,
    inline_text,
    paragraph_node,
)
from src.app.core.integrations.dispatch.reconcile import (
    RESERVED_TRACK_METADATA_KEYS,
    RESOLVE_UNAVAILABLE_PROMPT,
    ArtistTaskRecord,
    PointerState,
    ReconcileEngine,
    ReconcileTrigger,
    SubtaskState,
    TaskState,
    TrackPointerRecord,
    WriteBudget,
    attach_pointers_to_task,
    select_resolve_status,
)
from src.app.core.integrations.dispatch.subtasks import (
    REASON_BELOW_PERSISTENCE,
    REASON_CAP_REACHED,
    REASON_EXISTS,
    REASON_MODE_OFF,
    REASON_OPERATOR_OWNED,
    build_subtask_description,
    subtask_content_hash,
)

# Public IP literal keeps fake-transport tests offline under the URL guard.
BASE_URL = "https://93.184.216.34"
APP_URL = "https://ampy3.example"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TS = "2026-12-18T12:00:00Z"
USER_ID = 7
PROJECT_ID = 11
CONNECTION_ID = 5
TOKEN = SecretStr("secret-token-value")


# ── Wire fixtures ───────────────────────────────────────────────


def _user_json(user_id: int = USER_ID) -> dict[str, Any]:
    return {
        "id": user_id,
        "username": "bot",
        "email": None,
        "display_name": "Bot",
        "is_instance_admin": False,
        "is_disabled": False,
        "has_password": False,
        "last_login_at": None,
        "created_at": TS,
        "updated_at": TS,
    }


def _status_summary(status_id: int, category: str, name: str) -> dict[str, Any]:
    return {
        "id": status_id,
        "name": name,
        "color": None,
        "position_key": "a",
        "category": category,
        "wip_limit": None,
        "is_default": False,
    }


def _status_json(status_id: int, category: str, name: str) -> dict[str, Any]:
    return {
        "id": status_id,
        "project_id": PROJECT_ID,
        "name": name,
        "color": None,
        "position_key": "a",
        "category": category,
        "wip_limit": None,
        "is_default": False,
        "created_at": TS,
        "updated_at": TS,
    }


def _statuses_response(*statuses: tuple[int, str, str]) -> Any:
    return make_response(200, {"items": [_status_json(*status) for status in statuses]})


def _task_json(
    *,
    task_id: int = 101,
    title: str = "Add Example Artist to library",
    status_id: int = 1,
    category: str = "todo",
    version: int = 1,
    description_json: dict[str, Any] | None = None,
    custom_fields: dict[str, Any] | None = None,
    parent_task_id: int | None = None,
    creator_id: int = USER_ID,
    subtasks: list[dict[str, Any]] | None = None,
    detail: bool = False,
    created_at: str = TS,
) -> dict[str, Any]:
    status_name = {"todo": "Todo", "in_progress": "Doing", "done": "Done"}.get(category, "Todo")
    payload: dict[str, Any] = {
        "id": task_id,
        "key": f"AMP-{task_id}",
        "task_number": task_id,
        "project_id": PROJECT_ID,
        "workspace_id": 1,
        "board_id": None,
        "parent_task_id": parent_task_id,
        "title": title,
        "description_json": description_json,
        "description_text": "",
        "priority": "none",
        "status": _status_summary(status_id, category, status_name),
        "status_id": status_id,
        "assignee": None,
        "assignee_id": None,
        "creator_id": creator_id,
        "due_date": None,
        "start_date": None,
        "estimate": None,
        "completed_at": None,
        "position_key": "a",
        "version": version,
        "custom_fields": custom_fields,
        "subtask_total": len(subtasks or []),
        "subtask_done": 0,
        "attachment_count": 0,
        "tag_ids": [],
        "watching": False,
        "created_at": created_at,
        "updated_at": created_at,
    }
    if detail or subtasks is not None:
        payload.update(
            {
                "subtasks": subtasks or [],
                "watcher_ids": [],
                "watchers": [],
                "tags": [],
                "relations": [],
            }
        )
    return payload


def _items_response(tasks: list[dict[str, Any]]) -> Any:
    return make_response(200, {"items": tasks})


def _detail_response(**kwargs: Any) -> Any:
    return make_response(200, _task_json(detail=True, **kwargs))


def _task_response(**kwargs: Any) -> Any:
    return make_response(200, _task_json(**kwargs))


def _error(status: int, code: str, message: str) -> Any:
    return make_response(status, {"code": code, "message": message})


def _entry(
    *,
    sync_id: int = 42,
    track_id: int = 1,
    item_id: str | None = "t1",
    title: str = "Alpha",
    artist: str | None = "Example Artist",
    album: str = "First Record",
    playlist_name: str = "Morning Mix",
    duration_ms: int | None = 180_000,
    matched: bool = False,
) -> TrackEntry:
    return TrackEntry(
        sync_id=sync_id,
        playlist_track_id=track_id,
        source="deezer",
        playlist_name=playlist_name,
        item_id=item_id,
        title=title,
        artist=artist,
        album=album,
        duration_ms=duration_ms,
        matched=matched,
    )


def _make_client(*responses: Any) -> tuple[DispatchClient, FakeTransport]:
    transport = FakeTransport(responses)
    client = DispatchClient(
        BASE_URL,
        TOKEN,
        transport=transport,
        retry=RetryPolicy(max_attempts=1),
    )
    return client, transport


def _make_engine(
    transport: FakeTransport,
    *,
    resolve_status_id: int | None = None,
    min_unique_tracks_per_artist: int = 1,
    track_subtask_mode: str = "off",
    subtask_after_runs: int = 2,
    max_track_subtasks: int = 20,
    project_connection_count: int = 1,
    cooldown_days: int = 7,
) -> ReconcileEngine:
    config = DispatchConnectionConfig(
        base_url=BASE_URL,
        project_id=PROJECT_ID,
        resolve_status_id=resolve_status_id,
        min_unique_tracks_per_artist=min_unique_tracks_per_artist,
        track_subtask_mode=track_subtask_mode,
        subtask_after_runs=subtask_after_runs,
        max_track_subtasks=max_track_subtasks,
    )
    client = DispatchClient(
        BASE_URL,
        TOKEN,
        transport=transport,
        retry=RetryPolicy(max_attempts=1),
    )
    return ReconcileEngine(
        client,
        config=config,
        connection_id=CONNECTION_ID,
        target_id="Plex",
        target_display="Plex",
        app_url=APP_URL,
        project_connection_count=project_connection_count,
        clock=lambda: NOW,
        cooldown_days=cooldown_days,
    )


def _expected_document(
    entries: list[TrackEntry],
    *,
    artist: str = "Example Artist",
    target_display: str = "Plex",
) -> dict[str, Any]:
    grouped = group_unmatched_tracks(entries)
    group = next(g for g in grouped.artists if g.artist_display == artist)
    block = build_managed_content(
        group.tracks, target_display=target_display, app_url=APP_URL, target_id="Plex"
    )
    return build_initial_description(block)


def _active_answer(
    *, artist: str = "Example Artist", status_id: int | None = None, **overrides: Any
) -> ArtistTaskRecord:
    values: dict[str, Any] = {
        "connection_id": CONNECTION_ID,
        "project_id": PROJECT_ID,
        "artist_key": make_artist_key(artist),
        "artist_display": artist,
        "episode": 1,
        "id": 1,
        "dispatch_task_id": 101,
        "dispatch_task_key": "AMP-101",
        "last_status_id": 1 if status_id is None else status_id,
        "last_status_category": "todo",
        "last_task_version": 1,
        "content_hash": None,
        "state": TaskState.ACTIVE,
        "listed_count": 1,
    }
    values.update(overrides)
    return ArtistTaskRecord(**values)


def _pointer(
    *,
    track_key: str = "ampy3-track:v1:1",
    artist: str = "Example Artist",
    sync_id: int = 42,
    state: str = PointerState.UNMATCHED,
    **overrides: Any,
) -> TrackPointerRecord:
    values: dict[str, Any] = {
        "connection_id": CONNECTION_ID,
        "sync_id": sync_id,
        "track_key": track_key,
        "artist_key": make_artist_key(artist),
        "artist_display": artist,
        "state": state,
        "unmatched_run_count": 1,
        "parent_artist_task_id": 1,
    }
    values.update(overrides)
    return TrackPointerRecord(**values)


def _header(request: Any, name: str) -> str | None:
    for key, value in request.headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _request_json(request: Any) -> dict[str, Any]:
    return json.loads(request.content.decode("utf-8"))


def _query(request: Any) -> dict[str, list[str]]:
    return parse_qs(urlsplit(request.url).query)


# ── Create: grouping and zero-write repeat ──────────────────────


def test_ten_tracks_four_artists_create_four_tasks_and_repeat_is_zero_writes() -> None:
    titles = {
        "Artist One": ["A1", "A2", "A3"],
        "Artist Two": ["B1", "B2", "B3"],
        "Artist Three": ["C1", "C2"],
        "Artist Four": ["D1", "D2"],
    }
    entries: list[TrackEntry] = []
    idx = 1
    for artist, song_titles in titles.items():
        for title in song_titles:
            entries.append(
                _entry(
                    track_id=idx,
                    item_id=f"id-{idx}",
                    title=title,
                    artist=artist,
                )
            )
            idx += 1

    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            # Recovery lookups are empty, then creates.
            _items_response([]),
            _task_response(
                task_id=101, title="Add Artist One to library", version=1, category="todo"
            ),
            _items_response([]),
            _task_response(
                task_id=102, title="Add Artist Two to library", version=1, category="todo"
            ),
            _items_response([]),
            _task_response(
                task_id=103, title="Add Artist Three to library", version=1, category="todo"
            ),
            _items_response([]),
            _task_response(
                task_id=104, title="Add Artist Four to library", version=1, category="todo"
            ),
        ]
    )
    engine = _make_engine(transport)
    tasks: list[ArtistTaskRecord] = []
    pointers: list[TrackPointerRecord] = []

    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)

    assert report.created == 4
    assert len(tasks) == 4
    assert all(task.state == TaskState.ACTIVE for task in tasks)
    assert {task.artist_display for task in tasks} == set(titles)
    assert sum(task.listed_count for task in tasks) == 10
    posts = [req for req in transport.requests if req.method == "POST"]
    assert len(posts) == 4
    assert all(_header(req, "Idempotency-Key") for req in posts)
    for req in posts:
        body = _request_json(req)
        custom = body["custom_fields"]["ampy3"]
        assert custom["source"] == "ampy3"
        assert custom["connection_id"] == CONNECTION_ID
        assert custom["target_id"] == "Plex"
        assert custom["episode"] == 1
        assert custom["canonical_url"] == "https://ampy3.example/syncs?tab=Plex"
        assert "token" not in json.dumps(body).lower()
        assert body["title"].startswith("Add ")
        assert body["title"].endswith(" to library")
        assert body["description_json"]["root"]["children"][0]["children"][0]["text"] == (
            "Managed by Ampy3. You can edit outside the markers; the block below is regenerated."
        )
    list_requests = [
        req for req in transport.requests if req.method == "GET" and "/tasks" in req.url
    ]
    assert len(list_requests) == 4
    for req in list_requests:
        query = _query(req)
        assert query["limit"] == ["100"]
        assert "q" in query

    # Repeat with no changes: one GET per active task, zero writes.
    for task, req in zip(tasks, posts, strict=True):
        body = _request_json(req)
        transport.queue(
            _detail_response(
                task_id=task.dispatch_task_id,
                title=body["title"],
                description_json=body["description_json"],
                custom_fields=body["custom_fields"],
                version=1,
                category="todo",
                subtasks=[],
            )
        )
    before_requests = len(transport.requests)
    second = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)

    assert second.created == 0
    assert second.updated == 0
    assert second.unchanged == 4
    new_requests = transport.requests[before_requests:]
    assert len(new_requests) == 4
    assert all(req.method == "GET" for req in new_requests)
    assert len(tasks) == 4


def test_create_title_disambiguates_for_shared_project_and_is_never_rewritten() -> None:
    entries = [_entry(item_id="t1", title="Alpha", artist="Example Artist")]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=201, title="Add Example Artist to library (Plex)", version=1),
        ]
    )
    engine = _make_engine(transport, project_connection_count=2)
    tasks: list[ArtistTaskRecord] = []
    pointers: list[TrackPointerRecord] = []
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert report.created == 1
    create = next(req for req in transport.requests if req.method == "POST")
    assert _request_json(create)["title"] == "Add Example Artist to library (Plex)"

    # Update path: title is never included in the PATCH payload.
    task = tasks[0]
    task.content_hash = "stale"
    old_doc = _expected_document(entries)
    old_doc["root"]["children"].pop(2)  # remove one content node to force update
    transport.queue(
        _detail_response(task_id=201, title="Human renamed", description_json=old_doc, version=3)
    )
    transport.queue(_task_response(task_id=201, title="Human renamed", version=4))
    updated = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert updated.updated == 1
    patch = next(req for req in transport.requests if req.method == "PATCH")
    body = _request_json(patch)
    assert "title" not in body
    assert "custom_fields" not in body
    assert body["version"] == 3


# ── Threshold ───────────────────────────────────────────────────


def test_threshold_gates_creation_and_counts_duplicate_track_once() -> None:
    entries = [
        _entry(track_id=1, sync_id=42, item_id="dup", title="Alpha", artist="Solo"),
        _entry(track_id=2, sync_id=43, item_id="dup", title="Alpha", artist="Solo"),
    ]
    transport = FakeTransport([])
    engine = _make_engine(transport, min_unique_tracks_per_artist=2)
    report = engine.reconcile(tracks=entries, tasks=[], pointers=[])
    assert report.created == 0
    assert report.below_threshold == 1
    assert report.below_threshold_tracks == 1
    assert transport.requests == []

    # Lowering the threshold later creates the task.
    transport2 = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=101, version=1),
        ]
    )
    engine2 = _make_engine(transport2, min_unique_tracks_per_artist=1)
    report2 = engine2.reconcile(tracks=entries, tasks=[], pointers=[])
    assert report2.created == 1


def test_raising_threshold_never_deletes_or_skips_maintenance_of_existing_task() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    expected = _expected_document(entries)
    task = _active_answer()
    stale = {"root": {"children": list(expected["root"]["children"])}}
    # Replace content with old block while markers remain -> one update despite threshold 3.
    stale["root"]["children"][2] = paragraph_node("old content")
    transport = FakeTransport(
        [
            _detail_response(description_json=stale, version=1),
            _task_response(version=2, description_json=expected),
        ]
    )
    engine = _make_engine(transport, min_unique_tracks_per_artist=3)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])

    assert report.updated == 1
    assert report.below_threshold == 0
    assert task.state == TaskState.ACTIVE
    assert [req.method for req in transport.requests] == ["GET", "PATCH"]


# ── Updates, conflicts, timeouts ────────────────────────────────


def test_incremental_update_removes_matched_line_and_preserves_human_outside_text() -> None:
    alpha = _entry(track_id=1, sync_id=42, item_id="alpha", title="Alpha")
    beta = _entry(track_id=2, sync_id=42, item_id="beta", title="Beta")
    old_doc = _expected_document([alpha, beta])
    old_doc["root"]["children"].insert(0, paragraph_node("Human note before"))
    old_doc["root"]["children"].append(paragraph_node("Human note after"))
    task = _active_answer()
    beta_matched = _entry(track_id=2, sync_id=42, item_id="beta", title="Beta", matched=True)
    pointers = [
        _pointer(track_key="ampy3-track:v1:alpha", sync_id=42),
        _pointer(track_key="ampy3-track:v1:beta", sync_id=42),
    ]
    transport = FakeTransport(
        [
            _detail_response(task_id=101, description_json=old_doc, version=4),
            _task_response(task_id=101, description_json=old_doc, version=5),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta_matched], tasks=[task], pointers=pointers)

    assert report.updated == 1
    assert task.state == TaskState.ACTIVE
    assert task.listed_count == 1
    patch = next(req for req in transport.requests if req.method == "PATCH")
    body = _request_json(patch)
    assert body["version"] == 4
    children = body["description_json"]["root"]["children"]
    assert inline_text(children[0]) == "Human note before"
    assert inline_text(children[-1]) == "Human note after"

    def _all_text(node: dict[str, Any]) -> str:
        if node.get("type") == "text":
            return node.get("text", "")
        return "".join(_all_text(child) for child in node.get("children", []))

    texts = [_all_text(node) for node in children]
    assert any("Alpha" in text for text in texts)
    assert not any("Beta" in text for text in texts)
    assert "title" not in body


def test_new_track_for_artist_is_one_description_update_not_a_create() -> None:
    alpha = _entry(track_id=1, sync_id=42, item_id="alpha", title="Alpha")
    old_doc = _expected_document([alpha])
    beta = _entry(track_id=2, sync_id=42, item_id="beta", title="Beta")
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
    assert report.created == 0
    assert report.updated == 1
    assert len([r for r in transport.requests if r.method == "PATCH"]) == 1
    assert len([r for r in transport.requests if r.method == "POST"]) == 0


def test_stored_hash_matching_suppresses_write_even_if_block_edited() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    doc = _expected_document(entries)
    block = build_managed_content(
        group_unmatched_tracks(entries).artists[0].tracks,
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    # Human edited inside the block, but stored hash already matches new block.
    doc["root"]["children"][2] = paragraph_node("human edit inside block")
    task = _active_answer(content_hash=block.content_hash)
    transport = FakeTransport([_detail_response(description_json=doc, version=2)])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
    assert report.unchanged == 1
    assert [req.method for req in transport.requests] == ["GET"]


def _missing_markers_doc() -> dict[str, Any]:
    return document_node(paragraph_node("just human text"))


def _duplicate_markers_doc(entries: list[TrackEntry]) -> dict[str, Any]:
    doc = _expected_document(entries)
    doc["root"]["children"].append(paragraph_node(BEGIN_MARKER))
    return doc


def _malformed_markers_doc(entries: list[TrackEntry]) -> dict[str, Any]:
    doc = _expected_document(entries)
    children = doc["root"]["children"]
    begin = next(node for node in children if inline_text(node) == BEGIN_MARKER)
    end = next(node for node in children if inline_text(node) == END_MARKER)
    children.remove(begin)
    children.remove(end)
    children.insert(0, end)
    children.append(begin)
    return doc


def test_content_conflict_when_markers_are_missing_duplicated_or_malformed() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    bad_docs = [
        None,
        _missing_markers_doc(),
        _duplicate_markers_doc(entries),
        _malformed_markers_doc(entries),
    ]
    for bad in bad_docs:
        task = _active_answer()
        transport = FakeTransport([_detail_response(description_json=bad, version=2)])
        engine = _make_engine(transport)
        report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
        assert report.content_conflicts == 1
        assert "content_conflict" in report.issues
        assert [req.method for req in transport.requests] == ["GET"]
        assert task.state == TaskState.ACTIVE


def test_version_conflict_re_reads_and_retries_once_on_fresh_version() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    fresh_doc = json.loads(json.dumps(old_doc))
    fresh_doc["root"]["children"].insert(0, paragraph_node("Human note added concurrently"))
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:alpha")]
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=4),
            _error(409, "version_conflict", "stale version"),
            _detail_response(description_json=fresh_doc, version=5),
            _task_response(version=6),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=pointers)

    assert report.updated == 1
    assert report.deferred == 0
    patches = [req for req in transport.requests if req.method == "PATCH"]
    assert len(patches) == 2
    assert _request_json(patches[0])["version"] == 4
    second = _request_json(patches[1])
    assert second["version"] == 5
    children = second["description_json"]["root"]["children"]
    assert inline_text(children[0]) == "Human note added concurrently"
    assert task.last_task_version == 6


def test_version_conflict_second_conflict_defers_to_next_sweep() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=4),
            _error(409, "version_conflict", "stale"),
            _detail_response(description_json=old_doc, version=5),
            _error(409, "version_conflict", "stale again"),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=[])
    assert report.deferred == 1
    assert "version_conflict" in report.issues
    assert len([r for r in transport.requests if r.method == "PATCH"]) == 2
    assert task.state == TaskState.ACTIVE


def test_version_conflict_when_block_already_desired_done_without_retry() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    desired = _expected_document(entries)
    task = _active_answer()
    # Force the first pass to see a stale block so it attempts a PATCH.
    stale = json.loads(json.dumps(desired))
    stale["root"]["children"][2] = paragraph_node("old")
    transport = FakeTransport(
        [
            _detail_response(description_json=stale, version=4),
            _error(409, "version_conflict", "stale"),
            _detail_response(description_json=desired, version=5),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
    assert report.unchanged == 1
    assert len([r for r in transport.requests if r.method == "PATCH"]) == 1
    assert task.last_task_version == 5


def test_timeout_after_possible_commit_re_reads_and_confirms() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    new_doc = _expected_document([alpha, beta])
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=4),
            TransportError("timeout after commit"),
            _detail_response(description_json=new_doc, version=5),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=[])
    assert report.updated == 1
    assert len([r for r in transport.requests if r.method == "PATCH"]) == 1
    assert task.last_task_version == 5


def test_timeout_unconfirmed_defers_without_blind_retry() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=4),
            TransportError("timeout"),
            _detail_response(description_json=old_doc, version=4),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=[])
    assert report.updated == 0
    assert report.deferred == 1
    assert len([r for r in transport.requests if r.method == "PATCH"]) == 1
    assert "timeout_unconfirmed" in report.issues
    assert task.state == TaskState.ACTIVE


@pytest.mark.parametrize("external", ["closed", "deleted"])
def test_same_reconcile_external_close_keeps_never_listed_track_unmatched(
    external: str,
) -> None:
    old = _entry(track_id=1, item_id="old", title="Old Song")
    new = _entry(track_id=2, item_id="new", title="New Song")
    old_key = compute_track_key_for(old)
    new_key = compute_track_key_for(new)
    old_pointer = _pointer(
        track_key=old_key,
        state=PointerState.UNMATCHED,
        parent_artist_task_id=1,
    )
    pointers = [old_pointer]
    task = _active_answer()
    response = (
        _detail_response(task_id=101, status_id=5, category="done", version=2)
        if external == "closed"
        else _error(404, "not_found", "task missing")
    )
    transport = FakeTransport([response])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[old, new], tasks=[task], pointers=pointers)

    new_pointer = next(pointer for pointer in pointers if pointer.track_key == new_key)
    assert old_pointer.state == PointerState.SUPPRESSED
    assert new_pointer.state == PointerState.UNMATCHED
    assert new_pointer.parent_artist_task_id is None
    if external == "closed":
        assert report.closed_externally == 1
    else:
        assert report.deleted_externally == 1


@pytest.mark.parametrize("external", ["closed", "deleted"])
def test_description_conflict_external_close_keeps_new_track_unattached(external: str) -> None:
    old = _entry(track_id=1, item_id="old", title="Old Song")
    new = _entry(track_id=2, item_id="new", title="New Song")
    old_key = compute_track_key_for(old)
    new_key = compute_track_key_for(new)
    old_pointer = _pointer(
        track_key=old_key,
        state=PointerState.UNMATCHED,
        parent_artist_task_id=1,
    )
    pointers = [old_pointer]
    task = _active_answer()
    old_doc = _expected_document([old])
    fresh = (
        _detail_response(task_id=101, status_id=5, category="done", version=3)
        if external == "closed"
        else _error(404, "not_found", "task missing")
    )
    transport = FakeTransport(
        [
            _detail_response(task_id=101, description_json=old_doc, version=2),
            _error(409, "version_conflict", "stale"),
            fresh,
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[old, new], tasks=[task], pointers=pointers)

    new_pointer = next(pointer for pointer in pointers if pointer.track_key == new_key)
    assert old_pointer.state == PointerState.SUPPRESSED
    assert new_pointer.state == PointerState.UNMATCHED
    assert new_pointer.parent_artist_task_id is None
    if external == "closed":
        assert report.closed_externally == 1
    else:
        assert report.deleted_externally == 1


@pytest.mark.parametrize("external", ["closed", "deleted"])
def test_description_timeout_external_close_keeps_new_track_unattached(external: str) -> None:
    old = _entry(track_id=1, item_id="old", title="Old Song")
    new = _entry(track_id=2, item_id="new", title="New Song")
    old_key = compute_track_key_for(old)
    new_key = compute_track_key_for(new)
    old_pointer = _pointer(
        track_key=old_key,
        state=PointerState.UNMATCHED,
        parent_artist_task_id=1,
    )
    pointers = [old_pointer]
    task = _active_answer()
    old_doc = _expected_document([old])
    fresh = (
        _detail_response(task_id=101, status_id=5, category="done", version=3)
        if external == "closed"
        else _error(404, "not_found", "task missing")
    )
    transport = FakeTransport(
        [
            _detail_response(task_id=101, description_json=old_doc, version=2),
            TransportError("timeout after possible commit"),
            fresh,
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[old, new], tasks=[task], pointers=pointers)

    new_pointer = next(pointer for pointer in pointers if pointer.track_key == new_key)
    assert old_pointer.state == PointerState.SUPPRESSED
    assert new_pointer.state == PointerState.UNMATCHED
    assert new_pointer.parent_artist_task_id is None
    if external == "closed":
        assert report.closed_externally == 1
    else:
        assert report.deleted_externally == 1


@pytest.mark.parametrize("external", ["closed", "deleted"])
@pytest.mark.parametrize("failure", ["conflict", "timeout"])
def test_resolve_path_external_close_keeps_new_track_unattached(
    external: str, failure: str
) -> None:
    old = _entry(track_id=1, item_id="old", title="Old Song")
    new = _entry(track_id=2, item_id="new", title="New Song")
    old_pointer = _pointer(
        track_key=compute_track_key_for(old),
        state=PointerState.MATCHED,
        parent_artist_task_id=1,
    )
    new_pointer = _pointer(
        track_key=compute_track_key_for(new),
        state=PointerState.UNMATCHED,
        parent_artist_task_id=None,
    )
    pointers = [old_pointer, new_pointer]
    task = _active_answer()
    fresh = (
        _detail_response(
            task_id=101,
            status_id=6 if failure == "timeout" else 5,
            category="done",
            version=3,
        )
        if external == "closed"
        else _error(404, "not_found", "task missing")
    )
    patch_failure = (
        _error(409, "version_conflict", "stale")
        if failure == "conflict"
        else TransportError("timeout after possible commit")
    )
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=2, status_id=1, category="todo"),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            patch_failure,
            fresh,
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=pointers)

    assert old_pointer.state == PointerState.SUPPRESSED
    assert new_pointer.state in (PointerState.UNMATCHED, PointerState.SOURCE_REMOVED)
    assert new_pointer.parent_artist_task_id is None
    if external == "closed":
        assert report.closed_externally == 1
    else:
        assert report.deleted_externally == 1


@pytest.mark.parametrize(
    (
        "fresh_status_id",
        "fresh_category",
        "expected_state",
        "expected_status_id",
        "expected_operator_owned",
        "expected_updated",
    ),
    [
        (2, "in_progress", SubtaskState.ACTIVE, 2, 0, 1),
        (5, "done", SubtaskState.OPERATOR_OWNED, 1, 1, 0),
    ],
)
def test_subtask_timeout_confirmation_rechecks_status_move_before_re_get(
    fresh_status_id: int,
    fresh_category: str,
    expected_state: SubtaskState,
    expected_status_id: int,
    expected_operator_owned: int,
    expected_updated: int,
) -> None:
    entries = [_entry(track_id=1, item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    desired_parent = _expected_document(entries)
    desired_subtask = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    old_subtask_doc = document_node(paragraph_node("old metadata"))
    pointer = _pointer(
        track_key=track_key,
        dispatch_subtask_id=804,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash="old-hash",
    )
    task = _active_answer()
    subtask = _task_json(
        task_id=804,
        parent_task_id=101,
        title="Alpha - First Record",
        description_json=old_subtask_doc,
        status_id=1,
        category="todo",
        version=2,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_parent,
                version=2,
                subtasks=[subtask],
            ),
            TransportError("timeout after possible commit"),
            _detail_response(
                task_id=804,
                parent_task_id=101,
                description_json=desired_subtask,
                status_id=fresh_status_id,
                category=fresh_category,
                version=3,
            ),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])

    assert pointer.subtask_state == expected_state
    assert pointer.subtask_status_id == expected_status_id
    assert report.subtasks_operator_owned == expected_operator_owned
    assert report.subtasks_updated == expected_updated
    assert [r.method for r in transport.requests] == ["GET", "PATCH", "GET"]
    if expected_operator_owned:
        assert pointer.subtask_decision_reason == REASON_OPERATOR_OWNED
        assert pointer.subtask_content_hash == "old-hash"
    else:
        assert pointer.subtask_content_hash == subtask_content_hash(desired_subtask)


# ── Auto-resolve and status edge cases ──────────────────────────


def test_resolves_with_configured_done_status_exactly_once() -> None:
    task = _active_answer()
    pointers = [
        _pointer(
            track_key="ampy3-track:v1:1",
            state=PointerState.MATCHED,
        )
    ]
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=3),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=4),
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=pointers)

    assert report.resolved == 1
    assert task.state == TaskState.RESOLVED
    assert task.last_status_id == 5
    assert task.last_status_category == "done"
    assert task.terminal_at == NOW
    patch = next(req for req in transport.requests if req.method == "PATCH")
    body = _request_json(patch)
    assert body["status_id"] == 5
    assert body["version"] == 3
    assert "title" not in body

    # Resolved episode is never written again.
    transport.queue(_detail_response(task_id=101, version=4, status_id=5, category="done"))
    next_report = engine.reconcile(tracks=[], tasks=[task], pointers=pointers)
    assert next_report.resolved == 0
    assert not [r for r in transport.requests if r.method == "PATCH"][1:]


def test_resolves_with_unique_done_status_when_not_configured() -> None:
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=2),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=3),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
    assert report.resolved == 1
    assert task.state == TaskState.RESOLVED


def test_resolve_unavailable_when_multiple_or_zero_done_statuses() -> None:
    for statuses in [
        ((1, "done", "Done A"), (2, "done", "Done B")),
        ((1, "todo", "Todo"), (2, "in_progress", "Doing")),
    ]:
        task = _active_answer()
        transport = FakeTransport(
            [
                _detail_response(task_id=101, version=2),
                _statuses_response(*statuses),
            ]
        )
        engine = _make_engine(transport)
        report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
        assert report.resolved == 0
        assert report.resolve_unavailable == 1
        assert "resolve_unavailable" in report.issues
        assert any(RESOLVE_UNAVAILABLE_PROMPT in warning for warning in report.warnings)
        assert task.state == TaskState.ACTIVE
        assert not [r for r in transport.requests if r.method == "PATCH"]


def test_configured_status_recategorized_or_missing_disables_resolve_with_explanation() -> None:
    for statuses, reason in [
        (
            ((1, "todo", "Todo"), (5, "in_progress", "Doing")),
            "resolve_status_recategorized",
        ),
        (((1, "todo", "Todo"), (2, "done", "Done")), "configured_status_missing"),
    ]:
        task = _active_answer()
        transport = FakeTransport(
            [
                _detail_response(task_id=101, version=2),
                _statuses_response(*statuses),
            ]
        )
        engine = _make_engine(transport, resolve_status_id=5)
        report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
        assert report.resolve_unavailable == 1
        assert reason in report.issues
        assert any("Ampy3 Settings" in warning for warning in report.warnings)
        assert not [r for r in transport.requests if r.method == "PATCH"]


def test_select_resolve_status_pure_rules() -> None:
    statuses = [
        {"id": 1, "project_id": PROJECT_ID, "category": "todo"},
        {"id": 2, "project_id": PROJECT_ID, "category": "done"},
        {"id": 3, "project_id": 99, "category": "done"},
    ]
    unique = select_resolve_status(statuses, configured_status_id=None, project_id=PROJECT_ID)
    assert unique.available is True
    assert unique.status_id == 2

    ambiguous = select_resolve_status(
        statuses + [{"id": 4, "project_id": PROJECT_ID, "category": "done"}],
        configured_status_id=None,
        project_id=PROJECT_ID,
    )
    assert ambiguous.available is False
    assert ambiguous.reason == "resolve_unavailable"
    assert ambiguous.prompt == RESOLVE_UNAVAILABLE_PROMPT

    configured = select_resolve_status(statuses, configured_status_id=1, project_id=PROJECT_ID)
    assert configured.available is False
    assert configured.reason == "resolve_status_recategorized"


# ── Human conflicts and failures ────────────────────────────────


def test_human_closed_task_becomes_closed_externally_and_suppresses_tracks() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:1")]
    transport = FakeTransport(
        [_detail_response(task_id=101, status_id=5, category="done", version=2)]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=pointers)
    assert report.closed_externally == 1
    assert task.state == TaskState.CLOSED_EXTERNALLY
    assert pointers[0].state == PointerState.SUPPRESSED
    assert [req.method for req in transport.requests] == ["GET"]


def test_human_moved_task_to_in_progress_keeps_management() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    desired = _expected_document(entries)
    task = _active_answer(last_status_id=1)
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired,
                status_id=2,
                category="in_progress",
                version=2,
            )
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
    assert report.operator_owned == 0
    assert report.unchanged == 1
    assert task.state == TaskState.ACTIVE
    assert task.last_status_id == 2
    assert task.last_status_category == "in_progress"
    assert [req.method for req in transport.requests] == ["GET"]


def test_human_moved_in_progress_task_still_resolves_to_done() -> None:
    task = _active_answer(last_status_id=1)
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                status_id=2,
                category="in_progress",
                version=2,
            ),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=3),
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
    assert report.resolved == 1
    assert report.operator_owned == 0
    assert task.state == TaskState.RESOLVED
    assert task.last_status_id == 5
    assert task.last_status_category == "done"
    patch = next(req for req in transport.requests if req.method == "PATCH")
    assert _request_json(patch)["status_id"] == 5
    assert _request_json(patch)["version"] == 2


def test_description_conflict_accepts_human_move_and_retries() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    desired_doc = _expected_document([alpha, beta])
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=2),
            _error(409, "version_conflict", "stale"),
            _detail_response(
                description_json=old_doc,
                status_id=2,
                category="in_progress",
                version=3,
            ),
            _task_response(
                version=4,
                status_id=2,
                category="in_progress",
                description_json=desired_doc,
            ),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=[])
    assert report.updated == 1
    assert report.operator_owned == 0
    assert task.state == TaskState.ACTIVE
    assert task.last_status_id == 2
    assert task.last_status_category == "in_progress"
    patches = [req for req in transport.requests if req.method == "PATCH"]
    assert [_request_json(req)["version"] for req in patches] == [2, 3]


def test_resolve_conflict_accepts_human_move_to_in_progress() -> None:
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=2, status_id=1, category="todo"),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _error(409, "version_conflict", "stale"),
            _detail_response(task_id=101, version=3, status_id=2, category="in_progress"),
            _task_response(task_id=101, status_id=5, category="done", version=4),
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
    assert report.resolved == 1
    assert report.operator_owned == 0
    assert task.state == TaskState.RESOLVED
    assert task.last_status_id == 5
    patches = [req for req in transport.requests if req.method == "PATCH"]
    assert [_request_json(req)["version"] for req in patches] == [2, 3]


def test_description_timeout_accepts_human_move_to_in_progress() -> None:
    alpha = _entry(item_id="alpha", title="Alpha")
    beta = _entry(item_id="beta", title="Beta")
    old_doc = _expected_document([alpha])
    new_doc = _expected_document([alpha, beta])
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(description_json=old_doc, version=4),
            TransportError("timeout after commit"),
            _detail_response(
                description_json=new_doc,
                status_id=2,
                category="in_progress",
                version=5,
            ),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=[alpha, beta], tasks=[task], pointers=[])
    assert report.updated == 1
    assert report.operator_owned == 0
    assert task.state == TaskState.ACTIVE
    assert task.last_status_id == 2
    assert task.last_status_category == "in_progress"
    assert task.last_task_version == 5
    assert len([req for req in transport.requests if req.method == "PATCH"]) == 1


def test_resolve_timeout_accepts_human_move_to_in_progress() -> None:
    task = _active_answer()
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=2, status_id=1, category="todo"),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            TransportError("timeout after possible resolve"),
            _detail_response(task_id=101, version=3, status_id=2, category="in_progress"),
        ]
    )
    engine = _make_engine(transport, resolve_status_id=5)
    report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
    assert report.resolved == 0
    assert report.deferred == 1
    assert report.operator_owned == 0
    assert task.state == TaskState.ACTIVE
    assert task.last_status_id == 2
    assert task.last_status_category == "in_progress"
    assert task.last_task_version == 3


def test_human_open_subtask_becomes_operator_owned() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    task = _active_answer()
    human_subtask = _task_json(task_id=900, parent_task_id=101, status_id=1, category="todo")
    transport = FakeTransport([_detail_response(task_id=101, subtasks=[human_subtask], version=2)])
    engine = _make_engine(transport)
    report = engine.reconcile(
        tracks=entries,
        tasks=[task],
        pointers=[_pointer(dispatch_subtask_id=555, subtask_state=SubtaskState.ACTIVE)],
    )
    # A managed subtask id does not block; id 900 is a human open subtask.
    assert report.operator_owned == 1
    assert task.state == TaskState.OPERATOR_OWNED


def test_human_completed_subtask_does_not_block_parent() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    task = _active_answer()
    human_subtask = _task_json(task_id=900, parent_task_id=101, status_id=5, category="done")
    desired = _expected_document(entries)
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101, description_json=desired, subtasks=[human_subtask], version=2
            )
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
    assert report.operator_owned == 0
    assert report.unchanged == 1


def test_deleted_task_becomes_deleted_externally_and_suppresses_tracks() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:1")]
    transport = FakeTransport([_error(404, "not_found", "task missing")])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=pointers)
    assert report.deleted_externally == 1
    assert task.state == TaskState.DELETED_EXTERNALLY
    assert pointers[0].state == PointerState.SUPPRESSED
    assert [req.method for req in transport.requests] == ["GET"]


def test_auth_and_server_errors_mark_task_failed_and_connection_error() -> None:
    cases = [
        (_error(401, "authentication_failed", "token revoked"), "credential_rejected"),
        (_error(403, "insufficient_scope", "read only token"), "insufficient_scope"),
        (_error(500, "internal_error", "boom"), "server_error"),
    ]
    for response, expected_code in cases:
        task = _active_answer()
        transport = FakeTransport([response])
        engine = _make_engine(transport)
        report = engine.reconcile(
            tracks=[_entry(item_id="t1", title="Alpha")], tasks=[task], pointers=[]
        )
        assert report.failed == 1
        assert task.state == TaskState.FAILED
        assert task.attempts == 1
        assert report.connection_error_code == expected_code
        assert report.connection_error_message
        assert len([r for r in transport.requests if r.method != "GET"]) == 0


def test_connection_inactive_marks_active_rows_abandoned_without_calls() -> None:
    task = _active_answer()
    pointers = [_pointer(track_key="ampy3-track:v1:1")]
    transport = FakeTransport([])
    engine = _make_engine(transport)
    report = engine.reconcile(
        tracks=[_entry(item_id="t1", title="Alpha")],
        tasks=[task],
        pointers=pointers,
        connection_active=False,
    )
    assert report.abandoned == 1
    assert task.state == TaskState.ABANDONED
    assert pointers[0].state == PointerState.ABANDONED
    assert transport.requests == []


# ── Recovery, idempotency and timeout on create ─────────────────


def test_recovery_lookup_adopts_oldest_exact_match_and_surfaces_duplicates() -> None:
    entries = [_entry(item_id="t1", title="Alpha", artist="Example Artist")]
    desired = _expected_document(entries)
    artist_key = make_artist_key("Example Artist")
    meta = {
        "ampy3": {
            "source": "ampy3",
            "connection_id": CONNECTION_ID,
            "target_id": "Plex",
            "artist_key": artist_key,
            "artist_display": "Example Artist",
            "episode": 1,
            "canonical_url": "https://ampy3.example/syncs?tab=Plex",
        }
    }
    older = _task_json(task_id=301, custom_fields=meta, created_at="2026-12-01T00:00:00Z")
    newer = _task_json(task_id=302, custom_fields=meta, created_at="2026-12-02T00:00:00Z")
    human = _task_json(
        task_id=303, custom_fields={"other": True}, created_at="2026-11-01T00:00:00Z"
    )
    wrong_creator = _task_json(
        task_id=304, custom_fields=meta, creator_id=999, created_at="2026-11-01T00:00:00Z"
    )
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([human, newer, wrong_creator, older]),
            _detail_response(
                task_id=301,
                description_json=desired,
                custom_fields=meta,
                version=2,
            ),
        ]
    )
    engine = _make_engine(transport)
    tasks: list[ArtistTaskRecord] = []
    pointers: list[TrackPointerRecord] = []
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)

    assert report.adopted == 1
    assert report.duplicate_tasks == 1
    assert "duplicate tasks detected" in report.warnings
    assert len(tasks) == 1
    assert tasks[0].dispatch_task_id == 301
    assert not [r for r in transport.requests if r.method in ("POST", "PATCH", "DELETE")]
    list_req = next(r for r in transport.requests if r.method == "GET" and "/tasks" in r.url)
    assert _query(list_req)["q"] == ["Example Artist"]
    assert _query(list_req)["limit"] == ["100"]


def test_create_timeout_recovers_via_exact_match_lookup() -> None:
    entries = [_entry(item_id="t1", title="Alpha", artist="Example Artist")]
    desired = _expected_document(entries)
    meta = {
        "ampy3": {
            "source": "ampy3",
            "connection_id": CONNECTION_ID,
            "target_id": "Plex",
            "artist_key": make_artist_key("Example Artist"),
            "artist_display": "Example Artist",
            "episode": 1,
            "canonical_url": "https://ampy3.example/syncs?tab=Plex",
        }
    }
    committed = _task_json(task_id=401, custom_fields=meta)
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),  # first recovery lookup finds nothing
            TransportError("timeout after commit"),
            _items_response([committed]),  # timeout recovery lookup finds it
            _detail_response(task_id=401, description_json=desired, custom_fields=meta, version=1),
        ]
    )
    engine = _make_engine(transport)
    tasks: list[ArtistTaskRecord] = []
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=[])
    assert report.adopted == 1
    assert report.created == 0
    assert len(tasks) == 1
    assert tasks[0].dispatch_task_id == 401
    assert len([r for r in transport.requests if r.method == "POST"]) == 1


def test_create_timeout_replays_same_idempotency_key_and_payload_once() -> None:
    entries = [_entry(item_id="t1", title="Alpha", artist="Example Artist")]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            TransportError("timeout"),
            _items_response([]),
            _task_response(task_id=402, version=1),
        ]
    )
    engine = _make_engine(transport)
    tasks: list[ArtistTaskRecord] = []
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=[])
    assert report.created == 1
    posts = [r for r in transport.requests if r.method == "POST"]
    assert len(posts) == 2
    assert _header(posts[0], "Idempotency-Key") == _header(posts[1], "Idempotency-Key")
    assert posts[0].content == posts[1].content


# ── Cooldown, flap and new episodes ─────────────────────────────


def test_reappearing_track_within_cooldown_is_flapping_and_no_new_task() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    terminal = _active_answer(
        state=TaskState.RESOLVED,
        terminal_at=NOW - timedelta(days=2),
        updated_at=NOW - timedelta(days=2),
        last_status_id=5,
        last_status_category="done",
    )
    pointer = _pointer(
        track_key=compute_track_key_for(entries[0]),
        state=PointerState.MATCHED,
        parent_artist_task_id=None,
        unmatched_run_count=0,
    )
    transport = FakeTransport([])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[terminal], pointers=[pointer])
    assert report.flapping == 1
    assert report.created == 0
    assert pointer.state == PointerState.FLAPPING
    assert transport.requests == []
    assert terminal.state == TaskState.RESOLVED


def test_after_cooldown_new_episode_is_created_never_reopened() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    terminal = _active_answer(
        state=TaskState.RESOLVED,
        episode=1,
        terminal_at=NOW - timedelta(days=8),
        updated_at=NOW - timedelta(days=8),
        last_status_id=5,
        last_status_category="done",
    )
    pointer = _pointer(
        track_key=compute_track_key_for(entries[0]),
        state=PointerState.MATCHED,
        parent_artist_task_id=None,
        unmatched_run_count=0,
        dispatch_subtask_id=77,
        subtask_state=SubtaskState.RESOLVED,
    )
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=501, version=1),
        ]
    )
    engine = _make_engine(transport)
    tasks = [terminal]
    pointers = [pointer]
    report = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert report.created == 1
    assert len(tasks) == 2
    new_task = tasks[-1]
    assert new_task.episode == 2
    assert new_task.dispatch_task_id == 501
    assert new_task.state == TaskState.ACTIVE
    assert terminal.state == TaskState.RESOLVED
    assert pointer.dispatch_subtask_id is None
    assert pointer.parent_artist_task_id is None
    assert not [r for r in transport.requests if r.method == "PATCH"]


def test_manual_close_suppresses_listed_tracks_and_new_track_after_cooldown_only() -> None:
    old_track = _entry(track_id=1, item_id="old", title="Old", artist="Example Artist")
    task = _active_answer()
    old_pointer = _pointer(
        track_key=compute_track_key_for(old_track),
        state=PointerState.UNMATCHED,
        parent_artist_task_id=1,
    )
    # First reconcile observes the human close and suppresses the listed track.
    transport = FakeTransport(
        [_detail_response(task_id=101, status_id=5, category="done", version=2)]
    )
    engine = _make_engine(transport)
    closed = engine.reconcile(tracks=[old_track], tasks=[task], pointers=[old_pointer])
    assert closed.closed_externally == 1
    assert old_pointer.state == PointerState.SUPPRESSED
    task.terminal_at = NOW - timedelta(days=8)
    task.updated_at = NOW - timedelta(days=8)

    # Old suppressed track alone after cooldown is not resurrected.
    transport2 = FakeTransport([])
    engine2 = _make_engine(transport2)
    report_old = engine2.reconcile(tracks=[old_track], tasks=[task], pointers=[old_pointer])
    assert report_old.created == 0
    assert transport2.requests == []

    # A genuinely new never-listed track opens episode 2 with only the new track.
    new_track = _entry(track_id=2, sync_id=43, item_id="new", title="New", artist="Example Artist")
    transport3 = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=502, version=1),
        ]
    )
    engine3 = _make_engine(transport3)
    report_new = engine3.reconcile(
        tracks=[old_track, new_track], tasks=[task], pointers=[old_pointer]
    )
    assert report_new.created == 1
    create = next(r for r in transport3.requests if r.method == "POST")
    description = _request_json(create)["description_json"]

    def _all_text(node: dict[str, Any]) -> str:
        if node.get("type") == "text":
            return node.get("text", "")
        return "".join(_all_text(child) for child in node.get("children", []))

    texts = [_all_text(node) for node in description["root"]["children"]]
    assert any("New" in text for text in texts)
    assert not any("Old" in text for text in texts)


# ── Metadata correction ─────────────────────────────────────────


def test_metadata_correction_moves_track_to_new_artist_task() -> None:
    corrected = _entry(track_id=1, sync_id=42, item_id="same", title="Alpha", artist="New Name")
    old_key = make_artist_key("Old Name")
    new_key = make_artist_key("New Name")
    task = _active_answer(artist="Old Name", artist_key=old_key)
    pointer = _pointer(
        track_key=compute_track_key_for(corrected),
        artist="Old Name",
        sync_id=42,
    )
    # The pointer follows the corrected artist key in this reconcile.
    if old_key < new_key:
        transport = FakeTransport(
            [
                # Old artist active task: all tracks moved away -> resolve.
                _detail_response(task_id=101, version=2),
                _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
                _task_response(task_id=101, status_id=5, category="done", version=3),
                # New artist: recovery lookup then create.
                make_response(200, _user_json()),
                _items_response([]),
                _task_response(task_id=601, version=1),
            ]
        )
    else:
        transport = FakeTransport(
            [
                make_response(200, _user_json()),
                _items_response([]),
                _task_response(task_id=601, version=1),
                _detail_response(task_id=101, version=2),
                _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
                _task_response(task_id=101, status_id=5, category="done", version=3),
            ]
        )
    engine = _make_engine(transport)
    tasks = [task]
    report = engine.reconcile(
        tracks=[corrected], tasks=tasks, pointers=[pointer], trigger=ReconcileTrigger.COMPLETED_RUN
    )
    assert report.resolved == 1
    assert report.created == 1
    assert task.state == TaskState.RESOLVED
    new_task = tasks[-1]
    assert new_task.artist_key == new_key
    assert pointer.artist_key == new_key


# ── Trigger rules ───────────────────────────────────────────────


def test_terminal_episode_is_never_written_even_if_human_reopened_task() -> None:
    task = _active_answer(
        state=TaskState.RESOLVED,
        terminal_at=NOW - timedelta(days=30),
        updated_at=NOW - timedelta(days=30),
        last_status_id=5,
        last_status_category="done",
    )
    transport = FakeTransport([])
    engine = _make_engine(transport)
    # The artist has no unmatched tracks: an old human reopen is simply ignored.
    report = engine.reconcile(tracks=[], tasks=[task], pointers=[])
    assert transport.requests == []
    assert task.state == TaskState.RESOLVED
    assert report.resolved == 0

    # Within cooldown, even with an unmatched track, no GET/reopen/adopt happens.
    task.terminal_at = NOW - timedelta(days=1)
    task.updated_at = NOW - timedelta(days=1)
    entry = _entry(item_id="t1", title="Alpha")
    transport.queue()
    report2 = engine.reconcile(tracks=[entry], tasks=[task], pointers=[])
    assert report2.created == 0
    assert report2.flapping == 1
    assert transport.requests == []


def test_failed_task_is_retried_on_next_reconcile() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    desired = _expected_document(entries)
    task = _active_answer(state=TaskState.FAILED, attempts=1)
    transport = FakeTransport([_detail_response(task_id=101, description_json=desired, version=2)])
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[])
    assert report.unchanged == 1
    assert task.state == TaskState.ACTIVE


def test_artist_title_bounded_to_500_characters() -> None:
    long_artist = "A" * 600
    entries = [_entry(item_id="t1", title="Alpha", artist=long_artist)]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=201, version=1),
        ]
    )
    engine = _make_engine(transport, project_connection_count=2)
    report = engine.reconcile(tracks=entries, tasks=[], pointers=[])
    assert report.created == 1
    create = next(req for req in transport.requests if req.method == "POST")
    title = _request_json(create)["title"]
    assert len(title) <= 500
    assert title.endswith(" (Plex)")


def test_failed_run_never_triggers_reconcile() -> None:
    transport = FakeTransport([])
    engine = _make_engine(transport)
    task = _active_answer()
    report = engine.reconcile(
        tracks=[_entry(item_id="t1", title="Alpha")],
        tasks=[task],
        pointers=[],
        trigger=ReconcileTrigger.COMPLETED_RUN,
        run_status="failed",
    )
    assert report.skipped_reason == "run_not_completed"
    assert transport.requests == []
    assert task.state == TaskState.ACTIVE


def test_manual_push_reconciles_but_warns_when_latest_run_failed() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    desired = _expected_document(entries)
    task = _active_answer(content_hash="stale")
    transport = FakeTransport([_detail_response(task_id=101, description_json=desired, version=2)])
    engine = _make_engine(transport)
    report = engine.reconcile(
        tracks=entries,
        tasks=[task],
        pointers=[],
        trigger=ReconcileTrigger.MANUAL_PUSH,
        run_status="failed",
        latest_run_failed=True,
    )
    assert "latest_run_failed" in report.warnings
    assert report.unchanged == 1
    assert [req.method for req in transport.requests] == ["GET"]


# ── Subtasks ────────────────────────────────────────────────────


def test_subtask_mode_off_records_reason_and_creates_none() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    desired = _expected_document(entries)
    task = _active_answer()
    pointer = _pointer(track_key=compute_track_key_for(entries[0]), unmatched_run_count=5)
    transport = FakeTransport([_detail_response(task_id=101, description_json=desired, version=2)])
    engine = _make_engine(transport, track_subtask_mode="off")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert report.subtasks_created == 0
    assert pointer.subtask_decision_reason == REASON_MODE_OFF
    assert pointer.dispatch_subtask_id is None
    assert [req.method for req in transport.requests] == ["GET"]


def test_subtask_auto_persists_then_creates_once_and_reuses_idempotency() -> None:
    entries = [_entry(item_id="t1", title="Alpha", artist="Example Artist")]
    pointer = _pointer(
        track_key=compute_track_key_for(entries[0]),
        unmatched_run_count=0,
        parent_artist_task_id=None,
    )
    # Reconcile 1: creates parent task; track has 1 unmatched run -> below persistence.
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=701, version=1),
        ]
    )
    engine = _make_engine(
        transport,
        track_subtask_mode="auto",
        subtask_after_runs=2,
    )
    tasks: list[ArtistTaskRecord] = []
    pointers = [pointer]
    report1 = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert report1.created == 1
    assert pointer.unmatched_run_count == 1
    assert pointer.subtask_decision_reason == REASON_BELOW_PERSISTENCE
    assert report1.subtasks_created == 0
    parent_create = next(r for r in transport.requests if r.method == "POST")
    parent_body = _request_json(parent_create)

    # Reconcile 2: count reaches 2 -> creates one subtask after bounded recovery lookup.
    desired_subtask = build_subtask_description(
        track_key=pointer.track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    transport.queue(
        _detail_response(
            task_id=701,
            title=parent_body["title"],
            description_json=parent_body["description_json"],
            custom_fields=parent_body["custom_fields"],
            version=1,
        ),
        _items_response([]),  # subtask recovery lookup
        _task_response(
            task_id=702,
            parent_task_id=701,
            title="Alpha — First Record",
            description_json=desired_subtask,
            status_id=1,
            version=1,
        ),
    )
    report2 = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert pointer.unmatched_run_count == 2
    assert report2.subtasks_created == 1
    assert pointer.dispatch_subtask_id == 702
    assert pointer.subtask_state == SubtaskState.ACTIVE
    subtask_posts = [r for r in transport.requests if r.method == "POST"]
    assert len(subtask_posts) == 2  # parent + subtask
    post_body = _request_json(subtask_posts[1])
    assert post_body["parent_task_id"] == 701
    assert post_body["title"] == "Alpha — First Record"
    assert post_body["custom_fields"]["ampy3"]["kind"] == "subtask"
    assert _header(subtask_posts[1], "Idempotency-Key").startswith("ampy3:subtask:v1:")

    # Reconcile 3: repeated reconcile creates none and writes nothing.
    transport.queue(
        _detail_response(
            task_id=701,
            title=parent_body["title"],
            description_json=parent_body["description_json"],
            custom_fields=parent_body["custom_fields"],
            version=1,
            subtasks=[
                _task_json(
                    task_id=702,
                    parent_task_id=701,
                    title="Alpha — First Record",
                    description_json=desired_subtask,
                    status_id=1,
                    version=1,
                )
            ],
        )
    )
    before = len(transport.requests)
    report3 = engine.reconcile(tracks=entries, tasks=tasks, pointers=pointers)
    assert report3.subtasks_created == 0
    assert report3.subtasks_updated == 0
    assert report3.updated == 0
    assert pointer.subtask_decision_reason == REASON_EXISTS
    assert [r.method for r in transport.requests[before:]] == ["GET"]


def compute_track_key_for(entry: TrackEntry) -> str:
    from src.app.core.integrations.dispatch.grouping import compute_track_key

    key = compute_track_key(
        source=entry.source,
        item_id=entry.item_id,
        title=entry.title,
        artist=entry.artist,
        album=entry.album,
        duration_ms=entry.duration_ms,
    )
    assert key is not None
    return key


def test_subtask_always_respects_cap_and_zero_disables() -> None:
    entries = [
        _entry(track_id=1, item_id="a", title="Alpha"),
        _entry(track_id=2, item_id="b", title="Beta"),
        _entry(track_id=3, item_id="c", title="Gamma"),
    ]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),  # parent recovery lookup
            _task_response(task_id=710, version=1),
            # Subtask recovery lookup + create for Alpha, Beta; third is capped.
            _items_response([]),
            _task_response(task_id=711, parent_task_id=710, version=1),
            _items_response([]),
            _task_response(task_id=712, parent_task_id=710, version=1),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always", max_track_subtasks=2)
    report = engine.reconcile(tracks=entries, tasks=[], pointers=[])
    assert report.created == 1
    assert report.subtasks_created == 2
    assert report.subtasks_capped == 1
    assert len([r for r in transport.requests if r.method == "POST"]) == 3

    # max_track_subtasks=0 disables even in always mode.
    transport_zero = FakeTransport(
        [
            make_response(
                200,
                _user_json(),
            ),
            _items_response([]),
            _task_response(task_id=720, version=1),
        ]
    )
    engine_zero = _make_engine(transport_zero, track_subtask_mode="always", max_track_subtasks=0)
    report_zero = engine_zero.reconcile(tracks=entries[:1], tasks=[], pointers=[])
    assert report_zero.subtasks_created == 0
    assert report_zero.subtasks_capped == 1
    assert len([r for r in transport_zero.requests if r.method == "POST"]) == 1


def test_subtask_resolves_when_track_matches_and_parent_waits_for_all_matches() -> None:
    alpha = _entry(track_id=1, item_id="alpha", title="Alpha")
    beta = _entry(track_id=2, item_id="beta", title="Beta")
    desired_beta = _expected_document([alpha, beta])
    subtask_doc_a = build_subtask_description(
        track_key=compute_track_key_for(alpha),
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    subtask_doc_b = build_subtask_description(
        track_key=compute_track_key_for(beta),
        title="Beta",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    task = _active_answer()
    pointers = [
        _pointer(
            track_key=compute_track_key_for(alpha),
            sync_id=42,
            dispatch_subtask_id=801,
            subtask_state=SubtaskState.ACTIVE,
            subtask_status_id=1,
            subtask_content_hash=subtask_content_hash(subtask_doc_a),
        ),
        _pointer(
            track_key=compute_track_key_for(beta),
            sync_id=42,
            dispatch_subtask_id=802,
            subtask_state=SubtaskState.ACTIVE,
            subtask_status_id=1,
            subtask_content_hash=subtask_content_hash(subtask_doc_b),
        ),
    ]
    subtasks = [
        _task_json(
            task_id=801,
            parent_task_id=101,
            title="Alpha — First Record",
            description_json=subtask_doc_a,
            status_id=1,
            version=1,
        ),
        _task_json(
            task_id=802,
            parent_task_id=101,
            title="Beta — First Record",
            description_json=subtask_doc_b,
            status_id=1,
            version=1,
        ),
    ]
    # Parent block changes (Alpha matched) -> PATCH parent description; subtask 801 resolves.
    alpha_matched = _entry(track_id=1, item_id="alpha", title="Alpha", matched=True)
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_beta,
                version=2,
                subtasks=subtasks,
            ),
            _task_response(task_id=101, version=3),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(
                task_id=801, parent_task_id=101, status_id=5, category="done", version=2
            ),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always", resolve_status_id=5)
    report = engine.reconcile(tracks=[alpha_matched, beta], tasks=[task], pointers=pointers)
    assert report.updated == 1
    assert report.subtasks_resolved == 1
    assert pointers[0].subtask_state == SubtaskState.RESOLVED
    assert pointers[1].subtask_state == SubtaskState.ACTIVE
    assert task.state == TaskState.ACTIVE
    subtask_patches = [
        r for r in transport.requests if r.method == "PATCH" and "/tasks/801" in r.url
    ]
    assert len(subtask_patches) == 1
    parent_patches = [
        r for r in transport.requests if r.method == "PATCH" and "/tasks/101" in r.url
    ]
    assert len(parent_patches) == 1
    assert "status_id" not in _request_json(parent_patches[0])

    # All tracks matched: resolve remaining subtask then parent in one reconcile.
    beta_matched = _entry(track_id=2, item_id="beta", title="Beta", matched=True)
    pointers[0].parent_artist_task_id = 1
    pointers[1].parent_artist_task_id = 1
    desired_empty = document_node()
    # Parent detail description is irrelevant when no tracks remain; markers unused.
    subtasks_after = [
        _task_json(
            task_id=801,
            parent_task_id=101,
            title="Alpha — First Record",
            description_json=subtask_doc_a,
            status_id=5,
            category="done",
            version=2,
        ),
        _task_json(
            task_id=802,
            parent_task_id=101,
            title="Beta — First Record",
            description_json=subtask_doc_b,
            status_id=1,
            version=1,
        ),
    ]
    transport.queue(
        _detail_response(task_id=101, version=3, subtasks=subtasks_after),
        _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
        _task_response(task_id=802, parent_task_id=101, status_id=5, category="done", version=2),
        _task_response(task_id=101, status_id=5, category="done", version=4),
    )
    report2 = engine.reconcile(
        tracks=[alpha_matched, beta_matched], tasks=[task], pointers=pointers
    )
    assert report2.resolved == 1
    assert report2.subtasks_resolved == 1
    assert task.state == TaskState.RESOLVED
    assert pointers[1].subtask_state == SubtaskState.RESOLVED
    del desired_empty


def test_operator_owned_subtask_not_recreated_and_does_not_block_parent() -> None:
    entries = [_entry(track_id=1, item_id="t1", title="Alpha")]
    subtask_doc = build_subtask_description(
        track_key=compute_track_key_for(entries[0]),
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    task = _active_answer()
    pointer = _pointer(
        track_key=compute_track_key_for(entries[0]),
        dispatch_subtask_id=803,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash=subtask_content_hash(subtask_doc),
    )
    # Human closed the subtask (done); engine marks it operator-owned, no recreate.
    desired = _expected_document(entries)
    closed_subtask = _task_json(
        task_id=803,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=subtask_doc,
        status_id=5,
        category="done",
        version=2,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired,
                version=2,
                subtasks=[closed_subtask],
            )
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always", resolve_status_id=5)
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert pointer.subtask_state == SubtaskState.OPERATOR_OWNED
    assert pointer.subtask_decision_reason == REASON_OPERATOR_OWNED
    assert report.subtasks_operator_owned == 1
    assert report.subtasks_created == 0
    assert [r.method for r in transport.requests] == ["GET"]
    assert task.state == TaskState.ACTIVE

    # Next reconcile: no recreate even in always mode.
    transport.queue(
        _detail_response(
            task_id=101,
            description_json=desired,
            version=2,
            subtasks=[closed_subtask],
        )
    )
    before = len(transport.requests)
    report2 = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert report2.subtasks_created == 0
    assert pointer.subtask_decision_reason == REASON_OPERATOR_OWNED
    assert [r.method for r in transport.requests[before:]] == ["GET"]

    # All tracks matched: an operator-owned open subtask does not block parent resolve.
    matched = _entry(track_id=1, item_id="t1", title="Alpha", matched=True)
    open_owned_subtask = _task_json(
        task_id=803,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=subtask_doc,
        status_id=2,
        category="in_progress",
        version=3,
    )
    transport.queue(
        _detail_response(
            task_id=101,
            version=2,
            subtasks=[open_owned_subtask],
        ),
        _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
        _task_response(task_id=101, status_id=5, category="done", version=3),
    )
    report3 = engine.reconcile(tracks=[matched], tasks=[task], pointers=[pointer])
    assert report3.resolved == 1
    assert report3.operator_owned_subtasks_open == 1
    assert task.state == TaskState.RESOLVED
    assert pointer.subtask_state == SubtaskState.OPERATOR_OWNED
    assert not [r for r in transport.requests[-2:] if r.method == "PATCH" and "/tasks/803" in r.url]


def test_subtask_metadata_update_and_operator_move_and_delete() -> None:
    entries = [_entry(track_id=1, item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    task = _active_answer()
    desired = _expected_document(entries)
    pointer = _pointer(
        track_key=track_key,
        dispatch_subtask_id=804,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash="old-hash",
    )
    old_subtask_doc = document_node(paragraph_node("old metadata"))
    subtask = _task_json(
        task_id=804,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=old_subtask_doc,
        status_id=1,
        version=2,
    )
    new_subtask_doc = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    transport = FakeTransport(
        [
            _detail_response(task_id=101, description_json=desired, version=2, subtasks=[subtask]),
            _task_response(task_id=804, parent_task_id=101, status_id=1, version=3),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert report.subtasks_updated == 1
    patch = next(r for r in transport.requests if r.method == "PATCH")
    body = _request_json(patch)
    assert body["description_json"] == new_subtask_doc
    assert body["version"] == 2
    assert "title" not in body
    assert pointer.subtask_content_hash == subtask_content_hash(new_subtask_doc)

    # Human moved the subtask to another non-done column -> still managed.
    moved = _task_json(
        task_id=804,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=new_subtask_doc,
        status_id=2,
        category="in_progress",
        version=4,
    )
    transport.queue(
        _detail_response(task_id=101, description_json=desired, version=2, subtasks=[moved])
    )
    report_moved = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert pointer.subtask_state == SubtaskState.ACTIVE
    assert pointer.subtask_status_id == 2
    assert pointer.subtask_content_hash == subtask_content_hash(new_subtask_doc)
    assert pointer.subtask_last_version == 4
    assert report_moved.subtasks_operator_owned == 0
    assert report_moved.subtasks_updated == 0

    # Human deleted the subtask -> operator-owned, never recreated.
    pointer2 = _pointer(
        track_key=track_key,
        dispatch_subtask_id=805,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash=subtask_content_hash(new_subtask_doc),
    )
    transport.queue(_detail_response(task_id=101, description_json=desired, version=2, subtasks=[]))
    report_deleted = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer2])
    assert pointer2.subtask_state == SubtaskState.OPERATOR_OWNED
    assert report_deleted.subtasks_operator_owned == 1
    assert report_deleted.subtasks_created == 0


def test_subtask_writes_count_against_write_budget() -> None:
    entries = [
        _entry(track_id=1, item_id="a", title="Alpha"),
        _entry(track_id=2, item_id="b", title="Beta"),
    ]
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _items_response([]),
            _task_response(task_id=730, version=1),
            _items_response([]),
            _task_response(task_id=731, parent_task_id=730, version=1),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    budget = WriteBudget(max_artist_writes=5, max_subtask_writes=1)
    report = engine.reconcile(tracks=entries, tasks=[], pointers=[], write_budget=budget)
    assert report.created == 1
    assert report.subtasks_created == 1
    assert report.subtask_writes == 1
    assert budget.subtask_writes == 1
    assert any("subtask_write_budget" in issue for issue in report.issues)


def _subtask_meta(track_key: str, *, episode: int = 1) -> dict[str, Any]:
    return {
        "ampy3": {
            "source": "ampy3",
            "kind": "subtask",
            "connection_id": CONNECTION_ID,
            "target_id": "Plex",
            "artist_key": make_artist_key("Example Artist"),
            "artist_display": "Example Artist",
            "episode": episode,
            "track_key": track_key,
            "canonical_url": "https://ampy3.example/syncs?sync=42&tab=Plex",
            "parent_task_id": 101,
        }
    }


def test_new_episode_failure_does_not_mutate_resolved_terminal() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    terminal_at = NOW - timedelta(days=8)
    terminal = _active_answer(
        state=TaskState.RESOLVED,
        episode=1,
        attempts=3,
        terminal_at=terminal_at,
        updated_at=terminal_at,
        last_status_id=5,
        last_status_category="done",
    )
    pointer = _pointer(
        track_key=compute_track_key_for(entries[0]),
        state=PointerState.MATCHED,
        parent_artist_task_id=None,
        unmatched_run_count=0,
    )
    transport = FakeTransport(
        [
            make_response(200, _user_json()),
            _error(500, "internal_error", "dispatch down"),
        ]
    )
    engine = _make_engine(transport)
    report = engine.reconcile(tracks=entries, tasks=[terminal], pointers=[pointer])

    assert report.connection_error_code == "server_error"
    assert report.connection_error_message == "dispatch down"
    assert report.failed == 1
    assert report.created == 0
    assert terminal.state == TaskState.RESOLVED
    assert terminal.attempts == 3
    assert terminal.terminal_at == terminal_at
    assert terminal.updated_at == terminal_at
    assert terminal.last_status_id == 5
    assert terminal.last_status_category == "done"
    assert "task_failed" not in [event["event"] for event in report.events]


def test_adopted_subtask_stale_description_is_updated_on_next_reconcile() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    task = _active_answer()
    pointer = _pointer(track_key=track_key, unmatched_run_count=2)
    desired_parent = _expected_document(entries)
    desired_subtask = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    stale_subtask = document_node(paragraph_node("stale subtask metadata"))
    meta = _subtask_meta(track_key)
    adopted = _task_json(
        task_id=820,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=stale_subtask,
        custom_fields=meta,
        status_id=1,
        version=1,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_parent,
                version=2,
                subtasks=[adopted],
            ),
            make_response(200, _user_json()),
            _items_response([adopted]),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    first = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert first.subtasks_adopted == 1
    assert pointer.dispatch_subtask_id == 820
    # The adopted hash is the remote stale description, not the desired one.
    stale_hash = description_hash(stale_subtask)
    assert pointer.subtask_content_hash == stale_hash
    assert pointer.subtask_content_hash != subtask_content_hash(desired_subtask)
    assert pointer.track_metadata["subtask_content_hash"] == stale_hash
    assert not [r for r in transport.requests if r.method == "POST"]

    transport.queue(
        _detail_response(
            task_id=101,
            description_json=desired_parent,
            version=2,
            subtasks=[adopted],
        ),
        _task_response(
            task_id=820,
            parent_task_id=101,
            title="Alpha — First Record",
            description_json=desired_subtask,
            status_id=1,
            version=2,
        ),
    )
    second = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert second.subtasks_updated == 1
    desired_hash = subtask_content_hash(desired_subtask)
    assert pointer.subtask_content_hash == desired_hash
    assert pointer.track_metadata["subtask_content_hash"] == desired_hash
    patch = next(r for r in transport.requests if r.method == "PATCH")
    patch_body = _request_json(patch)
    assert patch_body["description_json"] == desired_subtask
    assert patch_body["version"] == 1
    assert "title" not in patch_body


def test_adopted_done_subtask_is_operator_owned_not_active() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    task = _active_answer()
    pointer = _pointer(track_key=track_key, unmatched_run_count=2)
    desired_parent = _expected_document(entries)
    meta = _subtask_meta(track_key)
    done_subtask_doc = document_node(paragraph_node("done remote subtask"))
    adopted_done = _task_json(
        task_id=821,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=done_subtask_doc,
        custom_fields=meta,
        status_id=5,
        category="done",
        version=1,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_parent,
                version=2,
                subtasks=[adopted_done],
            ),
            make_response(200, _user_json()),
            _items_response([adopted_done]),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert pointer.dispatch_subtask_id == 821
    assert pointer.subtask_state == SubtaskState.OPERATOR_OWNED
    assert pointer.subtask_decision_reason == REASON_OPERATOR_OWNED
    assert report.subtasks_operator_owned == 1
    assert report.subtasks_created == 0
    assert pointer.subtask_content_hash == description_hash(done_subtask_doc)

    transport.queue(
        _detail_response(
            task_id=101,
            description_json=desired_parent,
            version=2,
            subtasks=[adopted_done],
        )
    )
    before = len(transport.requests)
    second = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert second.subtasks_created == 0
    assert pointer.subtask_state == SubtaskState.OPERATOR_OWNED
    assert [r.method for r in transport.requests[before:]] == ["GET"]


def test_parent_auto_resolve_not_blocked_by_deferred_subtask_budget() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    task = _active_answer()
    pointer = _pointer(
        track_key=track_key,
        dispatch_subtask_id=830,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
    )
    subtask_doc = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    subtask = _task_json(
        task_id=830,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=subtask_doc,
        status_id=1,
        version=1,
    )
    transport = FakeTransport(
        [
            _detail_response(task_id=101, version=2, subtasks=[subtask]),
            _statuses_response((1, "todo", "Todo"), (5, "done", "Done")),
            _task_response(task_id=101, status_id=5, category="done", version=3),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always", resolve_status_id=5)
    budget = WriteBudget(max_artist_writes=1, max_subtask_writes=0)
    matched = _entry(item_id="t1", title="Alpha", matched=True)
    report = engine.reconcile(
        tracks=[matched], tasks=[task], pointers=[pointer], write_budget=budget
    )
    assert report.resolved == 1
    assert task.state == TaskState.RESOLVED
    assert report.deferred >= 1
    assert "subtask_write_budget" in report.issues
    assert "subtask_resolve_deferred" in report.warnings
    assert pointer.subtask_state == SubtaskState.ACTIVE
    assert not [r for r in transport.requests if r.method == "PATCH" and "/tasks/830" in r.url]
    parent_patches = [r for r in transport.requests if r.method == "PATCH"]
    assert len(parent_patches) == 1
    assert "/tasks/101" in parent_patches[0].url


def test_abandon_preserves_suppressed_pointers_across_reconnect() -> None:
    old_track = _entry(track_id=1, item_id="old", title="Old")
    other_track = _entry(track_id=2, item_id="other", title="Other")
    terminal_at = NOW - timedelta(days=8)
    task = _active_answer(
        state=TaskState.CLOSED_EXTERNALLY,
        terminal_at=terminal_at,
        updated_at=terminal_at,
        last_status_id=5,
        last_status_category="done",
    )
    suppressed = _pointer(
        track_key=compute_track_key_for(old_track),
        state=PointerState.SUPPRESSED,
        parent_artist_task_id=1,
    )
    active_pointer = _pointer(
        track_key=compute_track_key_for(other_track),
        state=PointerState.UNMATCHED,
        parent_artist_task_id=1,
    )
    transport = FakeTransport([])
    engine = _make_engine(transport)
    report = engine.reconcile(
        tracks=[old_track, other_track],
        tasks=[task],
        pointers=[suppressed, active_pointer],
        connection_active=False,
    )
    assert report.abandoned == 0
    assert task.state == TaskState.CLOSED_EXTERNALLY
    assert suppressed.state == PointerState.SUPPRESSED
    assert active_pointer.state == PointerState.ABANDONED
    assert transport.requests == []

    # Re-enable: suppressed memory survives, so the suppressed track is not resurrected.
    transport2 = FakeTransport([])
    engine2 = _make_engine(transport2)
    reenabled = engine2.reconcile(
        tracks=[old_track], tasks=[task], pointers=[suppressed, active_pointer]
    )
    assert reenabled.created == 0
    assert suppressed.state == PointerState.SUPPRESSED
    assert transport2.requests == []


def test_pointer_bookkeeping_round_trips_through_reserved_metadata() -> None:
    pointer = _pointer(
        track_key="ampy3-track:v1:rt",
        dispatch_subtask_id=840,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash="hash-a",
        subtask_last_version=4,
        track_metadata={"title": "Source title", "subtask_status_id": 99},
    )
    pointer.write_bookkeeping_to_metadata()
    assert pointer.track_metadata["title"] == "Source title"
    assert pointer.track_metadata["subtask_status_id"] == 1
    assert pointer.track_metadata["subtask_content_hash"] == "hash-a"
    assert pointer.track_metadata["subtask_last_version"] == 4

    restored = TrackPointerRecord(
        connection_id=pointer.connection_id,
        sync_id=pointer.sync_id,
        track_key=pointer.track_key,
        artist_key=pointer.artist_key,
        track_metadata=dict(pointer.track_metadata),
        dispatch_subtask_id=840,
        subtask_state=SubtaskState.ACTIVE,
    )
    assert restored.subtask_status_id is None
    assert restored.subtask_content_hash is None
    assert restored.subtask_last_version is None
    restored.load_bookkeeping_from_metadata()
    assert restored.subtask_status_id == 1
    assert restored.subtask_content_hash == "hash-a"
    assert restored.subtask_last_version == 4

    pointer.subtask_status_id = None
    pointer.subtask_content_hash = None
    pointer.subtask_last_version = None
    pointer.write_bookkeeping_to_metadata()
    assert all(key not in pointer.track_metadata for key in RESERVED_TRACK_METADATA_KEYS)
    assert pointer.track_metadata["title"] == "Source title"


def test_reserved_metadata_hydrates_on_reload_and_accepts_moved_subtask() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    task = _active_answer()
    pointer = TrackPointerRecord(
        connection_id=CONNECTION_ID,
        sync_id=42,
        track_key=track_key,
        artist_key=make_artist_key("Example Artist"),
        artist_display="Example Artist",
        track_metadata={
            "title": "Old title",
            "subtask_status_id": 1,
            "subtask_content_hash": "old-hash",
            "subtask_last_version": 2,
        },
        state=PointerState.UNMATCHED,
        unmatched_run_count=1,
        parent_artist_task_id=1,
        dispatch_subtask_id=841,
        subtask_state=SubtaskState.ACTIVE,
    )
    desired_parent = _expected_document(entries)
    desired_subtask = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    moved_subtask = _task_json(
        task_id=841,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=document_node(paragraph_node("stale")),
        status_id=2,
        category="in_progress",
        version=4,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_parent,
                version=2,
                subtasks=[moved_subtask],
            ),
            _task_response(
                task_id=841,
                parent_task_id=101,
                description_json=desired_subtask,
                status_id=2,
                category="in_progress",
                version=5,
            ),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert pointer.subtask_status_id == 2
    assert pointer.subtask_state == SubtaskState.ACTIVE
    assert report.subtasks_operator_owned == 0
    assert report.subtasks_updated == 1
    assert pointer.track_metadata["title"] == "Alpha"
    assert pointer.track_metadata["subtask_status_id"] == 2
    assert pointer.track_metadata["subtask_content_hash"] == subtask_content_hash(desired_subtask)
    assert pointer.track_metadata["subtask_last_version"] == 5
    assert [r.method for r in transport.requests] == ["GET", "PATCH"]


def test_attach_pointers_to_task_and_reloaded_task_id_ownership() -> None:
    entries = [_entry(item_id="t1", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    desired_parent = _expected_document(entries)
    desired_subtask_doc = build_subtask_description(
        track_key=track_key,
        title="Alpha",
        artist="Example Artist",
        album="First Record",
        playlist_name="Morning Mix",
        sync_id=42,
        target_id="Plex",
        app_url=APP_URL,
        duration_ms=180_000,
    )
    pointer = _pointer(
        track_key=track_key,
        parent_artist_task_id=None,
        dispatch_subtask_id=842,
        subtask_state=SubtaskState.ACTIVE,
        subtask_status_id=1,
        subtask_content_hash=subtask_content_hash(desired_subtask_doc),
        subtask_last_version=1,
    )
    task = _active_answer(id=55, dispatch_task_id=101)
    subtask = _task_json(
        task_id=842,
        parent_task_id=101,
        title="Alpha — First Record",
        description_json=desired_subtask_doc,
        status_id=1,
        version=1,
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired_parent,
                version=2,
                subtasks=[subtask],
            )
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert report.operator_owned == 0
    assert task.state == TaskState.ACTIVE
    assert report.unchanged == 1
    assert pointer.subtask_state == SubtaskState.ACTIVE
    assert [r.method for r in transport.requests] == ["GET"]
    assert pointer.track_metadata["subtask_status_id"] == 1
    assert pointer.track_metadata["subtask_content_hash"] == subtask_content_hash(
        desired_subtask_doc
    )
    assert pointer.track_metadata["subtask_last_version"] == 1

    # Explicit Task 9 helper attaches DB-assigned ids after flush.
    task2 = _active_answer(id=None, dispatch_task_id=101)
    p2 = _pointer(track_key=track_key, parent_artist_task_id=None)
    assert attach_pointers_to_task(task2, 77, [p2]) == 1
    assert task2.id == 77
    assert p2.parent_artist_task_id == 77
    assert attach_pointers_to_task(task2, 77, [p2]) == 0
    suppressed = _pointer(
        track_key=track_key, parent_artist_task_id=None, state=PointerState.SUPPRESSED
    )
    assert attach_pointers_to_task(task2, 79, [suppressed]) == 0
    assert suppressed.parent_artist_task_id is None


def test_subtask_recovery_adopts_and_surfaces_duplicates() -> None:
    entries = [_entry(track_id=1, item_id="a", title="Alpha")]
    track_key = compute_track_key_for(entries[0])
    meta = {
        "ampy3": {
            "source": "ampy3",
            "kind": "subtask",
            "connection_id": CONNECTION_ID,
            "target_id": "Plex",
            "artist_key": make_artist_key("Example Artist"),
            "artist_display": "Example Artist",
            "episode": 1,
            "track_key": track_key,
            "canonical_url": "https://ampy3.example/syncs?sync=42&tab=Plex",
            "parent_task_id": 101,
        }
    }
    assert meta["ampy3"]["track_key"] == track_key
    task = _active_answer()
    pointer = _pointer(track_key=track_key, unmatched_run_count=2, parent_artist_task_id=None)
    desired = _expected_document(entries)
    older = _task_json(
        task_id=811, parent_task_id=101, custom_fields=meta, created_at="2026-12-01T00:00:00Z"
    )
    newer = _task_json(
        task_id=812, parent_task_id=101, custom_fields=meta, created_at="2026-12-02T00:00:00Z"
    )
    transport = FakeTransport(
        [
            _detail_response(
                task_id=101,
                description_json=desired,
                version=2,
                subtasks=[older],
            ),
            make_response(200, _user_json()),
            _items_response([newer, older]),
        ]
    )
    engine = _make_engine(transport, track_subtask_mode="always")
    report = engine.reconcile(tracks=entries, tasks=[task], pointers=[pointer])
    assert pointer.dispatch_subtask_id == 811
    assert report.duplicate_tasks == 1
    assert "duplicate tasks detected" in report.warnings
    assert report.subtasks_created == 0
    assert not [r for r in transport.requests if r.method == "POST"]
    assert not [r for r in transport.requests if r.method == "DELETE"]
