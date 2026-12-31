"""SyncPipeline — composes SyncPhase instances into a full sync flow.

Two modes of operation:
1. ``fetch_source()`` — Phase 1 only (called once per sync invocation)
2. ``run_target()`` — Phases 2+3 (called once per target)
"""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import Any

from sqlalchemy import insert, select, text, update

from app.models import PlaylistTrack, ScheduledPlaylistSync, SyncRun, SyncRunTrack
from app.worker.context import SyncContext
from app.worker.errors import (
    FinalizeError,
    MatchError,
    SyncScheduleMissingError,
    SyncSourceError,
    SyncValidationError,
)
from app.worker.phases import FetchPhase, FinalizePhase, MatchPhase, PhaseResult, SyncPhase
from app.worker.session import pipeline_uow

logger = logging.getLogger(__name__)


class SyncPipeline:
    """Orchestrates the sync flow by composing SyncPhase instances.

    Phases are injectable — different pipeline configurations can be used
    for full sync, re-match, or dry-run scenarios.
    """

    def __init__(
        self,
        ctx: SyncContext,
        phases: list[SyncPhase] | None = None,
    ) -> None:
        self.ctx = ctx
        self.phases = phases or [MatchPhase(), FinalizePhase()]

    @classmethod
    def fetch_source(
        cls,
        source_url: str,
        source: str,
        schedule_id: int | None,
        target_ids: list[str],
        playlist_title: str = "",
        execution_id: str | None = None,
        user_id: str | None = None,
        sync_id: int | None = None,
    ) -> dict[str, Any]:
        """Run Phase 1 (FetchPhase) and return track data.

        Called once per sync invocation, shared across all targets.

        Args:
            source_url: URL of the source playlist
            source: Source platform (youtube_music, deezer, etc.)
            schedule_id: Optional schedule ID for scheduled syncs
            target_ids: List of target platform IDs
            playlist_title: Name for the playlist
            execution_id: Idempotency key (UUID), auto-generated if not provided
            user_id: Plex user ID for multi-user isolation
            sync_id: Pre-created ScheduledPlaylistSync record ID (for idempotency)
        """
        ctx = SyncContext(
            sync_id=sync_id or 0,
            target_id=target_ids[0],
            playlist_title=playlist_title,
            user_id=user_id,
        )
        phase = FetchPhase()
        result = phase.execute(
            ctx,
            {
                "source_url": source_url,
                "source": source,
                "schedule_id": schedule_id,
                "target_ids": target_ids,
                "execution_id": execution_id,
                "user_id": user_id,
                "sync_id": sync_id,
            },
        )
        if not result.success:
            raise SyncValidationError(f"FetchPhase failed: {result.error}")
        logger.info(
            "Fetched %d tracks from %s (%s)",
            len(result.data["track_items"]),
            source,
            source_url,
        )
        return result.data

    def run_target(
        self,
        track_items: list[str],
    ) -> dict[str, Any]:
        """Run all target phases sequentially (ensure_sync_run → match → finalize).

        The whole run executes inside one pipeline unit of work: phases
        join its shared session via ``ctx.session()`` (the tripwire raises
        outside the boundary), nested work joins through savepoints, and
        the outermost boundary commits at successful exit / rolls back on
        exception. Intentional durability checkpoints inside the phases
        are preserved on that shared session (MatchPhase per-batch
        promotion and FinalizePhase auditable counts commit their segment
        explicitly) — see the T61a report. The claim/dispatch helpers in
        this module stay outside this boundary: their commits must be
        durable before the broker ``.delay()`` they gate.
        """
        with pipeline_uow():
            self._ensure_sync_run()

            # Thread the concrete run id claimed by _ensure_sync_run through
            # the phases so Match→Finalize scope by it, never by recency.
            input_data: dict[str, Any] = {
                "track_items": track_items,
                "sync_run_id": getattr(self.ctx, "sync_run_id", None),
            }
            for phase in self.phases:
                logger.info(
                    "Running %s for sync %d target %s",
                    phase.__class__.__name__,
                    self.ctx.sync_id,
                    self.ctx.target_id,
                )
                result = phase.execute(self.ctx, input_data)
                if not result.success:
                    phase_name = phase.__class__.__name__
                    if phase_name == "MatchPhase":
                        raise MatchError(f"MatchPhase failed: {result.error}")
                    if phase_name == "FinalizePhase":
                        raise FinalizeError(f"FinalizePhase failed: {result.error}")
                    raise RuntimeError(f"Phase {phase_name} failed: {result.error}")
                input_data.update(result.data)

            return input_data

    def _ensure_sync_run(self) -> bool:
        """Create or reuse a SyncRun with SyncRunTrack history for this target.

        Reuses an existing non-terminal SyncRun with the same (sync_id, target_id, execution_id)
        to provide idempotency on retries and worker redelivery.

        Returns True when a new SyncRun was created (and its SyncRunTrack batch
        should be recorded); False when an existing run was reused (its history
        batch is already persisted, so recording a second copy would duplicate
        earlier rows).
        """
        with self.ctx.session() as db:
            if db.get(ScheduledPlaylistSync, self.ctx.sync_id) is None:
                raise SyncScheduleMissingError(self.ctx.sync_id)

            # Idempotency: at most one *active* run may exist per
            # (sync, target, execution). The partial unique index makes the
            # insert safe against a concurrent attempt; a terminal run does not
            # block a retry, because it is outside the index predicate.
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            def _active_run():  # noqa: ANN202
                return (
                    db.execute(
                        select(SyncRun).where(
                            SyncRun.sync_id == self.ctx.sync_id,
                            SyncRun.target_id == self.ctx.target_id,
                            SyncRun.execution_id == self.ctx.execution_id,
                            SyncRun.status.in_(("running", "pending")),
                        )
                    )
                    .scalars()
                    .first()
                )

            run_created = False
            if _active_run() is None:
                result = db.execute(
                    pg_insert(SyncRun)
                    .values(
                        sync_id=self.ctx.sync_id,
                        target_id=self.ctx.target_id,
                        status="running",
                        matched_count=0,
                        failed_count=0,
                        execution_id=self.ctx.execution_id,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["sync_id", "target_id", "execution_id"],
                        index_where=text(
                            "status IN ('running', 'pending') AND execution_id IS NOT NULL"
                        ),
                    )
                )
                run_created = (result.rowcount or 0) > 0

            run = _active_run()
            if run is None:  # pragma: no cover - defensive
                raise FinalizeError(
                    f"Could not resolve a SyncRun for sync {self.ctx.sync_id} "
                    f"target {self.ctx.target_id}"
                )

            logger.info(
                "%s SyncRun id=%d for sync %d target %s (execution_id=%s)",
                "Created" if run_created else "Reusing existing",
                run.id,
                self.ctx.sync_id,
                self.ctx.target_id,
                self.ctx.execution_id,
            )

            # Thread the concrete run id onto the context so Match→Finalize
            # and the generic failure handler scope by it, never by recency.
            with suppress(AttributeError):
                self.ctx.sync_run_id = run.id

            # Record the history batch when this attempt created the run, or
            # when a reused run (e.g. claimed by the parent before dispatch)
            # has none yet. A reused run that already has its batch is left
            # alone, so retries/redeliveries never duplicate history rows.
            _record_run_tracks(db, run, self.ctx.sync_id)

            return run_created


def _record_run_tracks(db, run: SyncRun, sync_id: int) -> int:  # noqa: ANN001
    """Insert the SyncRunTrack history batch for *run* if it has none yet."""
    track_rows = (
        db.execute(
            select(PlaylistTrack)
            .where(PlaylistTrack.sync_id == sync_id)
            .order_by(PlaylistTrack.position)
        )
        .scalars()
        .all()
    )
    if not track_rows:
        return 0
    already = (
        db.execute(select(SyncRunTrack).where(SyncRunTrack.run_id == run.id)).scalars().first()
    )
    if already is not None:
        logger.info(
            "Skipping SyncRunTrack rows for reused run %d (already recorded)",
            run.id,
        )
        return 0
    run_track_rows = [
        {
            "run_id": run.id,
            "position": row.position,
            "source_title": row.source_title,
            "source_artist": row.source_artist,
            "source_album": row.source_album,
            "source_duration_ms": row.source_duration_ms,
            "item_id": row.item_id,
            "source_isrc": getattr(row, "source_isrc", None),
        }
        for row in track_rows
    ]
    db.execute(insert(SyncRunTrack), run_track_rows)
    logger.info(
        "Recorded %d SyncRunTrack rows for run %d",
        len(run_track_rows),
        run.id,
    )
    return len(run_track_rows)


def _sync_session_factory(session_factory=None):  # noqa: ANN001, ANN202
    if session_factory is not None:
        return session_factory
    from app.db import SessionLocal

    return SessionLocal


def _classify_run(run: SyncRun | None) -> tuple[int | None, str]:
    """Map an existing run to a claim disposition for the parent dispatch loop."""
    if run is None:
        return None, "pending"
    if run.status == "pending":
        return run.id, "pending"
    if run.status == "running":
        return run.id, "dispatched"
    return run.id, "terminal"


def _publish_dashboard_signal(owner_user_id: str | None, sync_id: int | None) -> None:
    if not owner_user_id or sync_id is None:
        return
    try:
        from app.services.dashboard_realtime import publish_dashboard_change_sync

        publish_dashboard_change_sync(user_id=str(owner_user_id), schedule_ids=[int(sync_id)])
    except Exception as exc:
        logger.warning(
            "Could not publish dashboard lifecycle signal for sync %s: %s",
            sync_id,
            type(exc).__name__,
        )


def claim_target_run(
    sync_id: int,
    target_id: str,
    execution_id: str | None,
    *,
    session_factory=None,  # noqa: ANN001
    owner_user_id: str | None = None,
) -> tuple[int | None, str]:
    """Claim the per-target SyncRun for this execution before spawning its child.

    The parent claims *before* ``.delay()`` so a retry/redelivery after a
    partial spawn can tell already-claimed targets apart from missing ones
    using the existing active-unique ``(sync_id, target_id, execution_id)``
    index — no new table. Dispositions:

    * ``"pending"`` — claimed by this call (or an earlier attempt that never
      finished dispatching it); the caller should flip it via
      :func:`mark_run_dispatched` *before* enqueuing the child (see
      :func:`rollback_run_dispatched` for the broker-refusal undo).
    * ``"dispatched"`` — a child was already enqueued for this execution
      (run is ``running``); do not spawn a duplicate.
    * ``"terminal"`` — the run already finished (completed/failed); do not
      spawn a duplicate.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    factory = _sync_session_factory(session_factory)
    with factory() as db:
        existing = (
            db.execute(
                select(SyncRun)
                .where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.target_id == target_id,
                    SyncRun.execution_id == execution_id,
                )
                .order_by(SyncRun.created_at.desc(), SyncRun.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if existing is not None:
            # Prefer an active row over a newer terminal one when both exist
            # for the same execution (a child retry may have created a fresh
            # attempt after a terminal failure).
            if existing.status in ("pending", "running"):
                return _classify_run(existing)
            active = (
                db.execute(
                    select(SyncRun).where(
                        SyncRun.sync_id == sync_id,
                        SyncRun.target_id == target_id,
                        SyncRun.execution_id == execution_id,
                        SyncRun.status.in_(("pending", "running")),
                    )
                )
                .scalars()
                .first()
            )
            if active is not None:
                return _classify_run(active)
            return _classify_run(existing)

        # Insert-or-ignore against the active-unique index, then classify
        # whatever row now owns the slot. The result rowcount cannot be
        # trusted here: psycopg reports -1 for ON CONFLICT inserts, so
        # "did my insert win?" must come from the re-read, not rowcount.
        # _record_run_tracks is itself guarded by an existence check, so
        # recording here is safe whether we won the insert or a concurrent
        # claim did.
        db.execute(
            pg_insert(SyncRun)
            .values(
                sync_id=sync_id,
                target_id=target_id,
                status="pending",
                matched_count=0,
                failed_count=0,
                execution_id=execution_id,
            )
            .on_conflict_do_nothing(
                index_elements=["sync_id", "target_id", "execution_id"],
                index_where=text("status IN ('running', 'pending') AND execution_id IS NOT NULL"),
            )
        )
        run = (
            db.execute(
                select(SyncRun).where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.target_id == target_id,
                    SyncRun.execution_id == execution_id,
                    SyncRun.status.in_(("pending", "running")),
                )
            )
            .scalars()
            .first()
        )
        if run is None:  # pragma: no cover - defensive
            db.commit()
            _publish_dashboard_signal(owner_user_id, sync_id)
            return None, "pending"
        pending_claimed = run.status == "pending"
        if pending_claimed:
            _record_run_tracks(db, run, sync_id)
        db.commit()
        disposition = _classify_run(run)
        if pending_claimed and disposition[1] == "pending":
            _publish_dashboard_signal(owner_user_id, sync_id)
        return disposition


def mark_run_dispatched(
    run_id: int | None,
    *,
    session_factory=None,  # noqa: ANN001
    owner_user_id: str | None = None,
    sync_id: int | None = None,
) -> bool:
    """Flip a claimed ``pending`` run to ``running`` at claim time, before ``.delay()``.

    The parent flips *before* enqueueing so the transition itself is the
    spawn claim: a crash/kill between broker-accept and any later parent
    bookkeeping leaves the run ``running`` and a redelivered parent sees
    ``dispatched`` and cannot respawn a duplicate child. Returns True
    exactly once — for the caller that wins pending→running — and only
    that winner may call ``.delay()``. A False result means another attempt
    already dispatched (or finished) the run; the caller must not spawn.

    Tradeoff (accepted, brief-mandated): a crash after the flip but before
    ``.delay()`` leaves a counted slot whose child never ran. The slot is
    retired by the dispatch-lock TTL / orphan sweep rather than by a child
    postrun — preferable to the duplicate-child window the post-delay flip
    allowed. Broker-refusal exceptions from ``.delay()`` are undone with
    :func:`rollback_run_dispatched`.
    """
    if run_id is None:
        return False
    factory = _sync_session_factory(session_factory)
    with factory() as db:
        result = db.execute(
            update(SyncRun)
            .where(SyncRun.id == run_id, SyncRun.status == "pending")
            .values(status="running")
        )
        db.commit()
        dispatched = (result.rowcount or 0) > 0
    if dispatched:
        _publish_dashboard_signal(owner_user_id, sync_id)
    return dispatched


def rollback_run_dispatched(run_id: int | None, *, session_factory=None) -> bool:  # noqa: ANN001
    """Undo a claim flip after the broker refused ``.delay()`` (running→pending).

    Runs only on a broker-refusal *exception* from ``.delay()`` — i.e. the
    child was not accepted, so no child postrun will ever retire this
    slot's upfront count. Rolling back to ``pending`` lets a parent retry
    re-flip and re-delay the same run, still owning the one slot counted
    at lock acquire (no counter change here). A process kill cannot run
    this rollback, which is exactly why the flip-first ordering is safe
    against duplicates. Returns True exactly once, for the caller that
    wins the running→pending transition.
    """
    if run_id is None:
        return False
    factory = _sync_session_factory(session_factory)
    with factory() as db:
        result = db.execute(
            update(SyncRun)
            .where(SyncRun.id == run_id, SyncRun.status == "running")
            .values(status="pending")
        )
        db.commit()
        return (result.rowcount or 0) > 0


def has_dispatched_child(
    sync_id: int | None,
    execution_id: str | None,
    *,
    session_factory=None,  # noqa: ANN001
) -> bool:
    """Whether any child for this execution was already dispatched (DB-derived).

    A dispatched child is exactly a ``running`` SyncRun for the execution
    (the claim flip happens before ``.delay()``; see :func:`mark_run_dispatched`),
    so this is authoritative across parent attempts — unlike per-attempt
    spawn progress, which a retried parent that exits before its spawn loop
    knows nothing about. Used at every parent exit to decide whether the
    dispatch lock still has a child in flight.
    """
    if sync_id is None or not execution_id:
        return False
    factory = _sync_session_factory(session_factory)
    with factory() as db:
        run_id = (
            db.execute(
                select(SyncRun.id)
                .where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.execution_id == execution_id,
                    SyncRun.status == "running",
                )
                .limit(1)
            )
            .scalars()
            .first()
        )
        return run_id is not None


def fail_pending_runs_for_execution(
    sync_id: int | None,
    execution_id: str | None,
    error: str,
    *,
    session_factory=None,  # noqa: ANN001
) -> list[int]:
    """Terminally fail this execution's still-pending claims, DB-scoped.

    Counterpart to :func:`has_dispatched_child` for the permanent-failure
    path: claims an *earlier* parent attempt made (and rolled back after a
    broker refusal) are ``pending`` rows for ``(sync_id, execution_id)`` —
    per-attempt spawn progress cannot see them on a retry that exits before
    spawning. Returns the run ids this call transitioned pending→failed;
    each owns exactly one compensating counter decrement by the caller, and
    the transition itself is the exactly-once gate against redelivery.
    """
    if sync_id is None or not execution_id:
        return []
    factory = _sync_session_factory(session_factory)
    with factory() as db:
        pending_ids = (
            db.execute(
                select(SyncRun.id).where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.execution_id == execution_id,
                    SyncRun.status == "pending",
                )
            )
            .scalars()
            .all()
        )
    compensable: list[int] = []
    for run_id in pending_ids:
        if fail_pending_runs([run_id], error, session_factory=session_factory) == 1:
            compensable.append(run_id)
    return compensable


def fail_pending_runs(
    run_ids: list[int],
    error: str,
    *,
    session_factory=None,  # noqa: ANN001
) -> int:
    """Record claimed-but-never-dispatched runs as terminally failed.

    Used when the parent fails permanently after claiming targets it never
    spawned: the rows must not linger ``pending`` (they would look in flight
    forever and block the active-unique slot for a later retry of the same
    execution).
    """
    ids = [r for r in run_ids if r is not None]
    if not ids:
        return 0
    factory = _sync_session_factory(session_factory)
    with factory() as db:
        result = db.execute(
            update(SyncRun)
            .where(SyncRun.id.in_(ids), SyncRun.status == "pending")
            .values(status="failed", error_message=error[:2000])
        )
        db.commit()
        return result.rowcount or 0


def fail_unspawned_target_runs(
    sync_id: int,
    target_ids: list[str],
    execution_id: str | None,
    error: str,
    *,
    session_factory=None,  # noqa: ANN001
) -> tuple[list[int], bool]:
    """Terminally fail every target of this execution whose child never spawned.

    Used on permanent parent failure under upfront slot counting: each
    target's slot was counted at lock acquire, so a slot with no dispatched
    child must be retired with exactly one compensating counter decrement
    by the caller. Per target, exactly one outcome applies:

    * ``pending`` (claimed, possibly rolled back after a broker refusal,
      or not yet claimed — claimed here) → failed terminally; its run id
      is returned for the caller's one compensating decrement. The
      pending→failed transition (and, for a first claim, the
      active-unique insert) is the exactly-once gate: a redelivered
      permanent-failure attempt re-classifies the row as ``terminal``
      and returns no id, so the counter is never decremented twice.
    * ``dispatched`` (``running``) → left alone; its child owns the slot
      and will retire it in its terminal postrun. Reported via the
      ``has_dispatched`` flag so the parent does not release the lock
      outright while children are still in flight.
    * ``terminal`` → left alone; its child's postrun already retired
      the slot.
    """
    compensable_run_ids: list[int] = []
    has_dispatched = False
    for tid in target_ids:
        run_id, disposition = claim_target_run(
            sync_id, tid, execution_id, session_factory=session_factory
        )
        if disposition == "dispatched":
            has_dispatched = True
        elif (
            disposition == "pending"
            and run_id is not None
            and fail_pending_runs([run_id], error, session_factory=session_factory) == 1
        ):
            compensable_run_ids.append(run_id)
    return compensable_run_ids, has_dispatched
