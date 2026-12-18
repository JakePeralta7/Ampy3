"""Dispatch reconcile state machine.

Pure orchestration over records projected from Ampy3's Dispatch tables and a
``dispatch-client`` instance (tests use a fake transport). The engine owns the
product rules: identity/grouping, threshold, managed-block updates, subtask
policy, auto-resolve, ownership/conflict handling and the cooldown state
machine. It performs no database access and Task 9 persists the mutated
records.

Task 9 persistence contract
---------------------------
* ``ArtistTaskRecord`` maps 1:1 to ``dispatch_artist_task`` (``id`` is the
  local DB PK; leave it ``None`` during creation). ``dispatch_task_id`` is the
  remote Dispatch task id and is always available after create/adopt.
* After inserting a newly created/adopted task row, call
  :func:`attach_pointers_to_task` with the assigned DB ``task.id`` so every
  pointer created for that episode gets ``parent_artist_task_id = task.id``.
  While a pointer still has ``parent_artist_task_id IS NULL``,
  ``_pointers_for_task`` treats it as owned by the connection/target's live
  task for the same ``artist_key`` (so a reload between attach steps cannot
  turn managed subtasks into human subtasks).
* ``TrackPointerRecord`` maps to ``dispatch_track_pointer``. The DB has no
  dedicated columns for subtask move/update bookkeeping, so reserved keys
  ``subtask_status_id``, ``subtask_content_hash`` and
  ``subtask_last_version`` live inside ``track_metadata``. Call
  ``pointer.write_bookkeeping_to_metadata()`` before writing the row and
  ``pointer.load_bookkeeping_from_metadata()`` after reading it (the engine
  calls both automatically); the reserved keys survive source-metadata
  refreshes and are removed when a new episode resets the subtask.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from dispatch_client import (
    AuthenticationError,
    DispatchClient,
    DispatchClientError,
    IdempotencyInProgressError,
    NotFoundError,
    PermissionDeniedError,
    TransportError,
    VersionConflictError,
)
from dispatch_client.models.tasks import TaskCreate, TaskPatch

from src.app.core.integrations.dispatch.grouping import (
    ArtistGroup,
    GroupedTrack,
    TrackEntry,
    compute_track_key,
    group_unmatched_tracks,
    make_artist_key,
)
from src.app.core.integrations.dispatch.managed_block import (
    MAX_LINES,
    ContentConflictError,
    ManagedBlockContent,
    build_initial_description,
    build_managed_content,
    canonical_link,
    clean_text,
    description_hash,
    extract_managed_content,
    find_managed_block,
    order_tracks,
    replace_managed_content,
    syncs_view_link,
)
from src.app.core.integrations.dispatch.subtasks import (
    REASON_CAP_REACHED,
    REASON_EXISTS,
    REASON_OPERATOR_OWNED,
    build_subtask_description,
    decide_subtask,
    subtask_content_hash,
    subtask_custom_fields,
    subtask_idempotency_key,
    subtask_title,
)

if TYPE_CHECKING:
    from src.app.core.integrations.dispatch.config import DispatchConnectionConfig

COOLDOWN_DAYS = 7
NON_DONE_TASK_CATEGORIES = frozenset({"todo", "in_progress"})
RESOLVE_UNAVAILABLE_PROMPT = "choose a done status in Ampy3 Settings"


class TaskState(StrEnum):
    ACTIVE = "active"
    RESOLVED = "resolved"
    CLOSED_EXTERNALLY = "closed_externally"
    OPERATOR_OWNED = "operator_owned"
    DELETED_EXTERNALLY = "deleted_externally"
    FAILED = "failed"
    ABANDONED = "abandoned"
    SUPPRESSED = "suppressed"


class PointerState(StrEnum):
    UNMATCHED = "unmatched"
    MATCHED = "matched"
    REAPPEARED = "reappeared"
    SOURCE_REMOVED = "source_removed"
    UNSTABLE = "unstable"
    SUPPRESSED = "suppressed"
    FLAPPING = "flapping"
    OPERATOR_OWNED = "operator_owned"
    ABANDONED = "abandoned"


class SubtaskState(StrEnum):
    ACTIVE = "active"
    RESOLVED = "resolved"
    OPERATOR_OWNED = "operator_owned"
    ABANDONED = "abandoned"


class ReconcileTrigger(StrEnum):
    COMPLETED_RUN = "completed_run"
    MANUAL_PUSH = "manual_push"


LIVE_TASK_STATES = frozenset({TaskState.ACTIVE, TaskState.FAILED})
TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.RESOLVED,
        TaskState.CLOSED_EXTERNALLY,
        TaskState.DELETED_EXTERNALLY,
        TaskState.SUPPRESSED,
        TaskState.ABANDONED,
    }
)
SUPPRESSING_TERMINAL_STATES = frozenset(
    {
        TaskState.CLOSED_EXTERNALLY,
        TaskState.DELETED_EXTERNALLY,
        TaskState.SUPPRESSED,
    }
)
ABANDONABLE_TASK_STATES = frozenset({TaskState.ACTIVE, TaskState.FAILED, TaskState.OPERATOR_OWNED})
# Reserved keys inside ``TrackPointerRecord.track_metadata`` so Task 9 can
# round-trip subtask move/update bookkeeping through the existing JSON column.
RESERVED_TRACK_METADATA_KEYS = (
    "subtask_status_id",
    "subtask_content_hash",
    "subtask_last_version",
)


@dataclass
class ArtistTaskRecord:
    """Pure projection of one ``dispatch_artist_task`` row."""

    connection_id: int
    project_id: int
    artist_key: str
    artist_display: str
    episode: int = 1
    id: int | None = None
    dispatch_task_id: int | None = None
    dispatch_task_key: str | None = None
    last_status_id: int | None = None
    last_status_category: str | None = None
    last_task_version: int | None = None
    content_hash: str | None = None
    state: str = "active"
    listed_count: int = 0
    correlation_id: str | None = None
    attempts: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    terminal_at: datetime | None = None


@dataclass
class TrackPointerRecord:
    """Pure projection of one ``dispatch_track_pointer`` row."""

    connection_id: int
    sync_id: int
    track_key: str
    artist_key: str
    artist_display: str = ""
    track_metadata: dict[str, Any] = field(default_factory=dict)
    state: str = "unmatched"
    unmatched_run_count: int = 0
    parent_artist_task_id: int | None = None
    dispatch_subtask_id: int | None = None
    subtask_state: str | None = None
    subtask_decision_reason: str | None = None
    # Subtask bookkeeping with no dedicated DB column: persisted as reserved
    # keys inside ``track_metadata`` (see RESERVED_TRACK_METADATA_KEYS and the
    # write/load helpers below).
    subtask_status_id: int | None = None
    subtask_content_hash: str | None = None
    subtask_last_version: int | None = None
    id: int | None = None

    def write_bookkeeping_to_metadata(self) -> None:
        """Mirror the reserved subtask bookkeeping fields into ``track_metadata``."""
        meta = dict(self.track_metadata or {})
        for key in RESERVED_TRACK_METADATA_KEYS:
            value = getattr(self, key)
            if value is None:
                meta.pop(key, None)
            else:
                meta[key] = value
        self.track_metadata = meta

    def load_bookkeeping_from_metadata(self) -> None:
        """Hydrate missing subtask bookkeeping fields from reserved metadata keys."""
        meta = self.track_metadata or {}
        for key in RESERVED_TRACK_METADATA_KEYS:
            if getattr(self, key) is None and meta.get(key) is not None:
                setattr(self, key, meta[key])


def attach_pointers_to_task(
    task: ArtistTaskRecord, task_id: int, pointers: Sequence[TrackPointerRecord]
) -> int:
    """Bind pointers created for *task* to the DB-assigned ``task.id``.

    Task 9 calls this immediately after flushing a newly created/adopted
    ``dispatch_artist_task`` row. Only non-suppressed, non-abandoned pointers
    for the same connection and artist with no parent or the same parent are
    attached; returns the number of pointers attached.
    """
    task.id = task_id if task.id is None else task.id
    attached = 0
    for pointer in pointers:
        if pointer.connection_id != task.connection_id:
            continue
        if pointer.artist_key != task.artist_key:
            continue
        if pointer.state in (PointerState.SUPPRESSED, PointerState.ABANDONED):
            continue
        if pointer.parent_artist_task_id not in (None, task.id):
            continue
        if pointer.parent_artist_task_id != task.id:
            pointer.parent_artist_task_id = task.id
            attached += 1
    return attached


@dataclass
class WriteBudget:
    """Per-delivery write caps; subtask writes are counted separately."""

    max_artist_writes: int | None = None
    max_subtask_writes: int | None = None
    max_artist_creations: int | None = None
    artist_writes: int = 0
    subtask_writes: int = 0
    artist_creations: int = 0

    def can_artist(self) -> bool:
        return self.max_artist_writes is None or self.artist_writes < self.max_artist_writes

    def can_subtask(self) -> bool:
        return self.max_subtask_writes is None or self.subtask_writes < self.max_subtask_writes

    def can_create(self) -> bool:
        return (
            self.max_artist_creations is None or self.artist_creations < self.max_artist_creations
        )

    def reserve_artist(self) -> bool:
        if not self.can_artist():
            return False
        self.artist_writes += 1
        return True

    def reserve_subtask(self) -> bool:
        if not self.can_subtask():
            return False
        self.subtask_writes += 1
        return True

    def record_creation(self) -> None:
        self.artist_creations += 1


@dataclass(frozen=True, slots=True)
class ResolveTarget:
    status_id: int | None
    available: bool
    reason: str | None = None
    explanation: str | None = None
    prompt: str | None = None


@dataclass
class ReconcileReport:
    """Counts and visible outcomes for one reconcile delivery."""

    artists_scanned: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    resolved: int = 0
    closed_externally: int = 0
    operator_owned: int = 0
    skipped_operator_owned: int = 0
    deleted_externally: int = 0
    failed: int = 0
    abandoned: int = 0
    suppressed: int = 0
    flapping: int = 0
    below_threshold: int = 0
    below_threshold_tracks: int = 0
    missing_artist: int = 0
    missing_artist_sync_ids: list[int] = field(default_factory=list)
    unstable: int = 0
    unstable_sync_ids: list[int] = field(default_factory=list)
    content_conflicts: int = 0
    deferred: int = 0
    duplicate_tasks: int = 0
    adopted: int = 0
    resolve_unavailable: int = 0
    subtasks_created: int = 0
    subtasks_adopted: int = 0
    subtasks_updated: int = 0
    subtasks_resolved: int = 0
    subtasks_operator_owned: int = 0
    subtasks_capped: int = 0
    operator_owned_subtasks_open: int = 0
    artist_writes: int = 0
    subtask_writes: int = 0
    warnings: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    connection_error_code: str | None = None
    connection_error_message: str | None = None
    connection_error_status: int | None = None
    connection_error_retry_after: float | None = None
    skipped_reason: str | None = None


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _category(obj: Any) -> str:
    return str(_field(obj, "category", "") or "")


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _event(report: ReconcileReport, event: str, **details: Any) -> None:
    report.events.append({"event": event, **details})


def select_resolve_status(
    statuses: Sequence[Any],
    *,
    configured_status_id: int | None,
    project_id: int,
) -> ResolveTarget:
    """Pick the done-category status; never create one and never guess when ambiguous."""
    project_statuses = [
        status for status in statuses if _field(status, "project_id", project_id) == project_id
    ]
    if configured_status_id is not None:
        match = next(
            (status for status in project_statuses if _field(status, "id") == configured_status_id),
            None,
        )
        if match is None:
            return ResolveTarget(
                None,
                False,
                "configured_status_missing",
                "The configured resolve status does not exist in this Dispatch project; "
                "resolve is disabled. Choose a done status in Ampy3 Settings.",
                RESOLVE_UNAVAILABLE_PROMPT,
            )
        if str(_field(match, "category", "")) != "done":
            return ResolveTarget(
                None,
                False,
                "resolve_status_recategorized",
                "The configured resolve status is no longer in the done category; "
                "resolve is disabled. Choose a done status in Ampy3 Settings.",
                RESOLVE_UNAVAILABLE_PROMPT,
            )
        return ResolveTarget(configured_status_id, True)

    done = [status for status in project_statuses if str(_field(status, "category", "")) == "done"]
    if len(done) == 1:
        return ResolveTarget(int(_field(done[0], "id")), True)
    return ResolveTarget(
        None,
        False,
        "resolve_unavailable",
        "This project does not have exactly one done-category status; choose one in "
        "Ampy3 Settings to enable automatic resolve.",
        RESOLVE_UNAVAILABLE_PROMPT,
    )


class ReconcileEngine:
    """State machine against a Dispatch client; records are mutated in place."""

    def __init__(
        self,
        client: DispatchClient,
        *,
        config: DispatchConnectionConfig,
        connection_id: int,
        target_id: str,
        app_url: str,
        target_display: str | None = None,
        project_connection_count: int = 1,
        clock: Callable[[], datetime] | None = None,
        cooldown_days: int = COOLDOWN_DAYS,
        owner_user_id: int | None = None,
    ) -> None:
        self._client = client
        self._config = config
        self._connection_id = connection_id
        self._target_id = target_id
        self._target_display = target_display or target_id
        self._app_url = app_url
        self._project_connection_count = project_connection_count
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cooldown = timedelta(days=cooldown_days)
        self._owner_user_id = owner_user_id
        self._resolve_target_cache: ResolveTarget | None = None
        self._subtask_map: dict[int, Any] = {}
        # Pointer objects first materialised during the current reconcile run;
        # they must never be treated as prior suppression memory.
        self._created_pointer_ids: set[int] = set()

    # ── Public entry point ───────────────────────────────────────

    def reconcile(
        self,
        *,
        tracks: Sequence[TrackEntry],
        tasks: list[ArtistTaskRecord],
        pointers: list[TrackPointerRecord],
        trigger: ReconcileTrigger | str = ReconcileTrigger.COMPLETED_RUN,
        run_status: str | None = "completed",
        latest_run_failed: bool = False,
        connection_active: bool = True,
        write_budget: WriteBudget | None = None,
    ) -> ReconcileReport:
        """
        Reconcile one connection/target.

        ``tracks`` are the current eligible playlist rows (matched and
        unmatched); ``tasks`` and ``pointers`` are mutated in place. Only a
        completed run or an explicit manual push may reconcile.
        """
        report = ReconcileReport()
        trigger = ReconcileTrigger(trigger)
        now = _utc(self._clock())
        assert now is not None
        self._resolve_target_cache = None
        self._created_pointer_ids = set()

        if trigger is ReconcileTrigger.COMPLETED_RUN and run_status != "completed":
            report.skipped_reason = "run_not_completed"
            return report
        if trigger is ReconcileTrigger.MANUAL_PUSH and latest_run_failed:
            report.warnings.append("latest_run_failed")

        conn_tasks = [
            task
            for task in tasks
            if task.connection_id == self._connection_id
            and task.project_id == self._config.project_id
        ]
        conn_pointers = [p for p in pointers if p.connection_id == self._connection_id]
        for pointer in conn_pointers:
            pointer.load_bookkeeping_from_metadata()
            if pointer.id is None and pointer.parent_artist_task_id is None:
                # An unattached in-memory pointer passed in for this run is a
                # same-delivery new track, not prior suppression memory.
                self._created_pointer_ids.add(id(pointer))

        if not connection_active:
            self._abandon_all(conn_tasks, conn_pointers, report, now)
            return report

        grouping = group_unmatched_tracks(tracks)
        report.missing_artist = grouping.missing_artist
        report.missing_artist_sync_ids = list(grouping.missing_artist_sync_ids)
        report.unstable = grouping.unstable
        report.unstable_sync_ids = list(grouping.unstable_sync_ids)

        observed: dict[tuple[int, str], TrackEntry] = {}
        entry_keys: dict[int, str] = {}
        for index, entry in enumerate(tracks):
            key = compute_track_key(
                source=entry.source,
                item_id=entry.item_id,
                title=entry.title,
                artist=entry.artist,
                album=entry.album,
                duration_ms=entry.duration_ms,
            )
            if key is None:
                continue
            observed[(entry.sync_id, key)] = entry
            entry_keys[index] = key

        pointer_by_key = {(p.sync_id, p.track_key): p for p in conn_pointers}
        previously_matched = {p.track_key for p in conn_pointers if p.state == PointerState.MATCHED}

        # Mark matched/removed pointers first. Suppressed/abandoned pointers
        # are immutable suppression/retention memory: refreshing their
        # metadata would bump updated_at and defeat retention pruning.
        for pointer in conn_pointers:
            if pointer.state in (PointerState.SUPPRESSED, PointerState.ABANDONED):
                continue
            entry = observed.get((pointer.sync_id, pointer.track_key))
            if entry is not None:
                if entry.matched:
                    pointer.state = PointerState.MATCHED
                    pointer.unmatched_run_count = 0
                if not entry.matched:
                    artist_key = make_artist_key(entry.artist)
                    if artist_key is not None:
                        pointer.artist_key = artist_key
                        pointer.artist_display = (entry.artist or "").strip()[:255]
                        pointer.track_metadata = self._merge_track_metadata(
                            pointer.track_metadata, entry
                        )
            else:
                pointer.state = PointerState.SOURCE_REMOVED
                pointer.unmatched_run_count = 0

        reappeared_keys: set[str] = set()
        count_run = trigger is ReconcileTrigger.COMPLETED_RUN
        for index, entry in enumerate(tracks):
            if entry.matched:
                continue
            key = entry_keys.get(index)
            if key is None:
                continue
            artist_key = make_artist_key(entry.artist)
            if artist_key is None:
                continue
            pointer = pointer_by_key.get((entry.sync_id, key))
            if pointer is None:
                pointer = TrackPointerRecord(
                    connection_id=self._connection_id,
                    sync_id=entry.sync_id,
                    track_key=key,
                    artist_key=artist_key,
                    artist_display=(entry.artist or "").strip()[:255],
                    state=PointerState.UNMATCHED,
                )
                pointers.append(pointer)
                conn_pointers.append(pointer)
                pointer_by_key[(entry.sync_id, key)] = pointer
                self._created_pointer_ids.add(id(pointer))
            elif pointer.state in (PointerState.SUPPRESSED, PointerState.ABANDONED):
                continue
            was_matched = pointer.state in (PointerState.MATCHED, PointerState.REAPPEARED)
            if was_matched or key in previously_matched:
                reappeared_keys.add(key)
            pointer.artist_key = artist_key
            pointer.artist_display = (entry.artist or "").strip()[:255]
            pointer.track_metadata = self._merge_track_metadata(pointer.track_metadata, entry)
            if pointer.state == PointerState.SUPPRESSED:
                continue
            if pointer.state == PointerState.FLAPPING:
                if count_run:
                    pointer.unmatched_run_count += 1
                continue
            if count_run:
                pointer.unmatched_run_count += 1
            pointer.state = PointerState.REAPPEARED if was_matched else PointerState.UNMATCHED

        suppressed_keys = {p.track_key for p in conn_pointers if p.state == PointerState.SUPPRESSED}
        artist_groups: list[ArtistGroup] = []
        for group in grouping.artists:
            tracks_filtered = tuple(
                replace(track, reappeared=track.track_key in reappeared_keys)
                for track in group.tracks
                if track.track_key not in suppressed_keys
            )
            if tracks_filtered:
                artist_groups.append(replace(group, tracks=tracks_filtered))
        groups_by_artist = {group.artist_key: group for group in artist_groups}

        tasks_by_artist: dict[str, list[ArtistTaskRecord]] = defaultdict(list)
        for task in conn_tasks:
            tasks_by_artist[task.artist_key].append(task)

        artists = sorted(set(groups_by_artist) | set(tasks_by_artist))
        for artist_key in artists:
            group = groups_by_artist.get(artist_key)
            group_tracks = list(group.tracks) if group is not None else []
            artist_tasks = tasks_by_artist.get(artist_key, [])
            live_tasks = [task for task in artist_tasks if task.state in LIVE_TASK_STATES]
            live_task = max(live_tasks, key=lambda task: task.episode) if live_tasks else None
            operator_task = next(
                (task for task in artist_tasks if task.state == TaskState.OPERATOR_OWNED),
                None,
            )
            terminal_tasks = [task for task in artist_tasks if task.state in TERMINAL_TASK_STATES]
            report.artists_scanned += 1
            try:
                if live_task is not None:
                    self._reconcile_active(
                        task=live_task,
                        tracks=group_tracks,
                        pointers=conn_pointers,
                        report=report,
                        budget=write_budget,
                        now=now,
                    )
                elif operator_task is not None:
                    report.skipped_operator_owned += 1
                    if group_tracks:
                        for track in group_tracks:
                            for pointer in conn_pointers:
                                if pointer.track_key != track.track_key:
                                    continue
                                if pointer.state not in (
                                    PointerState.SUPPRESSED,
                                    PointerState.ABANDONED,
                                ):
                                    pointer.state = PointerState.OPERATOR_OWNED
                elif terminal_tasks and group_tracks:
                    latest_terminal = max(
                        terminal_tasks,
                        key=lambda task: (task.episode, task.id or 0),
                    )
                    self._handle_terminal_episode(
                        terminal=latest_terminal,
                        group=replace(
                            group
                            if group is not None
                            else ArtistGroup(
                                artist_key=artist_key,
                                artist_display=group_tracks[0].artist,
                                tracks=tuple(group_tracks),
                            ),
                            tracks=tuple(group_tracks),
                        ),
                        tasks=tasks,
                        pointers=conn_pointers,
                        report=report,
                        budget=write_budget,
                        now=now,
                    )
                elif group_tracks:
                    self._handle_new_artist(
                        artist_key=artist_key,
                        artist_display=group.artist_display if group else group_tracks[0].artist,
                        tracks=group_tracks,
                        episode=1,
                        tasks=tasks,
                        pointers=conn_pointers,
                        report=report,
                        budget=write_budget,
                        now=now,
                    )
            except DispatchClientError as exc:
                # Terminal episodes are immutable: a failure while creating a
                # new episode after cooldown records a connection error but
                # never rewrites resolved/closed/deleted/abandoned history.
                if live_task is not None:
                    self._mark_failed(live_task, exc, report, now)
                else:
                    self._record_connection_error(exc, report)
                    report.failed += 1
                break
            if report.connection_error_code is not None:
                break
        return report

    # ── Record helpers ───────────────────────────────────────────

    @staticmethod
    def _track_metadata(entry: TrackEntry) -> dict[str, Any]:
        return {
            "sync_id": entry.sync_id,
            "playlist_track_id": entry.playlist_track_id,
            "playlist_name": entry.playlist_name,
            "position": entry.position,
            "title": entry.title or "",
            "artist": entry.artist or "",
            "album": entry.album or "",
            "duration_ms": entry.duration_ms,
            "item_id": entry.item_id,
        }

    @staticmethod
    def _merge_track_metadata(existing: dict[str, Any] | None, entry: TrackEntry) -> dict[str, Any]:
        merged = ReconcileEngine._track_metadata(entry)
        existing = existing or {}
        for key in RESERVED_TRACK_METADATA_KEYS:
            if key in existing:
                merged[key] = existing[key]
        return merged

    @staticmethod
    def _pointers_for_task(
        pointers: Sequence[TrackPointerRecord], task: ArtistTaskRecord
    ) -> list[TrackPointerRecord]:
        owned: list[TrackPointerRecord] = []
        for pointer in pointers:
            if pointer.connection_id != task.connection_id:
                continue
            if pointer.artist_key != task.artist_key:
                continue
            if task.id is not None:
                if pointer.parent_artist_task_id == task.id:
                    owned.append(pointer)
                elif (
                    pointer.parent_artist_task_id is None
                    and task.state in LIVE_TASK_STATES
                    and pointer.state not in (PointerState.SUPPRESSED, PointerState.ABANDONED)
                ):
                    # Newly created rows may not have been attached yet after a
                    # Task 9 reload/id assignment; the live task owns them.
                    owned.append(pointer)
            else:
                if (
                    pointer.parent_artist_task_id is None
                    and pointer.artist_key == task.artist_key
                    and pointer.state != PointerState.SUPPRESSED
                ):
                    owned.append(pointer)
        return owned

    @staticmethod
    def _task_metadata(pointers: Sequence[TrackPointerRecord], track_key: str) -> dict[str, Any]:
        for pointer in pointers:
            if pointer.track_key == track_key and pointer.track_metadata:
                return dict(pointer.track_metadata)
        return {}

    @staticmethod
    def _attach_pointers(
        task: ArtistTaskRecord,
        tracks: Sequence[GroupedTrack],
        pointers: Sequence[TrackPointerRecord],
    ) -> None:
        keys = {track.track_key for track in tracks}
        for pointer in pointers:
            if pointer.connection_id != task.connection_id:
                continue
            if pointer.track_key not in keys or pointer.artist_key != task.artist_key:
                continue
            if pointer.state == PointerState.SUPPRESSED:
                continue
            pointer.parent_artist_task_id = task.id

    def _suppress_task_pointers(
        self, task: ArtistTaskRecord, pointers: Sequence[TrackPointerRecord]
    ) -> None:
        # Only pointers already owned by this task (attached in an earlier
        # episode/reconcile) are suppression memory. A pointer first created
        # during this reconcile run must be detached and left UNMATCHED so the
        # new track is picked up by the next episode, even when an external
        # close/delete is discovered after the initial GET (conflict/timeout).
        if task.id is None:
            return
        for pointer in pointers:
            if pointer.connection_id != task.connection_id:
                continue
            if id(pointer) in self._created_pointer_ids:
                if pointer.parent_artist_task_id == task.id:
                    pointer.parent_artist_task_id = None
                continue
            if pointer.artist_key != task.artist_key:
                continue
            if pointer.parent_artist_task_id != task.id:
                continue
            if pointer.state not in (PointerState.ABANDONED,):
                pointer.state = PointerState.SUPPRESSED

    def _abandon_all(
        self,
        tasks: Sequence[ArtistTaskRecord],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        for task in tasks:
            if task.state in ABANDONABLE_TASK_STATES:
                task.state = TaskState.ABANDONED
                task.updated_at = now
                task.terminal_at = now
                report.abandoned += 1
                _event(report, "task_abandoned", artist_key=task.artist_key)
        for pointer in pointers:
            if pointer.state not in (PointerState.ABANDONED, PointerState.SUPPRESSED):
                pointer.state = PointerState.ABANDONED

    @staticmethod
    def _error_code(exc: DispatchClientError) -> str:
        if isinstance(exc, AuthenticationError):
            return "credential_rejected"
        if isinstance(exc, PermissionDeniedError):
            return exc.code or "permission_denied"
        if isinstance(exc, TransportError):
            return "transport_error"
        if isinstance(exc, VersionConflictError):
            return "version_conflict"
        if exc.status is not None and exc.status >= 500:
            return "server_error"
        return exc.code or type(exc).__name__

    def _record_connection_error(self, exc: DispatchClientError, report: ReconcileReport) -> None:
        code = self._error_code(exc)
        report.connection_error_code = code
        report.connection_error_message = exc.message
        report.connection_error_status = getattr(exc, "status", None)
        report.connection_error_retry_after = getattr(exc, "retry_after", None)
        if code not in report.issues:
            report.issues.append(code)

    def _mark_failed(
        self,
        task: ArtistTaskRecord,
        exc: DispatchClientError,
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        self._record_connection_error(exc, report)
        task.state = TaskState.FAILED
        task.attempts += 1
        task.updated_at = now
        report.failed += 1
        _event(report, "task_failed", artist_key=task.artist_key, code=report.connection_error_code)

    # ── Transitions shared by the state machine ──────────────────

    def _transition_closed_externally(
        self,
        task: ArtistTaskRecord,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        task.state = TaskState.CLOSED_EXTERNALLY
        task.terminal_at = now
        task.updated_at = now
        self._suppress_task_pointers(task, pointers)
        report.closed_externally += 1
        _event(report, "task_closed_externally", artist_key=task.artist_key)

    def _transition_deleted_externally(
        self,
        task: ArtistTaskRecord,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        task.state = TaskState.DELETED_EXTERNALLY
        task.terminal_at = now
        task.updated_at = now
        self._suppress_task_pointers(task, pointers)
        report.deleted_externally += 1
        _event(report, "task_deleted_externally", artist_key=task.artist_key)

    def _transition_operator_owned(
        self,
        task: ArtistTaskRecord,
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        task.state = TaskState.OPERATOR_OWNED
        task.terminal_at = now
        task.updated_at = now
        report.operator_owned += 1
        _event(report, "task_operator_owned", artist_key=task.artist_key)

    def _accept_task_workflow_status(
        self,
        *,
        task: ArtistTaskRecord,
        detail: Any,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> bool:
        """Apply an observed task status; return True if it consumed the task.

        Moving a managed task between non-done columns (todo <-> in_progress)
        is normal board workflow: record the observed status and keep managing
        the task. A done status closes it externally; a missing or unknown
        category fails closed to operator_owned.
        """
        status = _field(detail, "status")
        category = _category(status) if status is not None else ""
        status_id = _field(detail, "status_id")
        if category == "done":
            self._transition_closed_externally(task, pointers, report, now)
            return True
        if category not in NON_DONE_TASK_CATEGORIES or status_id is None:
            self._transition_operator_owned(task, report, now)
            return True
        task.last_status_id = status_id
        task.last_status_category = category
        return False

    def _accept_subtask_workflow_status(
        self,
        track_pointers: Sequence[TrackPointerRecord],
        subtask: Any,
    ) -> bool:
        """Record a non-done subtask column as workflow state.

        Returns False for done or unknown statuses so callers mark the subtask
        operator-owned (done subtask resolution is Ampy3's own write path).
        """
        category = _category(_field(subtask, "status"))
        status_id = _field(subtask, "status_id")
        if category not in NON_DONE_TASK_CATEGORIES or status_id is None:
            return False
        changed = False
        for pointer in track_pointers:
            if pointer.dispatch_subtask_id is None:
                continue
            if pointer.subtask_status_id != status_id:
                pointer.subtask_status_id = status_id
                changed = True
        if changed:
            for pointer in track_pointers:
                if pointer.dispatch_subtask_id is not None:
                    pointer.write_bookkeeping_to_metadata()
        return True

    def _mark_resolved(
        self,
        task: ArtistTaskRecord,
        done_status_id: int,
        version: int | None,
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        task.state = TaskState.RESOLVED
        task.last_status_id = done_status_id
        task.last_status_category = "done"
        if version is not None:
            task.last_task_version = version
        task.terminal_at = now
        task.updated_at = now
        task.listed_count = 0
        report.resolved += 1
        _event(report, "task_resolved", artist_key=task.artist_key, status_id=done_status_id)

    def _check_existing_task(
        self,
        *,
        task: ArtistTaskRecord,
        detail: Any,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> bool:
        """Return True when a conflict transition consumed the reconcile of this task."""
        if self._accept_task_workflow_status(
            task=task,
            detail=detail,
            pointers=pointers,
            report=report,
            now=now,
        ):
            return True
        managed_ids = {
            p.dispatch_subtask_id
            for p in self._pointers_for_task(pointers, task)
            if p.dispatch_subtask_id is not None
        }
        for subtask in _field(detail, "subtasks", []) or []:
            subtask_id = _field(subtask, "id")
            if subtask_id in managed_ids:
                continue
            if self._is_managed_subtask_metadata(subtask, task):
                continue
            if _category(_field(subtask, "status")) != "done":
                self._transition_operator_owned(task, report, now)
                return True
        task.last_task_version = _field(detail, "version")
        return False

    def _is_managed_subtask_metadata(self, subtask: Any, task: ArtistTaskRecord) -> bool:
        custom = _field(subtask, "custom_fields")
        meta = custom.get("ampy3") if isinstance(custom, dict) else None
        if not isinstance(meta, dict):
            return False
        return (
            meta.get("source") == "ampy3"
            and meta.get("kind") == "subtask"
            and meta.get("connection_id") == self._connection_id
            and meta.get("artist_key") == task.artist_key
            and meta.get("episode") == task.episode
        )

    # ── Resolve status and budget helpers ────────────────────────

    def _get_resolve_target(self) -> ResolveTarget:
        if self._resolve_target_cache is not None:
            return self._resolve_target_cache
        result = self._client.statuses.list(self._config.project_id)
        data = result.data
        items = _field(data, "items", []) if data is not None else []
        target = select_resolve_status(
            list(items or []),
            configured_status_id=self._config.resolve_status_id,
            project_id=self._config.project_id,
        )
        self._resolve_target_cache = target
        return target

    @staticmethod
    def _note_resolve_unavailable(target: ResolveTarget, report: ReconcileReport) -> None:
        report.resolve_unavailable += 1
        reason = target.reason or "resolve_unavailable"
        if reason not in report.issues:
            report.issues.append(reason)
        message = target.explanation or target.prompt or RESOLVE_UNAVAILABLE_PROMPT
        if target.prompt and target.prompt not in message:
            message = f"{message} ({target.prompt})"
        if message not in report.warnings:
            report.warnings.append(message)
        _event(report, "resolve_unavailable", reason=reason)

    @staticmethod
    def _reserve_artist(report: ReconcileReport, budget: WriteBudget | None) -> bool:
        if budget is None:
            report.artist_writes += 1
            return True
        if not budget.reserve_artist():
            return False
        report.artist_writes += 1
        return True

    @staticmethod
    def _reserve_subtask(report: ReconcileReport, budget: WriteBudget | None) -> bool:
        if budget is None:
            report.subtask_writes += 1
            return True
        if not budget.reserve_subtask():
            return False
        report.subtask_writes += 1
        return True

    def _owner_id(self) -> int:
        if self._owner_user_id is not None:
            return self._owner_user_id
        result = self._client.auth.me()
        self._owner_user_id = int(_field(result.data, "id"))
        return self._owner_user_id

    # ── Active task maintenance ──────────────────────────────────

    def _reconcile_active(
        self,
        *,
        task: ArtistTaskRecord,
        tracks: list[GroupedTrack],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        if task.dispatch_task_id is None:
            return
        try:
            detail = self._client.tasks.get(task.dispatch_task_id).data
        except NotFoundError:
            self._transition_deleted_externally(task, pointers, report, now)
            return

        if self._check_existing_task(
            task=task,
            detail=detail,
            pointers=pointers,
            report=report,
            now=now,
        ):
            return

        # Attach only after the existing task is known to still be ours and
        # active; an external close/delete must not swallow a never-listed
        # track created in this same delivery.
        self._attach_pointers(task, tracks, pointers)

        self._subtask_map = {
            int(_field(subtask, "id")): subtask
            for subtask in (_field(detail, "subtasks", []) or [])
        }

        if tracks:
            block = build_managed_content(
                tracks,
                target_display=self._target_display,
                app_url=self._app_url,
                target_id=self._target_id,
            )
            doc = _field(detail, "description_json")
            try:
                find_managed_block(doc)
                current = extract_managed_content(doc)
            except ContentConflictError as exc:
                report.content_conflicts += 1
                report.issues.append("content_conflict")
                report.warnings.append(f"content_conflict: {exc.reason}")
                _event(report, "content_conflict", artist_key=task.artist_key, reason=exc.reason)
                return
            if list(current) == list(block.nodes) or task.content_hash == block.content_hash:
                report.unchanged += 1
                task.last_task_version = _field(detail, "version")
                task.content_hash = task.content_hash or block.content_hash
                task.listed_count = block.listed_count
                if task.state == TaskState.FAILED:
                    task.state = TaskState.ACTIVE
            else:
                if not self._update_parent_description(
                    task=task,
                    detail=detail,
                    block=block,
                    pointers=pointers,
                    report=report,
                    budget=budget,
                    now=now,
                ):
                    return
            listed_keys = {track.track_key for track in tracks}
            self._resolve_matched_subtasks(
                task=task,
                pointers=pointers,
                listed_keys=listed_keys,
                report=report,
                budget=budget,
                now=now,
            )
            self._reconcile_listed_subtasks(
                task=task,
                tracks=tracks,
                pointers=pointers,
                report=report,
                budget=budget,
                now=now,
            )
            return

        # No current unmatched tracks: try to auto-resolve the parent.
        target = self._get_resolve_target()
        if not target.available:
            task.last_task_version = _field(detail, "version")
            self._note_resolve_unavailable(target, report)
            return

        # Surface an operator-owned open subtask; it does not block the parent.
        for pointer in self._pointers_for_task(pointers, task):
            if pointer.subtask_state != SubtaskState.OPERATOR_OWNED:
                continue
            subtask = self._subtask_map.get(pointer.dispatch_subtask_id or -1)
            if subtask is not None and _category(_field(subtask, "status")) != "done":
                report.operator_owned_subtasks_open += 1

        for pointer in self._pointers_for_task(pointers, task):
            if pointer.dispatch_subtask_id is None:
                continue
            if pointer.subtask_state not in (SubtaskState.ACTIVE, None):
                continue
            outcome = self._resolve_subtask(
                pointer=pointer,
                pointers=pointers,
                done_status_id=target.status_id or 0,
                report=report,
                budget=budget,
                now=now,
            )
            if outcome == "deferred":
                if "subtask_resolve_deferred" not in report.warnings:
                    report.warnings.append("subtask_resolve_deferred")
                continue

        self._resolve_parent_task(
            task=task,
            detail=detail,
            pointers=pointers,
            done_status_id=target.status_id or 0,
            report=report,
            budget=budget,
            now=now,
        )

    def _update_parent_description(
        self,
        *,
        task: ArtistTaskRecord,
        detail: Any,
        block: ManagedBlockContent,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        description = _field(detail, "description_json")
        version = _field(detail, "version")
        new_doc = replace_managed_content(description, block.nodes)
        if not self._reserve_artist(report, budget):
            report.deferred += 1
            report.issues.append("artist_write_budget")
            return False
        try:
            result = self._client.tasks.update(
                task.dispatch_task_id,
                TaskPatch(description_json=new_doc, version=version),
            )
        except VersionConflictError:
            return self._handle_description_conflict(
                task=task,
                block=block,
                pointers=pointers,
                report=report,
                budget=budget,
                now=now,
            )
        except TransportError:
            return self._handle_description_timeout(
                task=task,
                block=block,
                pointers=pointers,
                report=report,
                budget=budget,
                now=now,
            )
        self._apply_parent_write(task, result.data, block, report)
        return True

    def _apply_parent_write(
        self,
        task: ArtistTaskRecord,
        data: Any,
        block: ManagedBlockContent,
        report: ReconcileReport,
    ) -> None:
        task.last_task_version = _field(data, "version")
        task.content_hash = block.content_hash
        task.listed_count = block.listed_count
        if task.state == TaskState.FAILED:
            task.state = TaskState.ACTIVE
        report.updated += 1
        _event(report, "task_updated", artist_key=task.artist_key, task_id=task.dispatch_task_id)

    def _fetch_task_detail(
        self,
        task: ArtistTaskRecord,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> Any | None:
        try:
            return self._client.tasks.get(task.dispatch_task_id).data
        except NotFoundError:
            self._transition_deleted_externally(task, pointers, report, now)
            return None

    def _handle_description_conflict(
        self,
        *,
        task: ArtistTaskRecord,
        block: ManagedBlockContent,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        fresh = self._fetch_task_detail(task, pointers, report, now)
        if fresh is None:
            return False
        if self._check_existing_task(
            task=task, detail=fresh, pointers=pointers, report=report, now=now
        ):
            return False
        fresh_doc = _field(fresh, "description_json")
        try:
            current = extract_managed_content(fresh_doc)
        except ContentConflictError as exc:
            report.content_conflicts += 1
            report.issues.append("content_conflict")
            report.warnings.append(f"content_conflict: {exc.reason}")
            _event(report, "content_conflict", artist_key=task.artist_key, reason=exc.reason)
            return False
        if list(current) == list(block.nodes):
            report.unchanged += 1
            task.last_task_version = _field(fresh, "version")
            task.content_hash = block.content_hash
            task.listed_count = block.listed_count
            return True
        if not self._reserve_artist(report, budget):
            report.deferred += 1
            report.issues.append("artist_write_budget")
            return False
        new_doc = replace_managed_content(fresh_doc, block.nodes)
        try:
            result = self._client.tasks.update(
                task.dispatch_task_id,
                TaskPatch(description_json=new_doc, version=_field(fresh, "version")),
            )
        except VersionConflictError:
            report.deferred += 1
            report.issues.append("version_conflict")
            task.last_task_version = _field(fresh, "version")
            _event(report, "task_update_deferred", artist_key=task.artist_key)
            return True
        except TransportError:
            return self._handle_description_timeout(
                task=task,
                block=block,
                pointers=pointers,
                report=report,
                budget=budget,
                now=now,
            )
        self._apply_parent_write(task, result.data, block, report)
        return True

    def _handle_description_timeout(
        self,
        *,
        task: ArtistTaskRecord,
        block: ManagedBlockContent,
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        fresh = self._fetch_task_detail(task, pointers, report, now)
        if fresh is None:
            return False
        if self._accept_task_workflow_status(
            task=task,
            detail=fresh,
            pointers=pointers,
            report=report,
            now=now,
        ):
            return False
        fresh_doc = _field(fresh, "description_json")
        try:
            current = extract_managed_content(fresh_doc)
        except ContentConflictError as exc:
            report.content_conflicts += 1
            report.issues.append("content_conflict")
            report.warnings.append(f"content_conflict: {exc.reason}")
            _event(report, "content_conflict", artist_key=task.artist_key, reason=exc.reason)
            return False
        if list(current) == list(block.nodes):
            # The timed-out PATCH committed.
            report.updated += 1
            task.last_task_version = _field(fresh, "version")
            task.content_hash = block.content_hash
            task.listed_count = block.listed_count
            _event(
                report, "task_updated", artist_key=task.artist_key, task_id=task.dispatch_task_id
            )
            return True
        report.deferred += 1
        report.issues.append("timeout_unconfirmed")
        report.warnings.append("timeout after a possible commit; deferred to next sweep")
        task.last_task_version = _field(fresh, "version")
        _event(report, "task_update_deferred", artist_key=task.artist_key)
        return True

    def _resolve_parent_task(
        self,
        *,
        task: ArtistTaskRecord,
        detail: Any,
        pointers: Sequence[TrackPointerRecord],
        done_status_id: int,
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        version = _field(detail, "version")
        if not self._reserve_artist(report, budget):
            report.deferred += 1
            report.issues.append("artist_write_budget")
            return False
        try:
            result = self._client.tasks.update(
                task.dispatch_task_id,
                TaskPatch(status_id=done_status_id, version=version),
            )
        except VersionConflictError:
            fresh = self._fetch_task_detail(task, pointers, report, now)
            if fresh is None:
                return False
            if _category(_field(fresh, "status")) == "done":
                self._transition_closed_externally(task, pointers, report, now)
                return False
            if self._check_existing_task(
                task=task, detail=fresh, pointers=pointers, report=report, now=now
            ):
                return False
            if not self._reserve_artist(report, budget):
                report.deferred += 1
                report.issues.append("artist_write_budget")
                return False
            try:
                result = self._client.tasks.update(
                    task.dispatch_task_id,
                    TaskPatch(status_id=done_status_id, version=_field(fresh, "version")),
                )
            except VersionConflictError:
                report.deferred += 1
                report.issues.append("version_conflict")
                _event(report, "task_resolve_deferred", artist_key=task.artist_key)
                return False
            except TransportError:
                return self._handle_resolve_timeout(
                    task=task,
                    pointers=pointers,
                    done_status_id=done_status_id,
                    report=report,
                    budget=budget,
                    now=now,
                )
        except TransportError:
            return self._handle_resolve_timeout(
                task=task,
                pointers=pointers,
                done_status_id=done_status_id,
                report=report,
                budget=budget,
                now=now,
            )
        self._mark_resolved(task, done_status_id, _field(result.data, "version"), report, now)
        return True

    def _handle_resolve_timeout(
        self,
        *,
        task: ArtistTaskRecord,
        pointers: Sequence[TrackPointerRecord],
        done_status_id: int,
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        fresh = self._fetch_task_detail(task, pointers, report, now)
        if fresh is None:
            return False
        status = _field(fresh, "status")
        category = _category(status) if status is not None else ""
        if category == "done" and _field(fresh, "status_id") == done_status_id:
            self._mark_resolved(task, done_status_id, _field(fresh, "version"), report, now)
            return True
        if self._accept_task_workflow_status(
            task=task,
            detail=fresh,
            pointers=pointers,
            report=report,
            now=now,
        ):
            return False
        report.deferred += 1
        report.issues.append("timeout_unconfirmed")
        report.warnings.append("timeout after a possible commit; deferred to next sweep")
        task.last_task_version = _field(fresh, "version")
        _event(report, "task_resolve_deferred", artist_key=task.artist_key)
        return False

    # ── Subtasks ─────────────────────────────────────────────────

    def _subtask_pointers_for_track(
        self, pointers: Sequence[TrackPointerRecord], track_key: str
    ) -> list[TrackPointerRecord]:
        return [
            pointer
            for pointer in pointers
            if pointer.connection_id == self._connection_id and pointer.track_key == track_key
        ]

    def _reconcile_listed_subtasks(
        self,
        *,
        task: ArtistTaskRecord,
        tracks: Sequence[GroupedTrack],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        task_pointers = self._pointers_for_task(pointers, task)
        managed_keys = {
            pointer.track_key
            for pointer in task_pointers
            if pointer.dispatch_subtask_id is not None
            and pointer.subtask_state not in (SubtaskState.OPERATOR_OWNED, SubtaskState.ABANDONED)
        }
        managed_count = len(managed_keys)
        ordered = order_tracks(tracks)[:MAX_LINES]
        for track in ordered:
            track_pointers = self._subtask_pointers_for_track(pointers, track.track_key)
            if not track_pointers:
                continue
            operator_owned = any(
                pointer.subtask_state == SubtaskState.OPERATOR_OWNED for pointer in track_pointers
            )
            existing = [p for p in track_pointers if p.dispatch_subtask_id is not None]
            representative = existing[0] if existing else track_pointers[0]
            has_subtask = bool(existing)
            if existing and not operator_owned:
                if all(
                    p.subtask_state in (SubtaskState.RESOLVED, SubtaskState.OPERATOR_OWNED)
                    for p in existing
                ):
                    for pointer in track_pointers:
                        pointer.subtask_decision_reason = REASON_EXISTS
                    continue
                self._update_existing_subtask(
                    task=task,
                    track=track,
                    track_pointers=track_pointers,
                    representative=representative,
                    report=report,
                    budget=budget,
                    now=now,
                )
                continue
            decision = decide_subtask(
                mode=self._config.track_subtask_mode,
                unmatched_run_count=max(p.unmatched_run_count for p in track_pointers),
                subtask_after_runs=self._config.subtask_after_runs,
                managed_subtask_count=managed_count,
                max_track_subtasks=self._config.max_track_subtasks,
                has_subtask=has_subtask,
                operator_owned=operator_owned,
            )
            if not decision.create:
                for pointer in track_pointers:
                    pointer.subtask_decision_reason = decision.reason
                if decision.reason == REASON_CAP_REACHED:
                    report.subtasks_capped += 1
                if decision.reason == REASON_OPERATOR_OWNED:
                    subtask = self._subtask_map.get(representative.dispatch_subtask_id or -1)
                    if subtask is not None and _category(_field(subtask, "status")) != "done":
                        report.operator_owned_subtasks_open += 1
                continue
            created = self._create_subtask(
                task=task,
                track=track,
                track_pointers=track_pointers,
                report=report,
                budget=budget,
                now=now,
            )
            if created:
                managed_count += 1

    def _update_existing_subtask(
        self,
        *,
        task: ArtistTaskRecord,
        track: GroupedTrack,
        track_pointers: list[TrackPointerRecord],
        representative: TrackPointerRecord,
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        subtask_id = representative.dispatch_subtask_id
        subtask = self._subtask_map.get(subtask_id or -1)
        if subtask is None:
            self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
            return
        if not self._accept_subtask_workflow_status(track_pointers, subtask):
            self._mark_subtask_operator_owned(track_pointers, report, now)
            return

        description = self._build_subtask_description_for(track)
        new_hash = subtask_content_hash(description)
        current_description = _field(subtask, "description_json")
        if representative.subtask_content_hash == new_hash or current_description == description:
            for pointer in track_pointers:
                pointer.subtask_decision_reason = REASON_EXISTS
                pointer.subtask_content_hash = new_hash
                pointer.subtask_last_version = _field(subtask, "version")
                pointer.subtask_status_id = _field(subtask, "status_id")
                pointer.write_bookkeeping_to_metadata()
            return

        if not self._reserve_subtask(report, budget):
            report.deferred += 1
            report.issues.append("subtask_write_budget")
            return
        try:
            result = self._client.tasks.update(
                subtask_id,
                TaskPatch(description_json=description, version=_field(subtask, "version")),
            )
        except VersionConflictError:
            fresh = self._get_subtask(subtask_id)
            if fresh is None:
                self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
                return
            if not self._accept_subtask_workflow_status(track_pointers, fresh):
                self._mark_subtask_operator_owned(track_pointers, report, now)
                return
            if not self._reserve_subtask(report, budget):
                report.deferred += 1
                report.issues.append("subtask_write_budget")
                return
            try:
                result = self._client.tasks.update(
                    subtask_id,
                    TaskPatch(
                        description_json=description,
                        version=_field(fresh, "version"),
                    ),
                )
            except VersionConflictError:
                report.deferred += 1
                report.issues.append("version_conflict")
                return
            except TransportError:
                self._confirm_subtask_timeout(subtask_id, track_pointers, description, report, now)
                return
        except TransportError:
            self._confirm_subtask_timeout(subtask_id, track_pointers, description, report, now)
            return
        for pointer in track_pointers:
            pointer.subtask_decision_reason = REASON_EXISTS
            pointer.subtask_content_hash = new_hash
            pointer.subtask_last_version = _field(result.data, "version")
            pointer.subtask_status_id = _field(result.data, "status_id")
            pointer.write_bookkeeping_to_metadata()
        report.subtasks_updated += 1
        _event(report, "subtask_updated", artist_key=task.artist_key, subtask_id=subtask_id)

    def _confirm_subtask_timeout(
        self,
        subtask_id: int,
        track_pointers: list[TrackPointerRecord],
        desired_description: dict[str, Any],
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        fresh = self._get_subtask(subtask_id)
        if fresh is None:
            self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
            return
        if not self._accept_subtask_workflow_status(track_pointers, fresh):
            self._mark_subtask_operator_owned(track_pointers, report, now)
            return
        if _field(fresh, "description_json") == desired_description:
            new_hash = subtask_content_hash(desired_description)
            for pointer in track_pointers:
                pointer.subtask_content_hash = new_hash
                pointer.subtask_last_version = _field(fresh, "version")
                pointer.subtask_status_id = _field(fresh, "status_id")
                pointer.subtask_decision_reason = REASON_EXISTS
                pointer.write_bookkeeping_to_metadata()
            report.subtasks_updated += 1
            return
        report.deferred += 1
        report.issues.append("timeout_unconfirmed")
        report.warnings.append("subtask timeout after a possible commit; deferred to next sweep")

    def _get_subtask(self, subtask_id: int) -> Any | None:
        try:
            return self._client.tasks.get(subtask_id).data
        except NotFoundError:
            return None

    def _build_subtask_description_for(self, track: GroupedTrack) -> dict[str, Any]:
        return build_subtask_description(
            track_key=track.track_key,
            title=track.title,
            artist=track.artist,
            album=track.album,
            playlist_name=track.playlist_name,
            sync_id=track.sync_id,
            target_id=self._target_id,
            app_url=self._app_url,
            duration_ms=track.duration_ms,
        )

    def _create_subtask(
        self,
        *,
        task: ArtistTaskRecord,
        track: GroupedTrack,
        track_pointers: list[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> bool:
        description = self._build_subtask_description_for(track)
        new_hash = subtask_content_hash(description)
        title = subtask_title(track.title, track.album)
        canonical_url = canonical_link(self._app_url, track.sync_id, self._target_id)
        custom_fields = subtask_custom_fields(
            connection_id=self._connection_id,
            target_id=self._target_id,
            artist_key=track.artist_key,
            artist_display=task.artist_display,
            episode=task.episode,
            track_key=track.track_key,
            canonical_url=canonical_url,
            parent_task_id=task.dispatch_task_id,
        )
        idempotency_key = subtask_idempotency_key(
            connection_id=self._connection_id,
            artist_key=track.artist_key,
            episode=task.episode,
            track_key=track.track_key,
        )
        if budget is not None and not budget.can_subtask():
            report.deferred += 1
            report.issues.append("subtask_write_budget")
            return False
        adopted = self._recover_subtask(
            task=task,
            track=track,
            track_pointers=track_pointers,
            report=report,
            now=now,
        )
        if adopted is not None:
            return True
        if not self._reserve_subtask(report, budget):
            report.deferred += 1
            report.issues.append("subtask_write_budget")
            return False
        body = TaskCreate(
            title=title,
            description_json=description,
            parent_task_id=task.dispatch_task_id,
            custom_fields=custom_fields,
        )
        try:
            result = self._client.tasks.create(
                self._config.project_id, body, idempotency_key=idempotency_key
            )
        except IdempotencyInProgressError:
            report.deferred += 1
            report.issues.append("idempotency_in_progress")
            return False
        except TransportError:
            adopted = self._recover_subtask(
                task=task,
                track=track,
                track_pointers=track_pointers,
                report=report,
                now=now,
            )
            if adopted is not None:
                return True
            if not self._reserve_subtask(report, budget):
                report.deferred += 1
                report.issues.append("subtask_write_budget")
                return False
            try:
                result = self._client.tasks.create(
                    self._config.project_id, body, idempotency_key=idempotency_key
                )
            except TransportError:
                report.deferred += 1
                report.issues.append("subtask_create_unconfirmed")
                report.warnings.append("subtask create timed out after a possible commit")
                return False
        data = result.data
        self._store_subtask_fields(
            track_pointers=track_pointers,
            task=task,
            data=data,
            content_hash=new_hash,
            reason=None,
        )
        report.subtasks_created += 1
        _event(
            report,
            "subtask_created",
            artist_key=track.artist_key,
            subtask_id=_field(data, "id"),
        )
        return True

    def _recover_subtask(
        self,
        *,
        task: ArtistTaskRecord,
        track: GroupedTrack,
        track_pointers: list[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
    ) -> Any | None:
        owner_id = self._owner_id()
        result = self._client.tasks.list(self._config.project_id, q=track.title, limit=100)
        items = _field(result.data, "items", []) or []
        matches: list[Any] = []
        for item in items:
            if _field(item, "creator_id") != owner_id:
                continue
            custom = _field(item, "custom_fields")
            meta = custom.get("ampy3") if isinstance(custom, dict) else None
            if not isinstance(meta, dict):
                continue
            if (
                meta.get("connection_id") == self._connection_id
                and meta.get("artist_key") == task.artist_key
                and meta.get("episode") == task.episode
                and meta.get("track_key") == track.track_key
            ):
                matches.append(item)
        if not matches:
            return None
        matches.sort(
            key=lambda item: (
                _field(item, "created_at") or datetime.min.replace(tzinfo=UTC),
                _field(item, "id") or 0,
            )
        )
        if len(matches) > 1:
            report.duplicate_tasks += 1
            if "duplicate tasks detected" not in report.warnings:
                report.warnings.append("duplicate tasks detected")
            _event(
                report,
                "duplicate_tasks_detected",
                artist_key=task.artist_key,
                track_key=track.track_key,
                count=len(matches),
            )
        adopted = matches[0]
        adopted_description = _field(adopted, "description_json")
        adopted_hash = (
            description_hash(adopted_description) if isinstance(adopted_description, dict) else None
        )
        self._store_subtask_fields(
            track_pointers=track_pointers,
            task=task,
            data=adopted,
            content_hash=adopted_hash,
            reason=REASON_EXISTS,
        )
        if not self._accept_subtask_workflow_status(track_pointers, adopted):
            self._mark_subtask_operator_owned(track_pointers, report, now)
        report.subtasks_adopted += 1
        report.adopted += 1
        _event(
            report,
            "subtask_adopted",
            artist_key=track.artist_key,
            subtask_id=_field(adopted, "id"),
        )
        return adopted

    def _store_subtask_fields(
        self,
        *,
        track_pointers: Sequence[TrackPointerRecord],
        task: ArtistTaskRecord,
        data: Any,
        content_hash: str | None,
        reason: str | None,
    ) -> None:
        for pointer in track_pointers:
            pointer.dispatch_subtask_id = _field(data, "id")
            pointer.subtask_state = SubtaskState.ACTIVE
            pointer.subtask_decision_reason = reason
            pointer.subtask_status_id = _field(data, "status_id")
            pointer.subtask_last_version = _field(data, "version")
            pointer.subtask_content_hash = content_hash
            pointer.parent_artist_task_id = task.id
            pointer.write_bookkeeping_to_metadata()

    def _mark_subtask_operator_owned(
        self,
        track_pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        now: datetime,
        *,
        deleted: bool = False,
    ) -> None:
        changed = False
        for pointer in track_pointers:
            if pointer.dispatch_subtask_id is None:
                continue
            if pointer.subtask_state != SubtaskState.OPERATOR_OWNED:
                changed = True
            pointer.subtask_state = SubtaskState.OPERATOR_OWNED
            pointer.subtask_decision_reason = REASON_OPERATOR_OWNED
            pointer.write_bookkeeping_to_metadata()
        if changed:
            report.subtasks_operator_owned += 1
            _event(
                report,
                "subtask_operator_owned",
                deleted=deleted,
            )

    def _resolve_matched_subtasks(
        self,
        *,
        task: ArtistTaskRecord,
        pointers: Sequence[TrackPointerRecord],
        listed_keys: set[str],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        candidates = [
            pointer
            for pointer in self._pointers_for_task(pointers, task)
            if pointer.dispatch_subtask_id is not None
            and pointer.subtask_state in (SubtaskState.ACTIVE, None)
            and pointer.track_key not in listed_keys
            and pointer.state in (PointerState.MATCHED, PointerState.SOURCE_REMOVED)
        ]
        if not candidates:
            return
        target = self._get_resolve_target()
        if not target.available:
            self._note_resolve_unavailable(target, report)
            return
        for pointer in candidates:
            outcome = self._resolve_subtask(
                pointer=pointer,
                pointers=pointers,
                done_status_id=target.status_id or 0,
                report=report,
                budget=budget,
                now=now,
            )
            if outcome == "deferred":
                if "subtask_resolve_deferred" not in report.warnings:
                    report.warnings.append("subtask_resolve_deferred")
                continue

    def _resolve_subtask(
        self,
        *,
        pointer: TrackPointerRecord,
        pointers: Sequence[TrackPointerRecord],
        done_status_id: int,
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> str:
        subtask_id = pointer.dispatch_subtask_id
        if subtask_id is None:
            return "none"
        track_pointers = self._subtask_pointers_for_track(pointers, pointer.track_key)
        subtask = self._subtask_map.get(subtask_id)
        if subtask is None:
            self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
            return "operator_owned"
        if not self._accept_subtask_workflow_status(track_pointers, subtask):
            self._mark_subtask_operator_owned(track_pointers, report, now)
            return "operator_owned"
        if not self._reserve_subtask(report, budget):
            report.deferred += 1
            report.issues.append("subtask_write_budget")
            return "deferred"
        try:
            result = self._client.tasks.update(
                subtask_id,
                TaskPatch(status_id=done_status_id, version=_field(subtask, "version")),
            )
        except VersionConflictError:
            fresh = self._get_subtask(subtask_id)
            if fresh is None:
                self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
                return "operator_owned"
            if not self._accept_subtask_workflow_status(track_pointers, fresh):
                self._mark_subtask_operator_owned(track_pointers, report, now)
                return "operator_owned"
            if not self._reserve_subtask(report, budget):
                report.deferred += 1
                report.issues.append("subtask_write_budget")
                return "deferred"
            try:
                result = self._client.tasks.update(
                    subtask_id,
                    TaskPatch(status_id=done_status_id, version=_field(fresh, "version")),
                )
            except VersionConflictError:
                report.deferred += 1
                report.issues.append("version_conflict")
                return "deferred"
            except TransportError:
                return self._resolve_subtask_timeout(
                    track_pointers, subtask_id, done_status_id, report, now
                )
        except TransportError:
            return self._resolve_subtask_timeout(
                track_pointers, subtask_id, done_status_id, report, now
            )
        self._mark_subtask_resolved(
            track_pointers, done_status_id, _field(result.data, "version"), report, now
        )
        return "resolved"

    def _resolve_subtask_timeout(
        self,
        track_pointers: Sequence[TrackPointerRecord],
        subtask_id: int,
        done_status_id: int,
        report: ReconcileReport,
        now: datetime,
    ) -> str:
        fresh = self._get_subtask(subtask_id)
        if fresh is None:
            self._mark_subtask_operator_owned(track_pointers, report, now, deleted=True)
            return "operator_owned"
        status = _field(fresh, "status")
        if _category(status) == "done" and _field(fresh, "status_id") == done_status_id:
            self._mark_subtask_resolved(
                track_pointers, done_status_id, _field(fresh, "version"), report, now
            )
            return "resolved"
        if not self._accept_subtask_workflow_status(track_pointers, fresh):
            self._mark_subtask_operator_owned(track_pointers, report, now)
            return "operator_owned"
        report.deferred += 1
        report.issues.append("timeout_unconfirmed")
        report.warnings.append("subtask timeout after a possible commit; deferred to next sweep")
        return "deferred"

    def _mark_subtask_resolved(
        self,
        track_pointers: Sequence[TrackPointerRecord],
        done_status_id: int,
        version: int | None,
        report: ReconcileReport,
        now: datetime,
    ) -> None:
        for pointer in track_pointers:
            pointer.subtask_state = SubtaskState.RESOLVED
            pointer.subtask_status_id = done_status_id
            if version is not None:
                pointer.subtask_last_version = version
            pointer.subtask_decision_reason = None
            pointer.write_bookkeeping_to_metadata()
        report.subtasks_resolved += 1
        _event(report, "subtask_resolved", subtask_id=track_pointers[0].dispatch_subtask_id)

    # ── Creation and terminal episodes ───────────────────────────

    def _handle_new_artist(
        self,
        *,
        artist_key: str,
        artist_display: str,
        tracks: list[GroupedTrack],
        episode: int,
        tasks: list[ArtistTaskRecord],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        if len(tracks) < self._config.min_unique_tracks_per_artist:
            report.below_threshold += 1
            report.below_threshold_tracks += len(tracks)
            return
        self._create_artist_task(
            artist_key=artist_key,
            artist_display=artist_display,
            tracks=tracks,
            episode=episode,
            tasks=tasks,
            pointers=pointers,
            report=report,
            budget=budget,
            now=now,
        )

    def _handle_terminal_episode(
        self,
        *,
        terminal: ArtistTaskRecord,
        group: ArtistGroup,
        tasks: list[ArtistTaskRecord],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        terminal_time = _utc(terminal.terminal_at or terminal.updated_at)
        within_cooldown = terminal_time is None or (now - terminal_time) < self._cooldown
        if within_cooldown:
            for track in group.tracks:
                for pointer in self._subtask_pointers_for_track(pointers, track.track_key):
                    if pointer.state not in (PointerState.SUPPRESSED, PointerState.ABANDONED):
                        pointer.state = PointerState.FLAPPING
                report.flapping += 1
            _event(report, "episode_cooldown", artist_key=terminal.artist_key)
            return

        if terminal.state in SUPPRESSING_TERMINAL_STATES:
            suppressed = {
                pointer.track_key
                for pointer in pointers
                if pointer.state == PointerState.SUPPRESSED
            }
            candidates = [track for track in group.tracks if track.track_key not in suppressed]
        else:
            candidates = list(group.tracks)
        if not candidates:
            report.suppressed += 1
            return
        if len(candidates) < self._config.min_unique_tracks_per_artist:
            report.below_threshold += 1
            report.below_threshold_tracks += len(candidates)
            return

        reset_tracks: list[GroupedTrack] = []
        for track in candidates:
            reset_tracks.append(replace(track, reappeared=False))
            for pointer in self._subtask_pointers_for_track(pointers, track.track_key):
                if pointer.state in (PointerState.SUPPRESSED, PointerState.ABANDONED):
                    continue
                pointer.state = PointerState.UNMATCHED
                pointer.parent_artist_task_id = None
                pointer.dispatch_subtask_id = None
                pointer.subtask_state = None
                pointer.subtask_decision_reason = None
                pointer.subtask_status_id = None
                pointer.subtask_content_hash = None
                pointer.subtask_last_version = None
                pointer.write_bookkeeping_to_metadata()
        self._create_artist_task(
            artist_key=terminal.artist_key,
            artist_display=group.artist_display,
            tracks=reset_tracks,
            episode=terminal.episode + 1,
            tasks=tasks,
            pointers=pointers,
            report=report,
            budget=budget,
            now=now,
        )

    def _artist_task_title(self, artist_display: str) -> str:
        base = f"Add {artist_display} to library"
        if self._project_connection_count > 1:
            base = f"{base} ({self._target_display})"
        return clean_text(base, 500)

    def _artist_custom_fields(
        self, *, artist_key: str, artist_display: str, episode: int
    ) -> dict[str, Any]:
        return {
            "ampy3": {
                "source": "ampy3",
                "connection_id": self._connection_id,
                "target_id": self._target_id,
                "artist_key": artist_key,
                "artist_display": artist_display,
                "episode": episode,
                "canonical_url": syncs_view_link(self._app_url, self._target_id),
            }
        }

    def _artist_idempotency_key(self, artist_key: str, episode: int) -> str:
        material = f"{self._connection_id}|{artist_key}|{episode}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return f"ampy3:artist:v1:{digest}"

    def _recover_artist_task(
        self,
        *,
        artist_key: str,
        artist_display: str,
        episode: int,
        report: ReconcileReport,
    ) -> Any | None:
        owner_id = self._owner_id()
        result = self._client.tasks.list(self._config.project_id, q=artist_display, limit=100)
        items = _field(result.data, "items", []) or []
        matches: list[Any] = []
        for item in items:
            if _field(item, "creator_id") != owner_id:
                continue
            if _field(item, "parent_task_id") is not None:
                continue
            custom = _field(item, "custom_fields")
            meta = custom.get("ampy3") if isinstance(custom, dict) else None
            if not isinstance(meta, dict):
                continue
            if meta.get("kind") == "subtask":
                continue
            if (
                meta.get("connection_id") == self._connection_id
                and meta.get("artist_key") == artist_key
                and meta.get("episode") == episode
            ):
                matches.append(item)
        if not matches:
            return None
        matches.sort(
            key=lambda item: (
                _field(item, "created_at") or datetime.min.replace(tzinfo=UTC),
                _field(item, "id") or 0,
            )
        )
        if len(matches) > 1:
            report.duplicate_tasks += 1
            if "duplicate tasks detected" not in report.warnings:
                report.warnings.append("duplicate tasks detected")
            _event(
                report,
                "duplicate_tasks_detected",
                artist_key=artist_key,
                episode=episode,
                count=len(matches),
            )
        return matches[0]

    def _record_from_adopted(
        self,
        item: Any,
        *,
        artist_key: str,
        artist_display: str,
        episode: int,
    ) -> ArtistTaskRecord:
        status = _field(item, "status")
        category = _category(status) if status is not None else None
        return ArtistTaskRecord(
            connection_id=self._connection_id,
            project_id=self._config.project_id,
            artist_key=artist_key,
            artist_display=artist_display,
            episode=episode,
            dispatch_task_id=_field(item, "id"),
            dispatch_task_key=_field(item, "key"),
            last_status_id=_field(item, "status_id"),
            last_status_category=category,
            last_task_version=_field(item, "version"),
            content_hash=None,
            state=TaskState.ACTIVE,
            listed_count=0,
        )

    def _create_artist_task(
        self,
        *,
        artist_key: str,
        artist_display: str,
        tracks: list[GroupedTrack],
        episode: int,
        tasks: list[ArtistTaskRecord],
        pointers: Sequence[TrackPointerRecord],
        report: ReconcileReport,
        budget: WriteBudget | None,
        now: datetime,
    ) -> None:
        adopted = self._recover_artist_task(
            artist_key=artist_key,
            artist_display=artist_display,
            episode=episode,
            report=report,
        )
        if adopted is not None:
            task = self._record_from_adopted(
                adopted,
                artist_key=artist_key,
                artist_display=artist_display,
                episode=episode,
            )
            tasks.append(task)
            report.adopted += 1
            _event(
                report,
                "task_adopted",
                artist_key=artist_key,
                task_id=task.dispatch_task_id,
            )
            self._reconcile_active(
                task=task,
                tracks=tracks,
                pointers=pointers,
                report=report,
                budget=budget,
                now=now,
            )
            return

        if budget is not None and not budget.can_create():
            report.deferred += 1
            report.issues.append("artist_creation_cap")
            return
        if budget is not None and not budget.can_artist():
            report.deferred += 1
            report.issues.append("artist_write_budget")
            return
        if not self._reserve_artist(report, budget):
            report.deferred += 1
            report.issues.append("artist_write_budget")
            return
        block = build_managed_content(
            tracks,
            target_display=self._target_display,
            app_url=self._app_url,
            target_id=self._target_id,
        )
        body = TaskCreate(
            title=self._artist_task_title(artist_display),
            description_json=build_initial_description(block),
            custom_fields=self._artist_custom_fields(
                artist_key=artist_key,
                artist_display=artist_display,
                episode=episode,
            ),
        )
        idempotency_key = self._artist_idempotency_key(artist_key, episode)
        try:
            result = self._client.tasks.create(
                self._config.project_id, body, idempotency_key=idempotency_key
            )
        except IdempotencyInProgressError:
            report.deferred += 1
            report.issues.append("idempotency_in_progress")
            return
        except TransportError:
            adopted_after_timeout = self._recover_artist_task(
                artist_key=artist_key,
                artist_display=artist_display,
                episode=episode,
                report=report,
            )
            if adopted_after_timeout is not None:
                task = self._record_from_adopted(
                    adopted_after_timeout,
                    artist_key=artist_key,
                    artist_display=artist_display,
                    episode=episode,
                )
                tasks.append(task)
                report.adopted += 1
                self._reconcile_active(
                    task=task,
                    tracks=tracks,
                    pointers=pointers,
                    report=report,
                    budget=budget,
                    now=now,
                )
                return
            if not self._reserve_artist(report, budget):
                report.deferred += 1
                report.issues.append("artist_write_budget")
                return
            try:
                result = self._client.tasks.create(
                    self._config.project_id, body, idempotency_key=idempotency_key
                )
            except TransportError:
                report.deferred += 1
                report.issues.append("task_create_unconfirmed")
                report.warnings.append("artist task create timed out after a possible commit")
                return

        data = result.data
        status = _field(data, "status")
        task = ArtistTaskRecord(
            connection_id=self._connection_id,
            project_id=self._config.project_id,
            artist_key=artist_key,
            artist_display=artist_display,
            episode=episode,
            dispatch_task_id=_field(data, "id"),
            dispatch_task_key=_field(data, "key"),
            last_status_id=_field(data, "status_id"),
            last_status_category=_category(status) if status is not None else None,
            last_task_version=_field(data, "version"),
            content_hash=block.content_hash,
            state=TaskState.ACTIVE,
            listed_count=block.listed_count,
            created_at=_utc(_field(data, "created_at")) or now,
            updated_at=now,
        )
        tasks.append(task)
        if budget is not None:
            budget.record_creation()
        self._attach_pointers(task, tracks, pointers)
        report.created += 1
        _event(
            report,
            "task_created",
            artist_key=artist_key,
            task_id=task.dispatch_task_id,
            episode=episode,
        )
        self._subtask_map = {}
        self._reconcile_listed_subtasks(
            task=task,
            tracks=tracks,
            pointers=pointers,
            report=report,
            budget=budget,
            now=now,
        )
