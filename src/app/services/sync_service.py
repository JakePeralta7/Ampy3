"""SyncService — async business logic for sync API endpoints."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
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
from src.app.services import get_sync_target, list_sync_targets
from src.app.services.audit import log_event
from src.app.services.sync_tasks import (
    get_fetch_phase_async,
    get_sync_id_for_task_async,
    register_sync_task_async,
)
from src.app.services.websocket_manager import broadcast_sync_event
from src.app.worker.tasks import get_sync_status_task, match_track_task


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


class SyncNotFoundError(NotFoundError):
    """Raised when a sync record is missing or not owned by the user."""

    default_message = "Sync not found"


class SyncValidationError(ValidationFailedError):
    """Raised when a trigger request fails validation."""


class SyncConflictError(ConflictError):
    """Raised when an execution_id conflicts and no row can be resolved."""


class SyncEnqueueError(AppError):
    """Raised when the broker refuses the sync task."""

    status_code = 500
    default_message = "Failed to start sync job"


class SyncTargetUnavailableError(UpstreamUnavailableError):
    """Raised when the sync target cannot produce an answer (e.g. playlist URL)."""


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

    # ── Formatting helpers ────────────────────────────────────────

    @staticmethod
    def get_source_display_name(source: str) -> str:
        return _SOURCE_DISPLAY_NAMES.get(source, source)

    @staticmethod
    def _track_targets(track) -> list[TrackTarget]:
        return [
            TrackTarget(
                target_id=t.target_id,
                item_id=t.item_id,
                title=t.title,
                artist_name=t.artist_name,
                album_name=t.album_name,
                duration=t.duration,
            )
            for t in track.targets
        ]

    @classmethod
    def _sync_diff_item(cls, track) -> SyncDiffItem:
        return SyncDiffItem(
            source_title=track.source_title,
            source_artist=track.source_artist,
            source_album=track.source_album,
            targets=cls._track_targets(track),
        )

    @classmethod
    def build_track_response(
        cls, sync_record: ScheduledPlaylistSync, playlist_id: str
    ) -> SyncTracksResponse:
        all_rows: list[PlaylistTrack] = list(sync_record.tracks)
        matched_rows = [r for r in all_rows if r.targets]
        unmatched_rows = [r for r in all_rows if not r.targets]
        matched_count = len(matched_rows)
        failed_count = len(unmatched_rows)

        track_details: list[TrackDetail] = []
        formatted_all: list[dict[str, Any]] = []
        for r in all_rows:
            targets = [
                TrackTarget(
                    target_id=t.target_id,
                    item_id=t.item_id,
                    title=t.title,
                    artist_name=t.artist_name,
                    album_name=t.album_name,
                    duration=t.duration,
                )
                for t in r.targets
            ]
            is_matched = len(targets) > 0
            if is_matched:
                first_target = targets[0]
                formatted_all.append(
                    {
                        "item_id": first_target.item_id,
                        "title": first_target.title or r.source_title or "Unknown",
                        "artist_name": first_target.artist_name or r.source_artist or "Unknown",
                        "album_name": first_target.album_name or r.source_album or "Unknown",
                        "duration": (
                            first_target.duration
                            if first_target.duration is not None
                            else (r.source_duration_ms // 1000 if r.source_duration_ms else 0)
                        ),
                        "status": "matched",
                        "match_rate": "\u2713 Matched",
                    }
                )
            else:
                formatted_all.append(
                    {
                        "title": r.source_title or "Unknown",
                        "artist_name": r.source_artist or "Unknown",
                        "album_name": r.source_album or "Unknown",
                        "duration": (r.source_duration_ms // 1000) if r.source_duration_ms else 0,
                        "status": "unmatched",
                        "match_rate": "\u2717 Unmatched",
                    }
                )
            track_details.append(
                TrackDetail(
                    source=TrackSource(
                        source_id=_SOURCE_DISPLAY_NAMES.get(sync_record.source, sync_record.source),
                        item_id=r.item_id,
                        title=r.source_title,
                        artist_name=r.source_artist,
                        album_name=r.source_album,
                        duration_ms=r.source_duration_ms,
                    ),
                    targets=targets,
                )
            )

        formatted_matched = [t for t in formatted_all if t["status"] == "matched"]
        formatted_unmatched = [t for t in formatted_all if t["status"] == "unmatched"]

        total_tracks = matched_count + failed_count
        match_rate = f"{matched_count}/{total_tracks}" if total_tracks > 0 else "0/0"
        match_percentage = int(matched_count / total_tracks * 100) if total_tracks > 0 else 0

        return SyncTracksResponse(
            playlist_id=playlist_id,
            source=sync_record.source,
            tracks=formatted_all,
            matched_tracks=formatted_matched,
            unmatched_tracks=formatted_unmatched,
            track_details=track_details,
            total_count=total_tracks,
            matched_count=matched_count,
            failed_count=failed_count,
            total_source_tracks=total_tracks,
            match_rate=match_rate,
            match_percentage=match_percentage,
        )

    @staticmethod
    def _newest_run_per_target(runs: list) -> list:
        newest: dict[str, Any] = {}
        for run in runs:
            current = newest.get(run.target_id)
            if current is None or run.id > current.id:
                newest[run.target_id] = run
        return [r for r in runs if newest.get(r.target_id) is r]

    @classmethod
    def select_execution(cls, runs: list, run_id: int) -> list:
        for run in runs:
            if run.id == run_id:
                if not run.execution_id:
                    return [run]
                matched = [r for r in runs if r.execution_id == run.execution_id]
                return cls._newest_run_per_target(matched)
        return []

    @staticmethod
    def _parse_fetch_started(started_iso: str | None) -> datetime | None:
        if not started_iso:
            return None
        try:
            ts = datetime.fromisoformat(started_iso)
        except ValueError:
            return None
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)

    @classmethod
    def is_stale_fetch_phase(cls, fetch_phase: dict | None) -> bool:
        if not fetch_phase:
            return False
        phase_running = fetch_phase.get("status") == "running"
        phase_started = (
            cls._parse_fetch_started(fetch_phase.get("started_at")) if fetch_phase else None
        )
        return bool(
            phase_running
            and phase_started is not None
            and (datetime.now(UTC) - phase_started).total_seconds() > _STALE_FETCH_PHASE_SECONDS
        )

    # ── Status ────────────────────────────────────────────────────

    @staticmethod
    async def _celery_task_is_pending(task_id: str) -> bool:
        try:
            status = await asyncio.to_thread(get_sync_status_task, task_id)
        except Exception as e:
            logger.warning("Failed to read Celery status for task %s: %s", task_id, e)
            return False
        return status.get("status") == "PENDING"

    async def get_sync_status(self, task_id: str, user_id: str) -> dict[str, Any]:
        sync_id = await get_sync_id_for_task_async(task_id)
        if not sync_id:
            if await self._celery_task_is_pending(task_id):
                return {"task_id": task_id, "status": "PENDING", "ready": False, "result": None}
            raise SyncNotFoundError("Task not found")

        async with AsyncSessionLocal() as session:
            sync = await session.execute(
                select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == sync_id)
            )
            sync_record = sync.scalar_one_or_none()
            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError("Task not found")

        return await asyncio.to_thread(get_sync_status_task, task_id)

    # ── Tracks / open URL / unmatched ─────────────────────────────

    async def get_sync_tracks(self, sync_id: int, user_id: str) -> SyncTracksResponse:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(ScheduledPlaylistSync)
                .where(ScheduledPlaylistSync.id == sync_id)
                .options(
                    selectinload(ScheduledPlaylistSync.schedule_targets),
                    selectinload(ScheduledPlaylistSync.tracks).selectinload(PlaylistTrack.targets),
                )
            )
            result = await session.execute(stmt)
            sync_record = result.scalars().first()

            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError(f"Sync {sync_id} not found")

            return self.build_track_response(
                sync_record,
                playlist_id=sync_record.target_playlist_id or str(sync_id),
            )

    async def get_sync_open_url(
        self, sync_id: int, user_id: str, target_id: str
    ) -> TargetOpenUrlResponse:
        async with AsyncSessionLocal() as session:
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

    async def get_unmatched_tracks(self, user_id: str, limit: int = 50) -> list[UnmatchedTrackOut]:
        async with AsyncSessionLocal() as session:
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

    async def get_sync_history(self, sync_id: int, user_id: str) -> list[SyncRunOut]:
        async with AsyncSessionLocal() as session:
            await self._get_user_sync(session, sync_id, user_id)

            stmt = (
                select(SyncRun)
                .where(SyncRun.sync_id == sync_id)
                .options(selectinload(SyncRun.tracks))
                .order_by(SyncRun.created_at.desc())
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
        self, sync_id: int, user_id: str, run_id: int | None = None
    ) -> PipelineStatusResponse:
        async with AsyncSessionLocal() as session:
            sync_record = await self._get_user_sync(session, sync_id, user_id)

            runs_stmt = (
                select(SyncRun).where(SyncRun.sync_id == sync_id).order_by(SyncRun.created_at.asc())
            )
            runs_result = await session.execute(runs_stmt)
            runs = list(runs_result.scalars().all())

            fetch_phase = await get_fetch_phase_async(sync_id)
            phase_exec_id = fetch_phase.get("execution_id") if fetch_phase else None
            target_runs: list[SyncRun] = []
            selected_execution_id: str | None = None
            if run_id is not None:
                for run in runs:
                    if run.id == run_id:
                        selected_execution_id = run.execution_id
                        break
                target_runs = self.select_execution(runs, run_id)
                if not target_runs:
                    raise SyncNotFoundError(f"Run {run_id} not found for sync {sync_id}")
            elif phase_exec_id:
                target_runs = [r for r in runs if r.execution_id == phase_exec_id]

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
        self, sync_id: int, user_id: str, from_run: int, to_run: int
    ) -> SyncDiffResponse:
        async with AsyncSessionLocal() as session:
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

            def track_key(t: SyncRunTrack) -> str | None:
                return t.item_id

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
        self, sync_id: int, user_id: str, target_id: str, item_id: str | None, title: str
    ) -> MatchTrackResponse:
        async with AsyncSessionLocal() as session:
            stmt = select(ScheduledPlaylistSync).where(ScheduledPlaylistSync.id == sync_id)
            result = await session.execute(stmt)
            sync_record = result.scalar_one_or_none()
            if not sync_record or sync_record.user_id != user_id:
                raise SyncNotFoundError(f"Sync {sync_id} not found")

        task = match_track_task.delay(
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
    ) -> None:
        """Undo the sync record created for a task that could not be enqueued.

        The record is created before the task is published so the idempotency
        constraint can be enforced in the API. If the publish fails the record
        would linger as a phantom sync: listed in the UI, never populated, never
        completed.
        """
        if sync_id is None:
            return
        try:
            async with AsyncSessionLocal() as session:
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

    async def trigger_sync(self, body: SyncTriggerRequest, user_id: str) -> SyncTriggerResponse:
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
        # runs for the same schedule and duplicates every track row. Acquire it
        # before any row is written so a conflict leaves no phantom sync behind.
        from src.app.services.scheduler import (
            acquire_dispatch_lock,
            dispatch_sync_task,
            release_dispatch_lock,
        )

        dispatch_token = None
        if body.schedule_id is not None:
            dispatch_token = acquire_dispatch_lock(body.schedule_id, 1)
            if dispatch_token is None:
                raise SyncConflictError(
                    f"A sync for schedule {body.schedule_id} is already in progress"
                )

        async with AsyncSessionLocal() as session:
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
                # Persist the idempotency key on the schedule so a retried
                # request with the same execution_id resolves to this sync
                # instead of triggering a second run. The id is read before the
                # commit — expire_on_commit would otherwise turn the attribute
                # access into an implicit (non-awaitable) IO in the async session.
                sync_id = schedule_record.id
                previous_execution_id = schedule_record.execution_id
                schedule_record.execution_id = execution_id
                await session.commit()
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
                await session.commit()
                logger.info(
                    "Created ad-hoc sync record id=%s with execution_id=%s",
                    sync_id,
                    execution_id,
                )

        # Now enqueue the task with the sync_id
        try:
            task = dispatch_sync_task(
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
            release_dispatch_lock(body.schedule_id, dispatch_token)
            # The broker refused the task: undo the record created above so no
            # phantom sync is left behind.
            logger.error("Failed to enqueue sync task for sync %s: %s", sync_id, exc)
            await self._discard_unenqueued_sync(
                sync_id=sync_id,
                schedule_id=body.schedule_id,
                previous_execution_id=previous_execution_id,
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
