"""SyncService — async business logic for sync API endpoints."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.app.constants import (
    AD_HOC_INTERVAL,
    DEFAULT_SOURCE,
    SOURCE_DEEZER,
    SOURCE_DEEZER_DISPLAY,
    SOURCE_YOUTUBE_MUSIC,
    SOURCE_YOUTUBE_MUSIC_DISPLAY,
)
from src.app.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)
from src.app.core.sources.ytmusic import YouTubeMusicSource
from src.app.db import AsyncSessionLocal
from src.app.models import PlaylistTrack, ScheduledPlaylistSync, SyncRun, SyncRunTrack
from src.app.schemas.playlists import TrackDetail, TrackSource, TrackTarget
from src.app.schemas.syncs import (
    MatchTrackResponse,
    PipelineStatusResponse,
    PipelineTargetStatus,
    PipelineTaskStatus,
    SyncDiffItem,
    SyncDiffResponse,
    SyncRunOut,
    SyncTracksResponse,
    SyncTriggerRequest,
    SyncTriggerResponse,
    TargetOpenUrlResponse,
    UnmatchedTrackOut,
)
from src.app.services import get_sync_target, list_sync_targets, sync_task_status
from src.app.services import sync_presenters as presenters
from src.app.services.audit import log_event
from src.app.services.dispatcher import get_task_dispatcher
from src.app.services.sync_tasks import (
    get_fetch_phase_async,
    get_sync_id_for_task_async,
    register_sync_task_async,
)
from src.app.services.websocket_manager import broadcast_sync_event


def is_execution_id_conflict(exc: IntegrityError) -> bool:
    """True when an integrity failure is the idempotency unique index.

    Other integrity errors (foreign key violations, value overflows) must not
    be mistaken for an idempotency race — they need to surface as they are.
    """
    return "uq_sync_execution_per_user" in str(getattr(exc, "orig", exc))


logger = logging.getLogger(__name__)

_SOURCE_DISPLAY_NAMES = {
    SOURCE_YOUTUBE_MUSIC: SOURCE_YOUTUBE_MUSIC_DISPLAY,
    SOURCE_DEEZER: SOURCE_DEEZER_DISPLAY,
}

_STALE_FETCH_PHASE_SECONDS = 1800


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    """Use the caller's session when injected, otherwise open one.

    An injected session is not closed here: its owner (the FastAPI dependency)
    is responsible for that. ``isinstance`` guards against direct route calls in
    tests, where the argument is a ``Depends(...)`` marker.
    """
    if isinstance(session, AsyncSession):
        yield session
    else:
        async with AsyncSessionLocal() as owned:
            yield owned


# Error classes live in services.sync_errors; re-exported for callers that
# historically imported them from here.
from src.app.services.sync_errors import (  # noqa: E402
    SyncConflictError,
    SyncEnqueueError,
    SyncNotFoundError,
    SyncTargetUnavailableError,
    SyncValidationError,
)


class SyncService:
    """Async service for sync read/dispatch operations used by the API."""

    # ── Ownership / lookup helpers ────────────────────────────────

    @staticmethod
    async def _get_user_sync(session, sync_id: int, user_id: str) -> ScheduledPlaylistSync:
        result = await session.execute(
            select(ScheduledPlaylistSync).where(
                ScheduledPlaylistSync.id == sync_id,
                ScheduledPlaylistSync.user_id == user_id,
            )
        )
        sync_record = result.scalar_one_or_none()
        if not sync_record:
            raise SyncNotFoundError(f"Sync {sync_id} not found")
        return sync_record

    # ── Presenters (see services.sync_presenters) ─────────────────

    get_source_display_name = staticmethod(presenters.get_source_display_name)
    build_track_response = staticmethod(presenters.build_track_response)
    select_execution = staticmethod(presenters.select_execution)
    is_stale_fetch_phase = staticmethod(presenters.is_stale_fetch_phase)

    @staticmethod
    def _track_targets(track) -> list[TrackTarget]:  # noqa: ANN001
        return presenters.track_targets(track)

    @staticmethod
    def _sync_diff_item(track) -> SyncDiffItem:  # noqa: ANN001
        return presenters.sync_diff_item(track)

    # ── Status (see services.sync_task_status) ────────────────────

    async def get_sync_status(
        self, task_id: str, user_id: str, *, session: AsyncSession | None = None
    ) -> dict[str, Any]:
        return await sync_task_status.get_task_status(task_id, user_id, session=session)

    # ── Tracks / open URL / unmatched ─────────────────────────────

    async def get_sync_tracks(
        self,
        sync_id: int,
        user_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> SyncTracksResponse:
        """Track listing for a sync, optionally paginated by position.

        Backward-compatible shape: the response model is unchanged. With
        no ``limit`` every track is returned (the historical behaviour
        the UI consumes). With a ``limit``, only that page of tracks (by
        ``position``, SQL LIMIT/OFFSET) is loaded, while
        ``total_count``/``matched_count``/``failed_count`` and the match
        rate still describe the whole playlist via SQL aggregates.
        """
        from src.app.models import PlaylistTrackTarget

        async with _session_scope(session) as session:
            stmt = (
                select(ScheduledPlaylistSync)
                .where(ScheduledPlaylistSync.id == sync_id)
                .options(selectinload(ScheduledPlaylistSync.schedule_targets))
            )
            if limit is None:
                stmt = stmt.options(
                    selectinload(ScheduledPlaylistSync.tracks).selectinload(PlaylistTrack.targets)
                )
            result = await session.execute(stmt)
            sync_record = result.scalars().first()

            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError(f"Sync {sync_id} not found")

            playlist_id = sync_record.target_playlist_id or str(sync_id)
            if limit is None:
                return self.build_track_response(sync_record, playlist_id=playlist_id)

            total_count = (
                await session.execute(
                    select(func.count())
                    .select_from(PlaylistTrack)
                    .where(PlaylistTrack.sync_id == sync_id)
                )
            ).scalar_one()
            matched_exists = (
                select(PlaylistTrackTarget.id)
                .where(PlaylistTrackTarget.playlist_track_id == PlaylistTrack.id)
                .exists()
            )
            matched_count = (
                await session.execute(
                    select(func.count())
                    .select_from(PlaylistTrack)
                    .where(PlaylistTrack.sync_id == sync_id, matched_exists)
                )
            ).scalar_one()
            page_stmt = (
                select(PlaylistTrack)
                .where(PlaylistTrack.sync_id == sync_id)
                .options(selectinload(PlaylistTrack.targets))
                # id tiebreak keeps page boundaries stable if positions
                # ever tie (the (sync_id, position) unique constraint
                # makes ties impossible today, but ordering must not
                # depend on that alone).
                .order_by(PlaylistTrack.position, PlaylistTrack.id)
                .offset(offset)
                .limit(limit)
            )
            page_rows = list((await session.execute(page_stmt)).scalars().unique().all())
            # Pass the page explicitly: never assign it onto
            # ``sync_record.tracks`` (delete-orphan collection — a subset
            # assignment would delete the non-page tracks on flush).
            return self.build_track_response(
                sync_record,
                playlist_id=playlist_id,
                totals=(int(total_count), int(matched_count)),
                rows=page_rows,
            )

    async def get_sync_open_url(
        self,
        sync_id: int,
        user_id: str,
        target_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> TargetOpenUrlResponse:
        async with _session_scope(session) as session:
            stmt = (
                select(ScheduledPlaylistSync)
                .where(ScheduledPlaylistSync.id == sync_id)
                .options(selectinload(ScheduledPlaylistSync.schedule_targets))
            )
            result = await session.execute(stmt)
            sync_record = result.scalars().first()

            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError(f"Sync {sync_id} not found")

            playlist_id = next(
                (
                    t.playlist_id
                    for t in sync_record.schedule_targets
                    if t.target_id == target_id and t.playlist_id
                ),
                None,
            )
            if not playlist_id:
                raise SyncNotFoundError(
                    f"No playlist has been synced for sync {sync_id} to target {target_id}"
                )

            try:
                target = await get_sync_target(target_id)
            except KeyError as e:
                raise SyncValidationError(str(e)) from e

            try:
                url = await target.client_url(playlist_id)
            except Exception as e:
                raise SyncTargetUnavailableError(
                    f"Could not build a playlist URL for target {target_id}: {e}"
                ) from e

            return TargetOpenUrlResponse(url=url)

    async def get_unmatched_tracks(
        self, user_id: str, limit: int = 50, *, session: AsyncSession | None = None
    ) -> list[UnmatchedTrackOut]:
        async with _session_scope(session) as session:
            stmt = (
                select(PlaylistTrack, ScheduledPlaylistSync.target_playlist_name)
                .join(
                    ScheduledPlaylistSync,
                    PlaylistTrack.sync_id == ScheduledPlaylistSync.id,
                )
                .where(
                    ~PlaylistTrack.targets.any(),
                    ScheduledPlaylistSync.user_id == user_id,
                )
                .order_by(
                    ScheduledPlaylistSync.last_synced_at.desc().nullslast(),
                    PlaylistTrack.position,
                )
                .limit(limit)
            )
            result = await session.execute(stmt)
            rows = result.all()

            return [
                UnmatchedTrackOut(
                    sync_id=track.sync_id,
                    sync_name=sync_name,
                    source_title=track.source_title,
                    source_artist=track.source_artist,
                    source_album=track.source_album,
                    source_duration_ms=track.source_duration_ms,
                )
                for track, sync_name in rows
            ]

    # ── History / pipeline / diff ─────────────────────────────────

    @staticmethod
    async def _latest_runs_for_execution(
        session: AsyncSession, sync_id: int, execution_id: str
    ) -> list[SyncRun]:
        """Newest run per target within one execution, latest resolved in SQL.

        Ordering of the result stays oldest-first (created_at, id), matching
        the order ``select_execution`` produced from the full run list.
        """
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
            .where(SyncRun.sync_id == sync_id, SyncRun.execution_id == execution_id)
            .subquery()
        )
        stmt = (
            select(SyncRun)
            .join(ranked, ranked.c.run_id == SyncRun.id)
            .where(ranked.c.rn == 1)
            .order_by(SyncRun.created_at.asc(), SyncRun.id.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def get_sync_history(
        self,
        sync_id: int,
        user_id: str,
        *,
        limit: int = 200,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> list[SyncRunOut]:
        """Recent runs for a sync, newest first, SQL-paginated.

        The response shape is unchanged (a bare list). ``SyncRun.tracks``
        is deliberately not eager-loaded: the history payload never
        includes per-run tracks, and loading them cost an extra
        selectinload query plus one objects-per-track hydration per run.
        """
        async with _session_scope(session) as session:
            await self._get_user_sync(session, sync_id, user_id)

            stmt = (
                select(SyncRun)
                .where(SyncRun.sync_id == sync_id)
                .order_by(SyncRun.created_at.desc(), SyncRun.id.desc())
                .offset(offset)
                .limit(limit)
            )
            result = await session.execute(stmt)
            runs = result.scalars().all()

            return [
                SyncRunOut(
                    id=run.id,
                    sync_id=run.sync_id,
                    target_id=run.target_id,
                    status=run.status,
                    matched_count=run.matched_count,
                    failed_count=run.failed_count,
                    error=run.error_message,
                    created_at=run.created_at.isoformat() if run.created_at else None,
                )
                for run in runs
            ]

    async def get_sync_pipeline(
        self,
        sync_id: int,
        user_id: str,
        run_id: int | None = None,
        *,
        session: AsyncSession | None = None,
    ) -> PipelineStatusResponse:
        async with _session_scope(session) as session:
            sync_record = await self._get_user_sync(session, sync_id, user_id)

            fetch_phase = await get_fetch_phase_async(sync_id)
            phase_exec_id = fetch_phase.get("execution_id") if fetch_phase else None
            # Only the selected execution's runs are fetched (previously
            # every run for the sync was loaded so Python could filter).
            # With an explicit run_id, the newest run per target *within
            # that execution* is resolved in SQL (window function, same
            # (created_at, id) ordering select_execution applied).
            target_runs: list[SyncRun] = []
            selected_execution_id: str | None = None
            if run_id is not None:
                anchor = (
                    await session.execute(
                        select(SyncRun.execution_id).where(
                            SyncRun.sync_id == sync_id, SyncRun.id == run_id
                        )
                    )
                ).first()
                if anchor is None:
                    raise SyncNotFoundError(f"Run {run_id} not found for sync {sync_id}")
                selected_execution_id = anchor[0]
                if selected_execution_id:
                    target_runs = await self._latest_runs_for_execution(
                        session, sync_id, selected_execution_id
                    )
                else:
                    anchor_run = (
                        await session.execute(
                            select(SyncRun).where(SyncRun.sync_id == sync_id, SyncRun.id == run_id)
                        )
                    ).scalar_one()
                    target_runs = [anchor_run]
                if not target_runs:
                    raise SyncNotFoundError(f"Run {run_id} not found for sync {sync_id}")
            elif phase_exec_id:
                phase_result = await session.execute(
                    select(SyncRun)
                    .where(
                        SyncRun.sync_id == sync_id,
                        SyncRun.execution_id == phase_exec_id,
                    )
                    .order_by(SyncRun.created_at.asc(), SyncRun.id.asc())
                )
                target_runs = list(phase_result.scalars().all())

            count_stmt = (
                select(func.count())
                .select_from(PlaylistTrack)
                .where(PlaylistTrack.sync_id == sync_id)
            )
            track_count = (await session.execute(count_stmt)).scalar_one()
            source_label = self.get_source_display_name(sync_record.source)

            is_live_execution = run_id is None or (
                selected_execution_id is not None and selected_execution_id == phase_exec_id
            )
            phase_stale = self.is_stale_fetch_phase(fetch_phase)
            if fetch_phase and is_live_execution and not phase_stale:
                orchestrator_status = fetch_phase.get("status", "pending")
                orchestrator = PipelineTaskStatus(
                    status=orchestrator_status,
                    label=f"Fetch {source_label}",
                    detail=f"{track_count} track{'s' if track_count != 1 else ''}",
                    started_at=fetch_phase.get("started_at"),
                    completed_at=fetch_phase.get("completed_at"),
                )
            else:
                orchestrator = PipelineTaskStatus(
                    status="completed" if target_runs else "pending",
                    label=f"Fetch {source_label}",
                    detail=f"{track_count} track{'s' if track_count != 1 else ''}",
                    completed_at=(
                        target_runs[0].created_at.isoformat()
                        if target_runs and target_runs[0].created_at
                        else None
                    ),
                )

            return PipelineStatusResponse(
                sync_id=sync_id,
                source=sync_record.source,
                playlist_title=sync_record.target_playlist_name,
                track_count=track_count,
                orchestrator=orchestrator,
                targets=[
                    PipelineTargetStatus(
                        run_id=r.id,
                        target_id=r.target_id,
                        status=r.status,
                        matched_count=r.matched_count,
                        failed_count=r.failed_count,
                        error=r.error_message,
                        created_at=r.created_at.isoformat() if r.created_at else None,
                    )
                    for r in target_runs
                ],
            )

    async def get_sync_diff(
        self,
        sync_id: int,
        user_id: str,
        from_run: int,
        to_run: int,
        *,
        session: AsyncSession | None = None,
    ) -> SyncDiffResponse:
        async with _session_scope(session) as session:
            await self._get_user_sync(session, sync_id, user_id)

            stmt = (
                select(SyncRun)
                .where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.id.in_([from_run, to_run]),
                )
                .options(selectinload(SyncRun.tracks).selectinload(SyncRunTrack.targets))
            )
            result = await session.execute(stmt)
            runs = {r.id: r for r in result.scalars().all()}

            if from_run not in runs or to_run not in runs:
                raise SyncNotFoundError("One or both run IDs not found for this sync")

            old_run = runs[from_run]
            new_run = runs[to_run]

            def track_key(t: SyncRunTrack) -> tuple[int | None, str | None]:
                # Mirror worker/phases.py: position is the playlist-track
                # identity (rows are written per position), so duplicate
                # tracks share an item_id but never a (position, item_id)
                # key. Rows without a position fall back to item_id alone,
                # like phases.py's by-item fallback map.
                return (getattr(t, "position", None), t.item_id)

            old_keys = {track_key(t): t for t in old_run.tracks}
            new_keys = {track_key(t): t for t in new_run.tracks}

            added: list[SyncDiffItem] = []
            removed: list[SyncDiffItem] = []
            unchanged: list[SyncDiffItem] = []

            for key, track in new_keys.items():
                item = self._sync_diff_item(track)
                if key not in old_keys:
                    added.append(item)
                    continue

                was_matched = len(old_keys[key].targets) > 0
                is_matched = len(track.targets) > 0
                if is_matched and not was_matched:
                    added.append(item)
                elif was_matched and not is_matched:
                    removed.append(item)
                else:
                    unchanged.append(item)

            removed.extend(
                self._sync_diff_item(track)
                for key, track in old_keys.items()
                if key not in new_keys
            )

            return SyncDiffResponse(
                added=added,
                removed=removed,
                unchanged=unchanged,
                from_run_id=from_run,
                to_run_id=to_run,
            )

    # ── Match dispatch ────────────────────────────────────────────

    async def match_track(
        self,
        sync_id: int,
        user_id: str,
        target_id: str,
        item_id: str | None,
        title: str,
        *,
        session: AsyncSession | None = None,
    ) -> MatchTrackResponse:
        async with _session_scope(session) as session:
            stmt = select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == sync_id)
            result = await session.execute(stmt)
            sync_record = result.scalar_one_or_none()
            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError(f"Sync {sync_id} not found")

        # `.delay()` is blocking broker I/O: keep it off the event loop.
        task = await asyncio.to_thread(
            get_task_dispatcher().enqueue_match,
            sync_id=sync_id,
            item_id=item_id,
            target_id=target_id,
            user_id=user_id,
        )

        await register_sync_task_async(sync_id, task.id)
        await broadcast_sync_event(
            user_id,
            "match_queued",
            {"sync_id": sync_id, "item_id": item_id, "target_id": target_id},
        )

        return MatchTrackResponse(
            matched=False,
            message=f"Match queued for '{title}'",
            task_id=task.id,
        )

    # ── Trigger ───────────────────────────────────────────────────

    async def _discard_unenqueued_sync(
        self,
        sync_id: int | None,
        schedule_id: int | None,
        previous_execution_id: str | None,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        """Undo the sync record created for a task that could not be enqueued.

        The record is created before the task is published so the idempotency
        constraint can be enforced in the API. If the publish fails the record
        would linger as a phantom sync: listed in the UI, never populated, never
        completed.

        This compensation commit is the counterpart of trigger_sync's
        PRE-ENQUEUE DURABLE CHECKPOINTs (T61b census): single-row undo
        (delete the ad-hoc row, or restore the schedule's previous
        execution_id), committed as its own boundary because the
        checkpoint it undoes is already durable by design.
        """
        if sync_id is None:
            return
        try:
            async with _session_scope(session) as session:
                if schedule_id is None:
                    # Ad-hoc sync: delete the record we created
                    record = await session.get(ScheduledPlaylistSync, sync_id)
                    if record is not None:
                        await session.delete(record)
                else:
                    # Scheduled sync: restore the previous execution_id
                    record = await session.get(ScheduledPlaylistSync, schedule_id)
                    if record is not None:
                        record.execution_id = previous_execution_id
                await session.commit()
        except Exception as e:
            logger.warning("Failed to clean up sync %s after enqueue failure: %s", sync_id, e)

    async def trigger_sync(
        self, body: SyncTriggerRequest, user_id: str, *, session: AsyncSession | None = None
    ) -> SyncTriggerResponse:
        """Initiate a background sync job for a playlist.

        Supports idempotency via execution_id parameter:
        - If execution_id provided and sync exists, returns existing sync
        - If execution_id provided but sync doesn't exist, creates new sync
        - If execution_id omitted, auto-generates UUID

        The key is scoped to the request target: a request carrying ``schedule_id``
        resolves against that schedule, an ad-hoc request against the ad-hoc sync
        it created. The same key can therefore be reused for a second schedule.
        """
        # Validate source
        valid_sources = {SOURCE_YOUTUBE_MUSIC, SOURCE_DEEZER}
        if body.source not in valid_sources:
            raise SyncValidationError(
                f"Invalid source: {body.source}. Valid sources: {', '.join(valid_sources)}"
            )

        if body.source == DEFAULT_SOURCE and not YouTubeMusicSource.is_valid_url(body.playlist_url):
            raise SyncValidationError(
                "Invalid YouTube Music URL format. Must be a valid "
                "https://music.youtube.com/playlist?list=... URL."
            )

        # Validate target_id
        available_targets = {t["id"] for t in await list_sync_targets()}
        if body.target_id not in available_targets:
            raise SyncValidationError(
                f"Unknown target: {body.target_id}. "
                f"Available targets: {', '.join(sorted(available_targets))}"
            )

        # ─ Idempotency Check & Sync Creation ────────────────────────────────
        execution_id = body.execution_id or uuid.uuid4().hex

        sync_id: int | None = None
        previous_execution_id: str | None = None

        # The idempotency key is scoped to the request target: a scheduled
        # request resolves against its own schedule row, an ad-hoc request
        # against the ad-hoc row it created. Without that scoping the same key
        # would resolve to whichever row happened to carry it, and a second
        # schedule would silently never run.
        if body.schedule_id is not None:
            existing_stmt = select(ScheduledPlaylistSync).where(
                ScheduledPlaylistSync.id == body.schedule_id,
                ScheduledPlaylistSync.user_id == user_id,
                ScheduledPlaylistSync.execution_id == execution_id,
            )
        else:
            existing_stmt = select(ScheduledPlaylistSync).where(
                ScheduledPlaylistSync.user_id == user_id,
                ScheduledPlaylistSync.execution_id == execution_id,
                ScheduledPlaylistSync.schedule_interval == AD_HOC_INTERVAL,
            )

        # Manual dispatch must take the same per-schedule lock as the
        # scheduler, otherwise "Sync now" racing an interval tick enqueues two
        # runs for the same schedule and duplicates every track row. The lock
        # is acquired *after* the existence/ownership and idempotency checks
        # below: taking it earlier leaked it on the idempotent-hit and
        # schedule-not-found exits, which returned/raised without releasing.
        # From acquisition onwards every failure path releases the token
        # (see the commit/enqueue guards); success transfers ownership to
        # the enqueued run.
        from src.app.services.scheduler import (
            acquire_dispatch_lock_async,
            dispatch_sync_task,
            release_dispatch_lock_async,
        )

        dispatch_token: str | None = None

        async with _session_scope(session) as session:
            existing = await session.execute(existing_stmt)
            existing_sync = existing.scalar_one_or_none()

            if existing_sync:
                # Return existing sync (idempotent response)
                logger.info(
                    "Idempotent sync request: execution_id=%s, sync_id=%s (already exists)",
                    execution_id,
                    existing_sync.id,
                )
                await log_event(
                    event_type="sync.idempotent_request",
                    resource_type="playlist",
                    resource_id=str(existing_sync.id),
                    summary=(
                        f"Sync request for {body.source} playlist (idempotent, sync already exists)"
                    ),
                    details={
                        "execution_id": execution_id,
                        "sync_id": existing_sync.id,
                        "playlist_url": body.playlist_url,
                    },
                )
                return SyncTriggerResponse(
                    message="Sync already exists (idempotent response)",
                    task_id=None,
                    status_url=None,
                    sync_id=existing_sync.id,
                )

            # No existing sync with this execution_id
            if body.schedule_id is not None:
                # Scheduled sync: verify the schedule exists and belongs to user
                schedule = await session.execute(
                    select(ScheduledPlaylistSync).where(
                        ScheduledPlaylistSync.id == body.schedule_id,
                        ScheduledPlaylistSync.user_id == user_id,
                    )
                )
                schedule_record = schedule.scalar_one_or_none()
                if not schedule_record:
                    raise SyncNotFoundError("Schedule not found")
                # Single-target trigger: exactly one upfront-counted slot.
                dispatch_token = await acquire_dispatch_lock_async(body.schedule_id, child_count=1)
                if dispatch_token is None:
                    raise SyncConflictError(
                        f"A sync for schedule {body.schedule_id} is already in progress"
                    )
                # Persist the idempotency key on the schedule so a retried
                # request with the same execution_id resolves to this sync
                # instead of triggering a second run. The id is read before the
                # commit — expire_on_commit would otherwise turn the attribute
                # access into an implicit (non-awaitable) IO in the async session.
                # PRE-ENQUEUE DURABLE CHECKPOINT (T61b census, preserved by
                # name): this commit must be durable before the broker
                # publish below — the worker resolves the schedule and its
                # execution_id by id the moment it picks the task up. It is
                # deliberately NOT folded into a flush-only UoW;
                # _discard_unenqueued_sync is the compensation boundary
                # when the publish is refused.
                try:
                    sync_id = schedule_record.id
                    previous_execution_id = schedule_record.execution_id
                    schedule_record.execution_id = execution_id
                    await session.commit()
                except Exception:
                    await release_dispatch_lock_async(body.schedule_id, dispatch_token)
                    raise
            else:
                # Ad-hoc sync: create new sync record NOW (before enqueueing task)
                # This ensures the unique constraint on (user_id, execution_id) is
                # checked in the API handler, not in the worker
                new_sync = ScheduledPlaylistSync(
                    user_id=user_id,
                    source=body.source,
                    source_url=body.playlist_url,
                    target_playlist_name=body.target_playlist_name or body.playlist_url,
                    schedule_interval=AD_HOC_INTERVAL,
                    is_active=False,
                    next_sync_at=datetime.now(UTC),
                    execution_id=execution_id,
                )
                session.add(new_sync)
                try:
                    await session.flush()
                except IntegrityError as exc:
                    # Only the idempotency index is recoverable here. Any other
                    # integrity error (foreign key, value overflow) is a real
                    # failure and must not be reported as "already exists".
                    if not is_execution_id_conflict(exc):
                        raise
                    # Race condition: another request created the same execution_id
                    await session.rollback()
                    existing = await session.execute(existing_stmt)
                    existing_sync = existing.scalar_one_or_none()
                    if existing_sync is None:
                        raise SyncConflictError(
                            "execution_id conflicts with an existing sync — "
                            "retry with a different key"
                        ) from exc
                    logger.info(
                        "Idempotent sync request (race): execution_id=%s, "
                        "sync_id=%s (already exists)",
                        execution_id,
                        existing_sync.id,
                    )
                    await log_event(
                        event_type="sync.idempotent_request",
                        resource_type="playlist",
                        resource_id=str(existing_sync.id),
                        summary=(
                            f"Sync request for {body.source} playlist "
                            f"(idempotent, sync already exists)"
                        ),
                        details={
                            "execution_id": execution_id,
                            "sync_id": existing_sync.id,
                            "playlist_url": body.playlist_url,
                        },
                    )
                    return SyncTriggerResponse(
                        message="Sync already exists (idempotent response)",
                        task_id=None,
                        status_url=None,
                        sync_id=existing_sync.id,
                    )
                # Read the generated id *before* committing: expire_on_commit
                # would otherwise turn the attribute access into an implicit
                # (non-awaitable) IO in the async session.
                sync_id = new_sync.id
                # The session is closed when the block exits — without an
                # explicit commit the INSERT would be rolled back and the
                # worker would never find the record.
                # PRE-ENQUEUE DURABLE CHECKPOINT (T61b census, preserved by
                # name): same rationale as the scheduled branch above — the
                # row must be visible to the worker before the broker
                # publish, so this stays a commit, not a flush-only join.
                await session.commit()
                logger.info(
                    "Created ad-hoc sync record id=%s with execution_id=%s",
                    sync_id,
                    execution_id,
                )

        # Now enqueue the task with the sync_id. `.delay()` is blocking
        # broker I/O, so it runs off the event loop; on failure the dispatch
        # lock (when taken) is released before discarding the record.
        try:
            task = await asyncio.to_thread(
                dispatch_sync_task,
                playlist_url=body.playlist_url,
                source=body.source,
                target_ids=[body.target_id],
                schedule_id=body.schedule_id,
                target_playlist_name=body.target_playlist_name,
                execution_id=execution_id,
                user_id=user_id,
                sync_id=sync_id,
                dispatch_token=dispatch_token,
            )
        except Exception as exc:
            if body.schedule_id is not None:
                await release_dispatch_lock_async(body.schedule_id, dispatch_token)
            # The broker refused the task: undo the record created above so no
            # phantom sync is left behind.
            logger.error("Failed to enqueue sync task for sync %s: %s", sync_id, exc)
            await self._discard_unenqueued_sync(
                sync_id=sync_id,
                schedule_id=body.schedule_id,
                previous_execution_id=previous_execution_id,
                session=session,
            )
            raise SyncEnqueueError("Failed to start sync job") from exc

        # Register task → sync before answering. The worker registers the
        # mapping too, but only once it picks the task up; a client that polls
        # the status URL right away would otherwise get a 404.
        await register_sync_task_async(sync_id, task.id)

        # Real-time update for this user's open WebSocket clients only.
        await broadcast_sync_event(
            user_id,
            "sync_started",
            {"sync_id": sync_id, "task_id": task.id, "source": body.source},
        )

        logger.info(
            "Triggered sync task %s for %s playlist (execution_id=%s, sync_id=%s)",
            task.id,
            body.source,
            execution_id,
            sync_id,
        )

        await log_event(
            event_type="sync.manually_triggered",
            resource_type="playlist",
            resource_id=str(body.schedule_id) if body.schedule_id is not None else None,
            summary=f"Sync triggered for {body.source} playlist - {body.playlist_url}",
            details={
                "playlist_url": body.playlist_url,
                "source": body.source,
                "target_id": body.target_id,
                "schedule_id": body.schedule_id,
                "execution_id": execution_id,
                "sync_id": sync_id,
            },
        )

        return SyncTriggerResponse(
            message="Sync job started successfully.",
            task_id=task.id,
            status_url=f"/api/v1/syncs/status/{task.id}",
            sync_id=sync_id,
        )


_sync_service: SyncService | None = None


def get_sync_service() -> SyncService:
    global _sync_service
    if _sync_service is None:
        _sync_service = SyncService()
    return _sync_service


def reset_sync_service() -> None:
    global _sync_service
    _sync_service = None
