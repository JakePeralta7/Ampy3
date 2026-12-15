"""Pipeline phases — abstract base class and concrete implementations.

Each phase encapsulates one stage of the sync pipeline. Phases are composable:
SyncPipeline chains them together, and new phases can be added by subclassing
SyncPhase without modifying the pipeline.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import selectinload

from src.app.constants import AD_HOC_INTERVAL, INTERVAL_DELTAS
from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import MatchEngine, get_active_rules_sync
from src.app.core.sources.registry import SourceRegistry
from src.app.models import (
    MatchRule,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
    SyncRunTrack,
    SyncRunTrackTarget,
)
from src.app.worker.context import MatchResult, SyncContext
from src.app.worker.errors import FinalizeError, SyncScheduleMissingError
from src.app.worker.session import run_async, savepoint, session_scope

logger = logging.getLogger(__name__)


# ─── Phase ABC ─────────────────────────────────────────────────


@dataclass
class PhaseResult:
    """Result returned by a pipeline phase."""

    success: bool = True
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class SyncPhase(ABC):
    """Abstract pipeline phase.

    Each phase receives a SyncContext and input data dict, performs its work,
    and returns a PhaseResult with data for downstream phases.
    """

    @abstractmethod
    def execute(self, ctx: SyncContext, input_data: dict[str, Any]) -> PhaseResult: ...


# ─── Phase 1: Fetch Source ────────────────────────────────────


class FetchPhase(SyncPhase):
    """Phase 1: Fetch source playlist and persist tracks to DB.

    Runs once per sync invocation, shared across all targets.
    The ``input_data`` must contain: ``source_url``, ``source``,
    ``schedule_id`` (optional), ``target_ids``.
    """

    def execute(self, ctx: SyncContext, input_data: dict[str, Any]) -> PhaseResult:
        source_url: str = input_data["source_url"]
        source_id: str = input_data["source"]
        schedule_id: int | None = input_data.get("schedule_id")
        target_ids: list[str] = input_data.get("target_ids", [ctx.target_id])
        sync_id: int | None = input_data.get("sync_id")

        logger.info(
            "Fetching %s playlist: %s (schedule_id=%s, sync_id=%s)",
            source_id,
            source_url,
            schedule_id,
            sync_id,
        )

        # Fail fast before touching the source: a schedule deleted while
        # this task sat queued (revocation is best-effort against a queued
        # message) must drop here instead of after a wasted fetch, when
        # _save_source_tracks would raise the same error too late.
        record_id = sync_id if sync_id is not None else schedule_id
        if record_id is not None:
            with session_scope() as db:
                if db.get(ScheduledPlaylistSync, record_id) is None:
                    raise SyncScheduleMissingError(record_id)

        source_cls = SourceRegistry.get(source_id)
        source_adapter = source_cls()
        validate_url = getattr(source_cls, "is_valid_url", source_cls.supports_url)
        if not validate_url(source_url):
            logger.warning("Invalid %s source URL: %s", source_id, source_url)
            return PhaseResult(
                success=False,
                error=f"Invalid {source_id} source URL: {source_url}",
            )
        playlist = run_async(source_adapter.get_playlist(source_url))

        playlist_title = ctx.playlist_title or playlist.title
        track_rows = [
            {
                "position": pos,
                "source_title": t.title,
                "source_artist": t.artist_name,
                "source_album": t.album_name,
                "source_duration_ms": t.duration_ms,
                "item_id": t.source_id,
                "source_isrc": getattr(t, "isrc", None),
            }
            for pos, t in enumerate(playlist.tracks)
        ]
        # One entry per source position ("" for a missing source id) so the
        # match phase counts every track row — duplicates included, and
        # missing-id tracks counted failed with a reason instead of being
        # silently dropped from the sync.
        track_items = [r["item_id"] or "" for r in track_rows]

        with session_scope() as db:
            sync_id = self._save_source_tracks(
                db,
                schedule_id,
                source_url,
                source_id,
                playlist_title,
                track_rows,
                target_ids,
                execution_id=input_data.get("execution_id"),
                user_id=input_data.get("user_id"),
                sync_id=sync_id,
            )

        logger.info(
            "Persisted %d tracks from %s as sync %d",
            len(track_rows),
            source_id,
            sync_id,
        )

        return PhaseResult(
            data={
                "sync_id": sync_id,
                "track_rows": track_rows,
                "track_items": track_items,
                "playlist_title": playlist_title,
            }
        )

    def _save_source_tracks(  # noqa: PLR0913
        self,
        db,  # noqa: ANN001
        schedule_id: int | None,
        playlist_url: str,
        source: str,
        playlist_title: str,
        track_rows: list[dict[str, Any]],
        target_ids: list[str],
        execution_id: str | None = None,
        user_id: str | None = None,
        sync_id: int | None = None,
    ) -> int:
        """Save source tracks to DB and return the sync record ID."""
        if sync_id is not None:
            # Idempotency: use pre-created sync record (created in API handler)
            sync_record = db.get(ScheduledPlaylistSync, sync_id)
            if not sync_record:
                raise SyncScheduleMissingError(sync_id)
        elif schedule_id is not None:
            sync_record = (
                db.execute(
                    select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == schedule_id)
                )
                .scalars()
                .first()
            )
            if not sync_record:
                raise SyncScheduleMissingError(schedule_id)
        else:
            # Manual (ad-hoc) runs without pre-created sync record (should not happen
            # with current flow, but kept for backward compatibility)
            sync_record = ScheduledPlaylistSync(
                source=source,
                source_url=playlist_url,
                target_playlist_name=playlist_title,
                schedule_interval=AD_HOC_INTERVAL,
                is_active=False,
                next_sync_at=datetime.now(UTC),
                execution_id=execution_id,
                user_id=user_id,
            )
            db.add(sync_record)
            db.flush()

        if track_rows:
            # Upsert on (sync_id, position): two concurrent fetches for the same
            # schedule can no longer insert competing rows for one position.
            # Values are de-duplicated by position because PostgreSQL rejects an
            # ON CONFLICT statement whose input touches the same row twice.
            by_position: dict[int, dict[str, Any]] = {}
            for row_data in track_rows:
                by_position[row_data.get("position", 0)] = row_data

            values = [
                {
                    "sync_id": sync_record.id,
                    "position": position,
                    "source_title": row_data.get("source_title"),
                    "source_artist": row_data.get("source_artist"),
                    "source_album": row_data.get("source_album"),
                    "source_duration_ms": row_data.get("source_duration_ms"),
                    "item_id": row_data.get("item_id"),
                    "source_isrc": row_data.get("source_isrc"),
                }
                for position, row_data in by_position.items()
            ]

            from sqlalchemy.dialects.postgresql import insert as pg_insert

            upsert = pg_insert(PlaylistTrack).values(values)
            upsert = upsert.on_conflict_do_update(
                index_elements=["sync_id", "position"],
                set_={
                    "source_title": upsert.excluded.source_title,
                    "source_artist": upsert.excluded.source_artist,
                    "source_album": upsert.excluded.source_album,
                    "source_duration_ms": upsert.excluded.source_duration_ms,
                    "item_id": upsert.excluded.item_id,
                    "source_isrc": upsert.excluded.source_isrc,
                },
            )
            db.execute(upsert)
            db.flush()

            stored_rows = (
                db.execute(select(PlaylistTrack).where(PlaylistTrack.sync_id == sync_record.id))
                .scalars()
                .all()
            )
            max_new_position = max(by_position)
            for row in stored_rows:
                if row.position > max_new_position:
                    db.delete(row)

        # Previous matches are deliberately NOT deleted here: MatchPhase
        # promotes new matches batch-by-batch (per-batch replace), so a
        # fetch/match failure mid-sync preserves the last known-good
        # matches instead of leaving every track unmatched.  Rows for
        # positions that disappeared from the source are deleted above
        # (their targets cascade with them).

        return sync_record.id  # type: ignore[return-value]


def _commit_if_supported(db) -> None:  # noqa: ANN001
    """Durability checkpoint: commit when the session supports it.

    Fake sessions in unit tests have no commit; real sessions checkpoint
    the shared pipeline-UoW transaction segment. Used for the intentional
    durable promotions (MatchPhase batches, FinalizePhase auditable
    counts) documented at their call sites.
    """
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()


# ─── Phase 2: Match Tracks ────────────────────────────────────


class MatchPhase(SyncPhase):
    """Phase 2: Match all source tracks against the target library.

    The ``input_data`` must contain: ``track_items`` (list of source item IDs).
    """

    #: Tracks promoted per durable batch commit (see ``execute``).
    batch_size: int = 50

    def execute(self, ctx: SyncContext, input_data: dict[str, Any]) -> PhaseResult:
        track_items: list[str] = list(input_data.get("track_items") or [])
        matched = 0
        failed = 0

        # Load rules and engine once per phase instead of per track: calling
        # get_active_rules_sync() and rebuilding MatchEngine for every source
        # track is needless DB + object churn on large playlists.
        rules = get_active_rules_sync()
        engine = MatchEngine(ctx.target) if rules else None
        if not rules:
            logger.warning("No active match rules loaded; all tracks will be marked failed")

        with ctx.session() as db:
            # Preload every track row ONCE (ordered by position) and work
            # from plain snapshots — the old per-track SELECT by item_id
            # was N+1 and, for duplicate source ids, always resolved to
            # the first row, so later duplicate positions never matched.
            snapshots = self._preload_track_snapshots(db, ctx)
            worklist = self._build_worklist(snapshots, track_items)

            # Batch-commit promotion: each batch runs under a savepoint
            # and commits when done.  A failure mid-playlist rolls back
            # only the in-flight batch; earlier batches are durable and
            # not-yet-processed tracks keep their previous matches —
            # never an all-unmatched wipe.  A retry re-runs the whole
            # phase and upserts idempotently over the durable prefix.
            # Inside the pipeline UoW the per-batch commit is an
            # intentional durability checkpoint on the shared session
            # (documented T61a finding: this durable-prefix behaviour is
            # deliberate and tested, so the UoW boundary preserves it
            # rather than rolling completed batches back).
            for start in range(0, len(worklist), self.batch_size):
                batch = worklist[start : start + self.batch_size]
                with self._savepoint(db):
                    for snapshot, reason in batch:
                        if snapshot is None:
                            failed += 1
                            logger.warning("Match failed for sync %d: %s", ctx.sync_id, reason)
                            continue
                        result = self._match_snapshot(db, ctx, snapshot, engine, rules)
                        if result.matched:
                            matched += 1
                        else:
                            failed += 1
                            logger.info(
                                "No match for sync %d position %s (%s): %s",
                                ctx.sync_id,
                                snapshot.get("position"),
                                snapshot.get("source_title"),
                                result.message,
                            )
                self._commit_if_supported(db)

        logger.info(
            "Matched %d/%d tracks for sync %d target %s",
            matched,
            matched + failed,
            ctx.sync_id,
            ctx.target_id,
        )

        return PhaseResult(data={"matched": matched, "failed": failed})

    @staticmethod
    def _savepoint(db):  # noqa: ANN001, ANN202
        """Per-batch savepoint via the shared worker savepoint idiom."""
        return savepoint(db)

    @staticmethod
    def _commit_if_supported(db) -> None:  # noqa: ANN001
        _commit_if_supported(db)

    def _preload_track_snapshots(  # noqa: ANN001
        self, db, ctx: SyncContext
    ) -> list[dict[str, Any]]:
        """Load all PlaylistTrack rows for this sync once, as plain dicts."""
        stmt = (
            select(PlaylistTrack)
            .where(PlaylistTrack.sync_id == ctx.sync_id)
            .order_by(PlaylistTrack.position)
        )
        rows = db.execute(stmt).scalars().all()
        return [
            {
                "id": row.id,
                "position": row.position,
                "item_id": row.item_id,
                "source_title": row.source_title,
                "source_artist": row.source_artist,
                "source_album": row.source_album,
                "source_duration_ms": row.source_duration_ms,
                "source_isrc": getattr(row, "source_isrc", None),
            }
            for row in rows
        ]

    @staticmethod
    def _build_worklist(
        snapshots: list[dict[str, Any]], track_items: list[str]
    ) -> list[tuple[dict[str, Any] | None, str]]:
        """Resolve work entries per track row, in ``track_items`` order.

        Each ``track_items`` entry consumes the next unconsumed row with
        that ``item_id`` (duplicates matched per position), an empty entry
        consumes the next missing-id row, and unknown ids become failed
        entries with a reason.  Rows no entry referenced (e.g. missing-id
        rows when the caller passed no placeholders) are appended in
        position order so every row is counted exactly once.
        """
        from collections import deque

        by_item: dict[str, deque[dict[str, Any]]] = {}
        missing: deque[dict[str, Any]] = deque()
        for snap in snapshots:
            if snap.get("item_id"):
                by_item.setdefault(snap["item_id"], deque()).append(snap)
            else:
                missing.append(snap)

        consumed: set[int] = set()
        worklist: list[tuple[dict[str, Any] | None, str]] = []
        for item_id in track_items:
            if item_id:
                queue = by_item.get(item_id)
                if queue:
                    snap = queue.popleft()
                    consumed.add(snap["id"])
                    worklist.append((snap, ""))
                else:
                    worklist.append((None, f"track not found in DB (item={item_id})"))
            else:
                if missing:
                    snap = missing.popleft()
                    consumed.add(snap["id"])
                    worklist.append((snap, "missing source item_id"))
                else:
                    worklist.append((None, "missing source item_id"))

        leftovers = [s for s in snapshots if s["id"] not in consumed]
        for snap in leftovers:
            reason = "" if snap.get("item_id") else "missing source item_id"
            # A leftover row with an id that no track_items entry consumed
            # is still a playlist track row: match it like any other.
            worklist.append((snap, reason))
        return worklist

    def _match_snapshot(  # noqa: ANN001
        self,
        db,
        ctx: SyncContext,
        snapshot: dict[str, Any],
        engine: MatchEngine | None,
        rules: list[MatchRule] | None,
    ) -> MatchResult:
        """Match one preloaded track row and persist its outcome.

        On a genuine no-match the row's previous target entry is deleted
        (per-batch replace: the batch's outcome fully replaces the prior
        state for the tracks it covers).  Infrastructure errors from the
        engine propagate before any write for this track, so the batch
        savepoint rolls the batch back with prior matches intact.
        """
        if not snapshot.get("item_id"):
            # Counted failed with a reason; drop any stale previous entry
            # for this row (per-batch replace) so Finalize cannot sync it.
            db.execute(
                delete(PlaylistTrackTarget).where(
                    PlaylistTrackTarget.playlist_track_id == snapshot["id"],
                    PlaylistTrackTarget.target_id == ctx.target_id,
                )
            )
            db.flush()
            return MatchResult(
                matched=False,
                message=(
                    f"Missing source item_id for '{snapshot.get('source_title')}' "
                    f"at position {snapshot.get('position')}"
                ),
            )

        track = TrackMetadata(
            title=snapshot.get("source_title"),
            artist_name=snapshot.get("source_artist"),
            album_name=snapshot.get("source_album"),
            duration_ms=snapshot.get("source_duration_ms"),
            source_id=snapshot.get("item_id"),
            isrc=snapshot.get("source_isrc"),
        )

        match = self._match_with_rules(ctx, track, engine, rules)

        if not match:
            db.execute(
                delete(PlaylistTrackTarget).where(
                    PlaylistTrackTarget.playlist_track_id == snapshot["id"],
                    PlaylistTrackTarget.target_id == ctx.target_id,
                )
            )
            db.flush()
            return MatchResult(
                matched=False, message=f"No match for '{snapshot.get('source_title')}'"
            )

        match_item_id = match.get("item_id")
        duration = match.get("duration") or (
            match.get("duration_ms", 0) // 1000 if match.get("duration_ms") else None
        )

        from sqlalchemy.dialects.postgresql import insert as pg_insert

        insert_stmt = (
            pg_insert(PlaylistTrackTarget)
            .values(
                playlist_track_id=snapshot["id"],
                target_id=ctx.target_id,
                item_id=match_item_id,
                title=match.get("title"),
                artist_name=match.get("artist_name"),
                album_name=match.get("album_name"),
                duration=duration,
                rule_id=match.get("_rule_id"),
                match_score=match.get("score"),
            )
            .on_conflict_do_update(
                constraint="uq_playlist_track_target",
                set_={
                    "item_id": match_item_id,
                    "title": match.get("title"),
                    "artist_name": match.get("artist_name"),
                    "album_name": match.get("album_name"),
                    "duration": duration,
                    "rule_id": match.get("_rule_id"),
                    "match_score": match.get("score"),
                },
            )
        )
        db.execute(insert_stmt)
        db.flush()

        return MatchResult(
            matched=True,
            message=f"Matched '{snapshot.get('source_title')}' to '{match.get('title', '')}'",
            item_id=match_item_id,
            title=match.get("title"),
            artist_name=match.get("artist_name"),
            album_name=match.get("album_name"),
            duration=duration,
            rule_id=match.get("_rule_id"),
            score=match.get("score"),
        )

    def _match_track(  # noqa: ANN001
        self,
        db,
        ctx: SyncContext,
        item_id: str,
        engine: MatchEngine | None,
        rules: list[MatchRule] | None,
    ) -> MatchResult:
        """Match a single track by source item_id (legacy entry point).

        Kept for direct callers: resolves the first row for *item_id*
        with the same semantics as :meth:`_match_snapshot`.  The phase
        itself uses the preloaded snapshots.
        """
        stmt = select(PlaylistTrack).where(
            PlaylistTrack.sync_id == ctx.sync_id,
            PlaylistTrack.item_id == item_id,
        )
        db_row = db.execute(stmt).scalars().first()
        if not db_row:
            return MatchResult(matched=False, message=f"Track not found (item={item_id})")
        snapshot = {
            "id": db_row.id,
            "position": db_row.position,
            "item_id": db_row.item_id,
            "source_title": db_row.source_title,
            "source_artist": db_row.source_artist,
            "source_album": db_row.source_album,
            "source_duration_ms": db_row.source_duration_ms,
            "source_isrc": getattr(db_row, "source_isrc", None),
        }
        return self._match_snapshot(db, ctx, snapshot, engine, rules)

    def _match_with_rules(
        self,
        ctx: SyncContext,
        track: TrackMetadata,
        engine: MatchEngine | None,
        rules: list[MatchRule] | None,
    ) -> dict[str, Any] | None:
        """Try MatchEngine with active rules.

        Returns ``None`` only when the engine genuinely produced no match.
        Infrastructure failures (target unreachable, database error) are
        propagated: counting them as "unmatched" hides a broken sync behind a
        plausible-looking match rate.
        """
        if engine is None:
            return None
        matches = run_async(engine.run(track, rules=rules))
        if matches:
            return matches[0]
        return None


# ─── Phase 3: Finalize ────────────────────────────────────────


class FinalizePhase(SyncPhase):
    """Phase 3: Finalize — count results, sync target playlist,
    snapshot history (SyncRunTrackTarget), update stats.

    The ``input_data`` must contain: ``matched``, ``failed``.
    """

    def execute(self, ctx: SyncContext, input_data: dict[str, Any]) -> PhaseResult:
        matched_count: int = input_data["matched"]
        failed_count: int = input_data["failed"]
        # The concrete run claimed by _ensure_sync_run, threaded through the
        # pipeline (input_data) / context. Finalize scopes every write by
        # this id — never by "latest run for the target", which races a
        # sibling execution that started in the meantime.
        run_id = input_data.get("sync_run_id") or getattr(ctx, "sync_run_id", None)

        # Counts and history are recorded before the target write so a write
        # failure still leaves an auditable run; the run is only marked
        # ``completed`` after the target has confirmed the playlist. The
        # explicit checkpoint commit after the first block preserves that
        # auditable-run durability inside the shared pipeline UoW session
        # (previously session_scope() committed it at block exit); the
        # external target write below then runs with no transaction open.
        with ctx.session() as db:
            self._set_counts(db, ctx, matched_count, failed_count, run_id=run_id)
            # One playlist-track/target load serves both the history
            # snapshot and the matched-id collection (previously two
            # identical selectinload queries per finalize).
            playlist_tracks = self._load_playlist_tracks(db, ctx)
            self._snapshot_history(db, ctx, run_id=run_id, playlist_tracks=playlist_tracks)
            matched_item_ids = self._collect_matched_ids(db, ctx, playlist_tracks=playlist_tracks)
        # Auditable-counts checkpoint (see comment above): counts and the
        # history snapshot are durable before the external target write.
        _commit_if_supported(db)

        written_playlist_id = self._sync_target_playlist(ctx, matched_item_ids)

        with ctx.session() as db:
            self._mark_completed(db, ctx, run_id=run_id)
            self._update_stats(db, ctx)
        _commit_if_supported(db)

        target_playlist_id = written_playlist_id or self._get_playlist_id(ctx)

        return PhaseResult(
            data={
                "matched": matched_count,
                "failed": failed_count,
                "target_playlist_id": target_playlist_id,
                "sync_run_id": run_id,
            }
        )

    def _run_for_ctx(self, db, ctx: SyncContext, run_id: int | None = None):  # noqa: ANN001, ANN202
        """Resolve this execution's SyncRun: by concrete id, else execution-scoped.

        The pipeline always threads ``sync_run_id`` (claimed in
        ``_ensure_sync_run``), so the fallback only serves direct/manual
        phase invocations: it scopes by ``execution_id`` and active status,
        which the active-unique index keeps to at most one row. There is
        deliberately no newest-by-recency fallback across executions.
        """
        resolved_id = run_id or getattr(ctx, "sync_run_id", None)
        if resolved_id is not None:
            run = db.get(SyncRun, resolved_id)
            if run is None:
                return None
            if run.sync_id != ctx.sync_id or run.target_id != ctx.target_id:
                logger.warning(
                    "SyncRun %s does not belong to sync %s target %s; ignoring",
                    resolved_id,
                    ctx.sync_id,
                    ctx.target_id,
                )
                return None
            return run
        execution_id = getattr(ctx, "execution_id", None)
        if not execution_id:
            return None
        stmt = select(SyncRun).where(
            SyncRun.sync_id == ctx.sync_id,
            SyncRun.target_id == ctx.target_id,
            SyncRun.execution_id == execution_id,
            SyncRun.status.in_(("running", "pending")),
        )
        return db.execute(stmt).scalars().first()

    def _set_counts(  # noqa: ANN001
        self, db, ctx: SyncContext, matched: int, failed: int, run_id: int | None = None
    ) -> None:
        """Record match counts without deciding the run's terminal state."""
        run = self._run_for_ctx(db, ctx, run_id=run_id)
        if run:
            run.matched_count = matched
            run.failed_count = failed

    def _mark_completed(self, db, ctx: SyncContext, run_id: int | None = None) -> None:  # noqa: ANN001
        """Mark the run completed — only after the target write succeeded."""
        run = self._run_for_ctx(db, ctx, run_id=run_id)
        if run:
            run.status = "completed"

    @staticmethod
    def _load_playlist_tracks(db, ctx: SyncContext) -> list[PlaylistTrack]:  # noqa: ANN001
        """Load this sync's tracks with their per-target match rows once."""
        stmt = (
            select(PlaylistTrack)
            .where(PlaylistTrack.sync_id == ctx.sync_id)
            .options(selectinload(PlaylistTrack.targets))
            .order_by(PlaylistTrack.position)
        )
        return list(db.execute(stmt).scalars().unique().all())

    def _snapshot_history(  # noqa: ANN001
        self, db, ctx: SyncContext, run_id: int | None = None, playlist_tracks=None
    ) -> None:
        """Populate SyncRunTrackTarget rows for the diff.

        This is the fix for the 'No changes since previous run' bug — without
        these rows, the diff endpoint cannot determine match status.

        The insert is an upsert on ``uq_sync_run_track_target``
        (``sync_run_track_id, target_id``), matching the MatchPhase pattern:
        a second finalize of the same run (retry/redelivery) updates the
        snapshot rows instead of violating the unique constraint.
        """
        run = self._run_for_ctx(db, ctx, run_id=run_id)
        if not run:
            return

        run_tracks_stmt = select(SyncRunTrack).where(SyncRunTrack.run_id == run.id)
        run_tracks = db.execute(run_tracks_stmt).scalars().all()
        # Key history rows by position (the playlist-track identity), not
        # item_id: duplicate source items at different positions formerly
        # collapsed onto a single SyncRunTrack snapshot row.  The item_id
        # map remains only as a fallback for legacy rows without position.
        run_tracks_by_position = {rt.position: rt for rt in run_tracks}
        run_tracks_by_item = {rt.item_id: rt for rt in run_tracks if rt.item_id}

        if playlist_tracks is None:
            playlist_tracks = self._load_playlist_tracks(db, ctx)

        values_by_key: dict[tuple[int, str], dict[str, Any]] = {}
        for pt in playlist_tracks:
            for t in pt.targets:
                if t.target_id == ctx.target_id and t.item_id:
                    rt = run_tracks_by_position.get(pt.position) or run_tracks_by_item.get(
                        pt.item_id
                    )
                    if rt:
                        values_by_key[(rt.id, ctx.target_id)] = {
                            "sync_run_track_id": rt.id,
                            "target_id": ctx.target_id,
                            "item_id": t.item_id,
                            "title": t.title,
                            "artist_name": t.artist_name,
                            "album_name": t.album_name,
                            "duration": t.duration,
                            "rule_id": t.rule_id,
                            "match_score": getattr(t, "match_score", None),
                        }

        if not values_by_key:
            return

        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(SyncRunTrackTarget).values(list(values_by_key.values()))
        stmt = stmt.on_conflict_do_update(
            constraint="uq_sync_run_track_target",
            set_={
                "item_id": stmt.excluded.item_id,
                "title": stmt.excluded.title,
                "artist_name": stmt.excluded.artist_name,
                "album_name": stmt.excluded.album_name,
                "duration": stmt.excluded.duration,
                "rule_id": stmt.excluded.rule_id,
                "match_score": stmt.excluded.match_score,
            },
        )
        db.execute(stmt)
        db.flush()

    def _update_stats(self, db, ctx: SyncContext) -> None:  # noqa: ANN001
        """Update ScheduledPlaylistSync stats and schedule next run.

        Counts are summed from the most-recent SyncRun per target, so a
        multi-target sync (n concurrent child tasks) never clobbers the
        schedule-level stats based on which target happened to finish last.

        A per-sync advisory lock serializes concurrent stat writers so
        two targets finalizing in parallel cannot produce a stale sum.
        """
        db.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": hash(ctx.sync_id) & 0x7FFFFFFFFFFFFFFF},
        )

        stmt = select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == ctx.sync_id)
        sync_record = db.execute(stmt).scalars().first()
        if not sync_record:
            return

        # Latest run per target in SQL (window function over the new
        # ix_sync_runs_sync_target_created index) instead of loading the
        # sync's entire run history into Python. "Latest" is the same
        # (created_at, id) ordering the previous in-Python reduction used.
        from sqlalchemy import func

        ranked = (
            select(
                SyncRun.id.label("run_id"),
                func.row_number()
                .over(
                    partition_by=SyncRun.target_id,
                    order_by=[SyncRun.created_at.desc(), SyncRun.id.desc()],
                )
                .label("rn"),
            )
            .where(SyncRun.sync_id == ctx.sync_id)
            .subquery()
        )
        stmt = select(SyncRun).join(ranked, ranked.c.run_id == SyncRun.id).where(ranked.c.rn == 1)
        runs = db.execute(stmt).scalars().all()
        latest_by_target: dict[str, SyncRun] = {run.target_id: run for run in runs}

        # Only terminal runs describe a finished attempt. Counting a sibling
        # target that is still running would report a partial total as final.
        terminal = {
            target: run for target, run in latest_by_target.items() if run.status != "running"
        }
        sync_record.matched_count = sum(r.matched_count or 0 for r in terminal.values())
        sync_record.failed_count = sum(r.failed_count or 0 for r in terminal.values())
        sync_record.last_synced_at = datetime.now(UTC)
        # Keep the previous error visible while any target still failed.
        if all(run.status == "completed" for run in latest_by_target.values()):
            sync_record.error_message = None

        if sync_record.schedule_interval:
            delta = INTERVAL_DELTAS.get(sync_record.schedule_interval)
            if delta:
                sync_record.next_sync_at = sync_record.last_synced_at + delta

        db.flush()

    def _collect_matched_ids(  # noqa: ANN001
        self, db, ctx: SyncContext, playlist_tracks=None
    ) -> list[str]:
        """Collect matched item_ids from PlaylistTrackTarget for this target.

        Ordered by ``PlaylistTrack.position`` (one entry per track row,
        duplicates preserved) so the target playlist is written in source
        order and a reorder-only change is detectable downstream as a
        changed ordered list.
        """
        tracks = (
            playlist_tracks if playlist_tracks is not None else self._load_playlist_tracks(db, ctx)
        )

        matched_ids = []
        for track in tracks:
            for t in track.targets:
                if t.target_id == ctx.target_id and t.item_id:
                    matched_ids.append(t.item_id)
                    break
        return matched_ids

    def _sync_target_playlist(self, ctx: SyncContext, matched_item_ids: list[str]) -> str | None:
        """Write the matched tracks to the target playlist.

        Returns the playlist id, or ``None`` when there was nothing to write.
        A target that does not confirm a playlist is a failure: reporting the
        run as completed while the playlist was never created is worse than
        failing the run, because the user only sees the success state.
        """
        if not matched_item_ids:
            logger.info("No matched items for %s, skipping playlist sync", ctx.target_id)
            return None

        from src.app.worker.playlist_sync import PlaylistSync

        playlist_sync = PlaylistSync(ctx)
        playlist_id = run_async(
            playlist_sync.sync(ctx.sync_id, ctx.playlist_title, matched_item_ids, ctx.source_url)
        )
        if not playlist_id:
            raise FinalizeError(
                f"Target {ctx.target_id} did not confirm a playlist for sync {ctx.sync_id} "
                f"({len(matched_item_ids)} matched track(s))"
            )
        return playlist_id

    def _get_playlist_id(self, ctx: SyncContext) -> str | None:
        """Get the existing playlist_id from the junction table."""
        from src.app.worker.playlist_sync import PlaylistSync

        playlist_sync = PlaylistSync(ctx)
        return playlist_sync.get_existing_playlist_id(ctx.sync_id)
