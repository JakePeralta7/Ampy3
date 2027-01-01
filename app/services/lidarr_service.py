"""Lidarr integration services: unmatched-artist listing and durable manual artist adds.

The listing path is read-only (persists nothing). The add path writes a
durable ``lidarr_add_run`` outbox row plus per-artist ``lidarr_artist_add``
idempotency rows keyed by ``(connection_id, foreign_artist_id)``. Secret
material (the decrypted API key) never leaves this module's local call frames
and is never persisted, logged or returned.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import (
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)
from app.core.integrations.grouping import TrackEntry, group_unmatched_tracks
from app.core.integrations.lidarr.config import LidarrConnectionConfig
from app.core.integrations.lidarr.gateway import LidarrGateway, LidarrGatewayError
from app.core.integrations.lidarr.matching import classify_lookup
from app.core.integrations.registry import IntegrationRegistry
from app.models import (
    IntegrationConnection,
    LidarrAddAttempt,
    LidarrAddRun,
    LidarrArtistAdd,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    ScheduleTarget,
)
from app.services import lidarr_cache
from app.services.crypto import DecryptionError, decrypt_token
from app.services.integration_domain import (
    ArtistSelection,
    LastAddRunView,
    PreviewArtistView,
    PreviewCandidateView,
    PreviewExampleView,
    PreviewResultView,
    PreviewSortField,
    PreviewSortOrder,
    PushAccepted,
    ResolveResultView,
)
from app.services.integration_service import _target_name_for_connection
from app.services.trusted_cas import refresh_tls_context, refresh_tls_context_sync

logger = logging.getLogger(__name__)

# Caps and scheduling (bounded, test-injectable through monkeypatch).
MAX_PREVIEW_CANDIDATES = 20
MAX_RESOLVE_CANDIDATES = 5
MAX_RESOLVE_TERM_LENGTH = 120
MAX_ADD_ITEMS_PER_RUN = 20
MAX_ADDS_PER_CONNECTION_PER_DAY = 50
MAX_ARTIST_ATTEMPTS = 3
MAX_RUN_ATTEMPTS = 3
RUN_LEASE_DURATION = timedelta(minutes=15)
RUN_BACKOFF_SECONDS: tuple[float, ...] = (60.0, 300.0, 900.0)
PREVIEW_LOOKUP_SPACING_SECONDS = 0.2
PREVIEW_DEADLINE_SECONDS = 55.0
RESOLVE_DEADLINE_SECONDS = 20.0
ADD_REQUEST_SPACING_SECONDS = 0.5

CONNECTION_STATE_OK = "ok"
CONNECTION_STATE_DISCONNECTED = "disconnected"
CONNECTION_STATE_CIRCUIT_OPEN = "circuit_open"

RUN_STATE_PENDING = "pending"
RUN_STATE_IN_FLIGHT = "in_flight"
RUN_STATE_DONE = "done"
RUN_STATE_FAILED = "failed"
RUN_STATE_DEAD = "dead"
_OPEN_RUN_STATES = (RUN_STATE_PENDING, RUN_STATE_IN_FLIGHT)

ADD_STATE_PENDING = "pending"
ADD_STATE_ADDED = "added"
ADD_STATE_EXISTS = "exists"
ADD_STATE_FAILED = "failed"
ADD_STATE_SKIPPED = "skipped"
_TERMINAL_ADD_STATES = (ADD_STATE_ADDED, ADD_STATE_EXISTS)
_RETRYABLE_ADD_ERRORS = frozenset(
    {"transient_error", "rate_limited", "conflict", "credential_rejected", "max_attempts_exhausted"}
)
_PERMANENT_ADD_ERRORS = frozenset({"config_error", "validation_failed"})
_COUNT_KEYS = ("added", "existing", "ambiguous", "skipped", "failed")


def _svc() -> Any:
    """The ``integration_service`` facade holding mutable test hooks."""
    from app.services import integration_service

    return integration_service


def _now() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _empty_counts() -> dict[str, int]:
    return {key: 0 for key in _COUNT_KEYS}


def _safe_summary(text: str | None, *, api_key: str | None = None, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    if api_key:
        value = value.replace(api_key, "[redacted]")
    if len(value) > limit:
        value = value[: limit - 3] + "..."
    return value


def _validation_failed(exc: ValidationError) -> ValidationFailedError:
    errors: dict[str, str] = {}
    issues: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ())) or "config"
        msg = str(error.get("msg", "Invalid value"))
        issues.append(f"{loc}: {msg}")
        if loc not in errors:
            errors[loc] = msg
    return ValidationFailedError(
        f"Invalid integration configuration: {'; '.join(issues)}", details=errors
    )


def _integration_class(integration_id: str) -> type:
    try:
        return IntegrationRegistry.get(integration_id)
    except KeyError as exc:
        raise NotFoundError(str(exc)) from exc


def _require_preview_integration(integration_id: str) -> type:
    integration = _integration_class(integration_id)
    if not any(capability.value == "preview_push" for capability in integration.capabilities):
        raise NotFoundError(f"Integration '{integration_id}' does not support unmatched artists.")
    return integration


async def _connection_for(
    session: AsyncSession, *, integration_id: str, target_id: str
) -> IntegrationConnection | None:
    stmt = select(IntegrationConnection).where(
        IntegrationConnection.integration_id == integration_id,
        IntegrationConnection.target_id == target_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _require_enabled_connection(
    session: AsyncSession, *, integration: type, integration_id: str, target_id: str
) -> IntegrationConnection:
    _target_name_for_connection(integration, target_id)
    connection = await _connection_for(session, integration_id=integration_id, target_id=target_id)
    if connection is None:
        raise ConflictError(
            f"The {integration.display_name} connection must be configured, enabled, and have a "
            "saved API key before continuing.",
            details={"code": "connection_not_configured"},
        )
    if not connection.enabled or connection.state == CONNECTION_STATE_DISCONNECTED:
        raise ConflictError(
            f"The {integration.display_name} connection must be enabled with a saved API key "
            "before continuing.",
            details={"code": "connection_not_configured"},
        )
    if not (connection.secrets or {}).get("api_key"):
        raise ConflictError(
            f"The {integration.display_name} connection has no saved API key. "
            "Save an API key first.",
            details={"code": "connection_not_configured"},
        )
    return connection


def _decrypt_connection_key(connection: IntegrationConnection) -> str:
    ciphertext = (connection.secrets or {}).get("api_key")
    if not ciphertext:
        raise ConflictError(
            "The connection has no saved API key. Save an API key first.",
            details={"code": "connection_not_configured"},
        )
    try:
        plaintext = decrypt_token(ciphertext)
    except DecryptionError as exc:
        raise ValidationFailedError(
            "The stored api_key cannot be decrypted (the secret key may have rotated). "
            "Re-enter the api_key and save."
        ) from exc
    if not plaintext:
        raise ValidationFailedError("The stored api_key is empty. Re-enter the api_key and save.")
    return plaintext


def _connection_config(connection: IntegrationConnection) -> LidarrConnectionConfig:
    try:
        return LidarrConnectionConfig.model_validate(dict(connection.config or {}))
    except ValidationError as exc:
        raise _validation_failed(exc) from exc


async def load_unmatched_artist_groups(session: AsyncSession) -> Any:
    """Project every unmatched active-sync track (unmatched for at least one target)."""
    matched_target = aliased(PlaylistTrackTarget)
    has_unmatched_target = (
        select(ScheduleTarget.id)
        .outerjoin(
            matched_target,
            and_(
                matched_target.playlist_track_id == PlaylistTrack.id,
                matched_target.target_id == ScheduleTarget.target_id,
            ),
        )
        .where(
            ScheduleTarget.sync_id == ScheduledPlaylistSync.id,
            matched_target.id.is_(None),
        )
        .exists()
    )
    rows = (
        await session.execute(
            select(PlaylistTrack, ScheduledPlaylistSync)
            .join(ScheduledPlaylistSync, PlaylistTrack.sync_id == ScheduledPlaylistSync.id)
            .where(ScheduledPlaylistSync.is_active.is_(True), has_unmatched_target)
            .order_by(
                ScheduledPlaylistSync.id,
                PlaylistTrack.position,
                PlaylistTrack.id,
            )
        )
    ).all()
    entries = [
        TrackEntry(
            sync_id=sync_row.id,
            playlist_track_id=track.id,
            source=sync_row.source,
            playlist_name=sync_row.target_playlist_name,
            position=track.position,
            item_id=track.item_id,
            title=track.source_title,
            artist=track.source_artist,
            album=track.source_album,
            duration_ms=track.source_duration_ms,
            matched=False,
            recency=_ensure_utc(sync_row.last_synced_at)
            or _ensure_utc(sync_row.updated_at)
            or _ensure_utc(sync_row.created_at),
        )
        for track, sync_row in rows
    ]
    return group_unmatched_tracks(entries)


def _artist_playlist_count(group: Any) -> int:
    """Distinct playlists (sync schedules) featuring any unmatched track of an artist."""
    playlist_ids = {
        occurrence.sync_id for track in group.tracks for occurrence in track.occurrences
    }
    if not playlist_ids:
        playlist_ids = {track.sync_id for track in group.tracks}
    return len(playlist_ids)


def _sort_artist_groups(
    groups: list[Any],
    *,
    sort_by: PreviewSortField,
    sort_order: PreviewSortOrder,
    playlist_counts: dict[str, int],
) -> list[Any]:
    reverse = sort_order == "desc"
    if sort_by == "tracks":
        return sorted(
            groups,
            key=lambda group: (
                -len(group.tracks) if reverse else len(group.tracks),
                group.artist_display.casefold(),
                group.artist_key,
            ),
        )
    if sort_by == "playlists":
        return sorted(
            groups,
            key=lambda group: (
                -playlist_counts.get(group.artist_key, 0)
                if reverse
                else playlist_counts.get(group.artist_key, 0),
                group.artist_display.casefold(),
                group.artist_key,
            ),
        )
    return sorted(
        groups,
        key=lambda group: (group.artist_display.casefold(), group.artist_key),
        reverse=reverse,
    )


def _normalize_preview_query(q: str | None) -> str | None:
    if not isinstance(q, str):
        return None
    normalized = q.strip()
    return normalized or None


def _artist_examples(group: Any, *, limit: int = 3) -> list[PreviewExampleView]:
    """Bounded provenance examples from grouped track occurrences."""
    examples: list[PreviewExampleView] = []
    seen: set[tuple[int | None, str | None, str | None]] = set()
    for track in group.tracks:
        for occ in getattr(track, "occurrences", ()):
            track_title = (occ.title or "").strip() or None
            playlist_name = (occ.playlist_name or "").strip() or None
            sync_id = occ.sync_id
            key = (sync_id, track_title, playlist_name)
            if key in seen:
                continue
            seen.add(key)
            examples.append(
                PreviewExampleView(
                    track_title=track_title,
                    playlist_name=playlist_name,
                    sync_id=sync_id,
                )
            )
            if len(examples) >= limit:
                return examples
        if not getattr(track, "occurrences", ()):
            # Defensive fallback for unexpected grouping shapes.
            track_title = (getattr(track, "title", "") or "").strip() or None
            playlist_name = (getattr(track, "playlist_name", "") or "").strip() or None
            sync_id = getattr(track, "sync_id", None)
            key = (sync_id, track_title, playlist_name)
            if key in seen:
                continue
            seen.add(key)
            examples.append(
                PreviewExampleView(
                    track_title=track_title,
                    playlist_name=playlist_name,
                    sync_id=sync_id,
                )
            )
            if len(examples) >= limit:
                return examples
    return examples


async def preview_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    actor_user_id: str | None = None,
    offset: int = 0,
    sort_by: PreviewSortField = "artist",
    sort_order: PreviewSortOrder = "asc",
    q: str | None = None,
    refresh: bool = False,
) -> PreviewResultView:
    """Read-only Lidarr lookup/classification page for unmatched local artists."""
    integration = _require_preview_integration(integration_id)
    connection = await _require_enabled_connection(
        session, integration=integration, integration_id=integration_id, target_id=target_id
    )
    if (
        connection.state == CONNECTION_STATE_CIRCUIT_OPEN
        and connection.last_error_code == "credential_rejected"
    ):
        raise ConflictError(
            "Lidarr rejected the API key (HTTP 401). "
            "Update the API key and save before loading Missing Artists.",
            details={"code": "credential_circuit_open"},
        )
    config = _connection_config(connection)
    api_key = _decrypt_connection_key(connection)
    # Multi-replica freshness: pick up trusted CAs changed by another web
    # replica before opening the Lidarr TLS session.
    await refresh_tls_context(session)
    grouping = await load_unmatched_artist_groups(session)
    all_groups = list(grouping.artists)
    playlist_counts = {group.artist_key: _artist_playlist_count(group) for group in all_groups}
    ordered_groups = _sort_artist_groups(
        all_groups,
        sort_by=sort_by,
        sort_order=sort_order,
        playlist_counts=playlist_counts,
    )
    unmatched_count = len(ordered_groups)
    normalized_q = _normalize_preview_query(q)
    if normalized_q is None:
        filtered_groups = ordered_groups
    else:
        needle = normalized_q.casefold()
        filtered_groups = [
            group for group in ordered_groups if needle in group.artist_display.casefold()
        ]
    filtered_unmatched_count = len(filtered_groups)
    requested_offset = max(0, int(offset))
    if filtered_unmatched_count == 0:
        page_offset = 0
    elif requested_offset >= filtered_unmatched_count:
        # Clamp a stale page offset to the last page when the filtered count
        # shrinks between page requests instead of returning an empty page.
        page_offset = (
            (filtered_unmatched_count - 1) // MAX_PREVIEW_CANDIDATES
        ) * MAX_PREVIEW_CANDIDATES
    else:
        page_offset = requested_offset
    selected_groups = filtered_groups[page_offset : page_offset + MAX_PREVIEW_CANDIDATES]
    selected_keys = [group.artist_key for group in selected_groups]

    existing_ids = (
        None
        if refresh
        else await lidarr_cache.get_existing_artist_ids(connection.id, connection.revision)
    )
    cached_lookups = (
        {}
        if refresh
        else await lidarr_cache.get_lookup_results(
            connection.id, connection.revision, selected_keys
        )
    )
    lookup_by_key: dict[str, list[dict[str, Any]]] = {
        group.artist_key: cached_lookups[group.artist_key]
        for group in selected_groups
        if group.artist_key in cached_lookups
    }
    misses = [group for group in selected_groups if group.artist_key not in lookup_by_key]

    if selected_groups:
        fresh_lookups: dict[str, list[dict[str, Any]]] = {}
        fetched_existing_ids: frozenset[str] | None = None
        try:
            if existing_ids is None or misses:
                async with LidarrGateway(config, api_key) as gateway:
                    async with asyncio.timeout(PREVIEW_DEADLINE_SECONDS):
                        if existing_ids is None:
                            existing_ids = await gateway.list_artist_foreign_ids()
                            fetched_existing_ids = existing_ids
                        for index, group in enumerate(misses):
                            if index > 0 and PREVIEW_LOOKUP_SPACING_SECONDS > 0:
                                await asyncio.sleep(PREVIEW_LOOKUP_SPACING_SECONDS)
                            results = await gateway.lookup_artist(group.artist_display)
                            lookup_by_key[group.artist_key] = results
                            fresh_lookups[group.artist_key] = results
        except TimeoutError as exc:
            raise UpstreamUnavailableError(
                "Loading missing artists from Lidarr timed out. Check that Lidarr is reachable "
                "and try Refresh."
            ) from exc
        except LidarrGatewayError as exc:
            raise UpstreamUnavailableError(exc.message) from exc
        # Cache writes are best-effort and bounded independently, so a slow
        # Valkey cannot consume the Lidarr request deadline.
        if fetched_existing_ids is not None:
            await lidarr_cache.set_existing_artist_ids(
                connection.id, connection.revision, fetched_existing_ids
            )
        if fresh_lookups:
            await lidarr_cache.set_lookup_results(connection.id, connection.revision, fresh_lookups)
        assert existing_ids is not None
    else:
        existing_ids = frozenset()
    items: list[PreviewArtistView] = []
    for group in selected_groups:
        results = [
            {
                **result,
                "in_lidarr": bool(result.get("in_lidarr"))
                or result.get("foreign_artist_id") in existing_ids,
            }
            for result in lookup_by_key[group.artist_key]
        ]
        classification = classify_lookup(
            group.artist_display,
            results,
            existing_foreign_ids=existing_ids,
        )
        items.append(
            PreviewArtistView(
                artist_key=group.artist_key,
                artist_display=group.artist_display,
                track_count=len(group.tracks),
                playlist_count=playlist_counts.get(group.artist_key, 0),
                match_state=classification.state,
                candidates=[
                    PreviewCandidateView(
                        foreign_artist_id=candidate.foreign_artist_id,
                        artist_name=candidate.artist_name,
                        disambiguation=candidate.disambiguation,
                        in_lidarr=candidate.in_lidarr,
                    )
                    for candidate in classification.candidates
                ],
                message=classification.message,
                examples=_artist_examples(group),
            )
        )

    counts = {key: 0 for key in ("ready", "ambiguous", "low_confidence", "not_found", "exists")}
    for item in items:
        counts[item.match_state] = counts.get(item.match_state, 0) + 1
    truncated = page_offset + len(items) < filtered_unmatched_count
    await _svc().log_event(
        f"integration.{integration_id}.previewed",
        f"{integration.display_name} unmatched-artist lookup completed",
        resource_type="integration_connection",
        resource_id=str(connection.id),
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "connection_id": connection.id,
            "unmatched_count": unmatched_count,
            "filtered_unmatched_count": filtered_unmatched_count,
            "item_count": len(items),
            "offset": page_offset,
            "page_size": MAX_PREVIEW_CANDIDATES,
            "truncated": truncated,
            **counts,
        },
        actor_user_id=actor_user_id,
    )
    return PreviewResultView(
        items=items,
        unmatched_count=unmatched_count,
        filtered_unmatched_count=filtered_unmatched_count,
        already_in_lidarr_count=counts.get("exists", 0),
        truncated=truncated,
        offset=page_offset,
        page_size=MAX_PREVIEW_CANDIDATES,
        q=normalized_q,
    )


def _canonical_mbid(value: str) -> str:
    try:
        parsed = uuid.UUID(str(value).strip())
    except (ValueError, AttributeError) as exc:
        raise ValidationFailedError(
            "The selected Lidarr artist id is not a valid MusicBrainz id.",
            details={"foreign_artist_id": "Invalid MusicBrainz id"},
        ) from exc
    return str(parsed)


def _normalize_mbid_input(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith("lidarr:"):
        raw = raw.split(":", 1)[1].strip()
    if not raw:
        raise ValidationFailedError(
            "The MusicBrainz id is not valid.",
            details={"foreign_artist_id": "Invalid MusicBrainz id"},
        )
    return _canonical_mbid(raw)


def _normalize_resolve_term(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationFailedError(
            "The search term is invalid.",
            details={"term": "Invalid search term"},
        )
    normalized = " ".join(value.split()).strip()
    if not normalized:
        return None
    if len(normalized) > MAX_RESOLVE_TERM_LENGTH:
        raise ValidationFailedError(
            f"The search term must be at most {MAX_RESOLVE_TERM_LENGTH} characters.",
            details={"term": f"Must be at most {MAX_RESOLVE_TERM_LENGTH} characters"},
        )
    return normalized


async def resolve_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    artist_key: str,
    foreign_artist_id: str | None = None,
    term: str | None = None,
    actor_user_id: str | None = None,
) -> ResolveResultView:
    """Read-only manual Lidarr lookup for one unmatched local artist.

    Accepts exactly one of a MusicBrainz id (UUID or ``lidarr:<mbid>``) or a
    custom search term. Returns bounded, sanitized candidates and persists
    nothing.
    """
    integration = _require_preview_integration(integration_id)
    connection = await _require_enabled_connection(
        session, integration=integration, integration_id=integration_id, target_id=target_id
    )
    if connection.state == CONNECTION_STATE_CIRCUIT_OPEN:
        if connection.last_error_code == "credential_rejected":
            raise ConflictError(
                "Lidarr rejected the API key (HTTP 401). "
                "Update the API key and save before resolving artists.",
                details={"code": "credential_circuit_open"},
            )
        raise ConflictError(
            "The Lidarr connection is temporarily unavailable (circuit open). Try again later.",
            details={"code": "connection_circuit_open"},
        )
    config = _connection_config(connection)
    api_key = _decrypt_connection_key(connection)

    normalized_artist_key = str(artist_key).strip()
    if not normalized_artist_key:
        raise ValidationFailedError(
            "An artist key is required.",
            details={"artist_key": "Artist key is required"},
        )

    normalized_mbid = _normalize_mbid_input(foreign_artist_id)
    normalized_term = _normalize_resolve_term(term)
    if (normalized_mbid is None) == (normalized_term is None):
        raise ValidationFailedError(
            "Provide exactly one of a MusicBrainz id or a search term.",
            details={"resolve": "Provide exactly one of foreign_artist_id or term"},
        )

    grouping = await load_unmatched_artist_groups(session)
    groups_by_key = {group.artist_key: group for group in grouping.artists}
    group = groups_by_key.get(normalized_artist_key)
    if group is None:
        raise ValidationFailedError(
            "The selected artist is no longer an unmatched local artist. Refresh Missing Artists.",
            details={"artist_key": "Stale artist selection; refresh Missing Artists"},
        )

    lookup_term = f"lidarr:{normalized_mbid}" if normalized_mbid is not None else normalized_term
    assert lookup_term is not None

    # Multi-replica freshness: pick up trusted CAs changed by another web
    # replica before opening the Lidarr TLS session.
    await refresh_tls_context(session)

    try:
        async with LidarrGateway(config, api_key) as gateway:
            async with asyncio.timeout(RESOLVE_DEADLINE_SECONDS):
                existing_ids = await gateway.list_artist_foreign_ids()
                results = await gateway.lookup_artist(lookup_term)
    except TimeoutError as exc:
        raise UpstreamUnavailableError(
            "Resolving the artist from Lidarr timed out. "
            "Check that Lidarr is reachable and try again."
        ) from exc
    except LidarrGatewayError as exc:
        raise UpstreamUnavailableError(exc.message) from exc

    bounded: list[dict[str, Any]] = []
    seen_foreign_ids: set[str] = set()
    for result in results:
        foreign = str(result.get("foreign_artist_id") or "").strip()
        if not foreign or foreign in seen_foreign_ids:
            continue
        seen_foreign_ids.add(foreign)
        candidate = {
            **result,
            "in_lidarr": bool(result.get("in_lidarr")) or foreign in existing_ids,
        }
        bounded.append(candidate)
        if len(bounded) >= MAX_RESOLVE_CANDIDATES:
            break

    candidates = [
        PreviewCandidateView(
            foreign_artist_id=str(item.get("foreign_artist_id") or ""),
            artist_name=str(item.get("artist_name") or ""),
            disambiguation=(str(item["disambiguation"]).strip() or None)
            if item.get("disambiguation")
            else None,
            in_lidarr=bool(item.get("in_lidarr")),
        )
        for item in bounded
        if item.get("foreign_artist_id") and item.get("artist_name")
    ]

    await _svc().log_event(
        f"integration.{integration_id}.resolved",
        f"{integration.display_name} manual artist resolve completed",
        resource_type="integration_connection",
        resource_id=str(connection.id),
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "connection_id": connection.id,
            "artist_key": normalized_artist_key,
            "mode": "mbid" if normalized_mbid is not None else "term",
            "candidate_count": len(candidates),
        },
        actor_user_id=actor_user_id,
    )
    return ResolveResultView(artist_key=normalized_artist_key, candidates=candidates)


def _run_in_progress_error() -> ConflictError:
    return ConflictError(
        "A Lidarr artist-add run is already queued or running. Wait for it to finish before "
        "starting another.",
        details={"code": "lidarr_run_in_progress"},
    )


async def _persist_lidarr_run(session: AsyncSession, run: LidarrAddRun) -> None:
    """Insert one open run atomically; the partial unique index is the tiebreaker."""
    session.add(run)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise _run_in_progress_error() from exc
    await session.refresh(run)


async def push_lidarr_selection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    selection: Sequence[ArtistSelection],
    actor_user_id: str | None = None,
) -> PushAccepted:
    """Validate one approved selection and enqueue a durable Lidarr add run."""
    integration = _require_preview_integration(integration_id)
    connection = await _require_enabled_connection(
        session, integration=integration, integration_id=integration_id, target_id=target_id
    )
    if not selection:
        raise ValidationFailedError(
            "Select at least one artist to add to Lidarr.",
            details={"selection": "Select at least one artist"},
        )
    if len(selection) > MAX_ADD_ITEMS_PER_RUN:
        raise ValidationFailedError(
            f"At most {MAX_ADD_ITEMS_PER_RUN} artists can be added per run.",
            details={"selection": f"Select at most {MAX_ADD_ITEMS_PER_RUN} artists"},
        )
    if (
        connection.state == CONNECTION_STATE_CIRCUIT_OPEN
        and connection.last_error_code == "credential_rejected"
    ):
        raise ConflictError(
            "Lidarr rejected the API key (HTTP 401). "
            "Update the API key and save before adding artists.",
            details={"code": "credential_circuit_open"},
        )
    _connection_config(connection)
    _decrypt_connection_key(connection)
    grouping = await load_unmatched_artist_groups(session)
    groups_by_key = {group.artist_key: group for group in grouping.artists}

    items: list[dict[str, str]] = []
    seen_mbids: set[str] = set()
    seen_keys: set[str] = set()
    for raw in selection:
        artist_key = str(raw.artist_key).strip()
        foreign_artist_id = _canonical_mbid(raw.foreign_artist_id)
        if artist_key in seen_keys or foreign_artist_id in seen_mbids:
            raise ValidationFailedError(
                "Each artist may only be selected once.",
                details={"selection": "Duplicate artist selection"},
            )
        seen_keys.add(artist_key)
        seen_mbids.add(foreign_artist_id)
        group = groups_by_key.get(artist_key)
        if group is None:
            raise ValidationFailedError(
                "A selected artist is no longer an unmatched local artist. "
                "Refresh Missing Artists.",
                details={"selection": "Stale artist selection; refresh Missing Artists"},
            )
        items.append(
            {
                "artist_key": artist_key,
                "artist_display": group.artist_display[:255],
                "foreign_artist_id": foreign_artist_id,
            }
        )

    # Serialize push per connection (PostgreSQL row lock) and rely on the
    # partial unique index on open runs as the cross-dialect atomic tiebreaker.
    locked_connection = (
        await session.execute(
            select(IntegrationConnection)
            .where(IntegrationConnection.id == connection.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if (
        locked_connection is None
        or not locked_connection.enabled
        or locked_connection.state == CONNECTION_STATE_DISCONNECTED
    ):
        raise ConflictError(
            f"The {integration.display_name} connection must be enabled with a saved API key "
            "before continuing.",
            details={"code": "connection_not_configured"},
        )
    connection = locked_connection
    connection_id = connection.id
    target_id_value = connection.target_id
    open_run = (
        await session.execute(
            select(LidarrAddRun)
            .where(
                LidarrAddRun.connection_id == connection_id,
                LidarrAddRun.state.in_(_OPEN_RUN_STATES),
            )
            .order_by(LidarrAddRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if open_run is not None:
        raise _run_in_progress_error()

    run = LidarrAddRun(
        connection_id=connection_id,
        correlation_id=str(uuid.uuid4()),
        state=RUN_STATE_PENDING,
        payload={
            "connection_id": connection_id,
            "target_id": target_id_value,
            "items": items,
        },
        counts=_empty_counts(),
        skipped={},
        attempts=0,
    )
    await _persist_lidarr_run(session, run)
    await _enqueue_lidarr_run_async(run.id)
    await _svc().log_event(
        f"integration.{integration_id}.add_run_queued",
        f"{integration.display_name} artist-add run queued for {len(items)} artist(s)",
        resource_type="integration_connection",
        resource_id=str(connection_id),
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "connection_id": connection_id,
            "run_id": run.id,
            "item_count": len(items),
        },
        actor_user_id=actor_user_id,
    )
    return PushAccepted(delivery_id=run.id, correlation_id=run.correlation_id)


# ── Last add run projection ─────────────────────────────────────


async def last_add_run_for_connection(
    session: AsyncSession, connection_id: int
) -> LastAddRunView | None:
    run = (
        await session.execute(
            select(LidarrAddRun)
            .where(LidarrAddRun.connection_id == connection_id)
            .order_by(LidarrAddRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if run is None:
        return None
    return _last_add_run_view(run)


def _last_add_run_view(run: LidarrAddRun) -> LastAddRunView:
    counts_raw = run.counts if isinstance(run.counts, dict) else {}
    skipped_raw = run.skipped if isinstance(run.skipped, dict) else {}
    counts = {
        key: max(0, int(counts_raw.get(key, 0) or 0)) for key in _COUNT_KEYS if key in counts_raw
    }
    skipped = {
        str(key): max(0, int(value or 0))
        for key, value in skipped_raw.items()
        if isinstance(value, (int, float))
    }
    return LastAddRunView(
        run_id=run.id,
        state=run.state,
        counts=counts,
        skipped=skipped,
        error_code=run.last_error_code,
        error_message=run.last_error_summary,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


# ── Enqueue helpers ─────────────────────────────────────────────


def _enqueue_lidarr_run(run_id: int, *, countdown: float | None = None) -> bool:
    """Best-effort Celery enqueue bounded by a short join timeout."""
    outcome: dict[str, bool] = {"ok": False}

    def _send() -> None:
        try:
            from app.worker.integration_tasks import lidarr_add_task

            if countdown is not None and countdown > 0:
                lidarr_add_task.apply_async(args=[run_id], countdown=countdown)
            else:
                lidarr_add_task.delay(run_id=run_id)
            outcome["ok"] = True
        except Exception:
            logger.warning(
                "Failed to enqueue Lidarr add run %s; the daily sweep will pick it up",
                run_id,
                exc_info=True,
            )

    worker = threading.Thread(target=_send, name="lidarr-enqueue", daemon=True)
    worker.start()
    worker.join(timeout=1.0)
    if worker.is_alive():
        logger.warning("Timed out enqueueing Lidarr add run %s; sweep will pick it up", run_id)
        return False
    return outcome["ok"]


async def _enqueue_lidarr_run_async(run_id: int, *, countdown: float | None = None) -> bool:
    try:
        return await asyncio.to_thread(_enqueue_lidarr_run, run_id, countdown=countdown)
    except Exception:
        logger.warning(
            "Failed to enqueue Lidarr add run %s; the daily sweep will pick it up",
            run_id,
            exc_info=True,
        )
        return False


# ── Durable worker processing ───────────────────────────────────


async def _gateway_add(
    gateway_cls: Any,
    config: LidarrConnectionConfig,
    api_key: str,
    foreign_artist_id: str,
    artist_name: str,
) -> str:
    async with gateway_cls(config, api_key) as gateway:
        return await gateway.add_artist(foreign_artist_id, artist_name)


def _audit_event(
    events: list[tuple[str, str, dict[str, Any]]],
    *,
    event: str,
    summary: str,
    details: dict[str, Any],
) -> None:
    events.append((f"integration.lidarr.{event}", summary, details))


def _emit_audit_events(events: list[tuple[str, str, dict[str, Any]]], *, actor: str | None) -> None:
    for event_type, summary, details in events:
        try:
            _svc().log_event_sync(
                event_type,
                summary,
                resource_type="integration_connection",
                resource_id=str(details.get("connection_id")),
                details=details,
                actor_user_id=actor,
            )
        except Exception:
            logger.warning("Failed to write Lidarr audit event %s", event_type, exc_info=True)


def _run_backoff(attempt: int) -> float:
    index = max(0, min(int(attempt) - 1, len(RUN_BACKOFF_SECONDS) - 1))
    return RUN_BACKOFF_SECONDS[index]


def _counts_from_rows(
    items: Sequence[dict[str, Any]],
    rows_by_mbid: dict[str, LidarrArtistAdd],
    *,
    skipped_items: dict[str, str] | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    counts = _empty_counts()
    skipped: dict[str, int] = {}
    skipped_map = skipped_items or {}
    for item in items:
        mbid = str(item.get("foreign_artist_id") or "")
        if mbid in skipped_map:
            counts["skipped"] += 1
            reason = skipped_map[mbid] or "skipped"
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        row = rows_by_mbid.get(mbid)
        if row is None:
            counts["skipped"] += 1
            skipped["daily_cap"] = skipped.get("daily_cap", 0) + 1
            continue
        if row.state == ADD_STATE_ADDED:
            counts["added"] += 1
        elif row.state == ADD_STATE_EXISTS:
            counts["existing"] += 1
        elif row.state == ADD_STATE_SKIPPED:
            counts["skipped"] += 1
            reason = row.last_error_code or "skipped"
            skipped[reason] = skipped.get(reason, 0) + 1
        elif row.state == ADD_STATE_FAILED:
            counts["failed"] += 1
        else:
            # Pending (transient error awaiting retry) is a failure for this
            # run's visible summary; a successful retry replaces the counts.
            counts["failed"] += 1
    return counts, skipped


def _daily_attempt_count(db: Any, connection_id: int, day_start: datetime) -> int:
    """Count outbound add attempts today (transactional ledger, plus legacy rows)."""
    ledger_count = int(
        db.execute(
            select(func.count())
            .select_from(LidarrAddAttempt)
            .where(
                LidarrAddAttempt.connection_id == connection_id,
                LidarrAddAttempt.attempted_at >= day_start,
            )
        ).scalar_one()
        or 0
    )
    # Compatibility fallback for rows created before the attempt ledger: a
    # distinct artist row with a recorded attempt today also consumes a slot.
    row_count = int(
        db.execute(
            select(func.count())
            .select_from(LidarrArtistAdd)
            .where(
                LidarrArtistAdd.connection_id == connection_id,
                LidarrArtistAdd.attempts > 0,
                LidarrArtistAdd.updated_at >= day_start,
            )
        ).scalar_one()
        or 0
    )
    return max(ledger_count, row_count)


def _prepare_attempt(
    factory: Any,
    *,
    run_id: int,
    connection_id: int,
    item: dict[str, Any],
    reference: datetime,
    lease_token: str,
) -> dict[str, Any]:
    """Decide whether one payload item needs an outbound add attempt."""
    with factory() as db:
        run = (
            db.execute(select(LidarrAddRun).where(LidarrAddRun.id == run_id).with_for_update())
            .scalars()
            .first()
        )
        if (
            run is None
            or run.state != RUN_STATE_IN_FLIGHT
            or run.lease_token is None
            or run.lease_token != lease_token
        ):
            return {"action": "lease_lost"}
        connection = (
            db.execute(
                select(IntegrationConnection)
                .where(IntegrationConnection.id == connection_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        if connection is None:
            return {"action": "lease_lost"}
        # Refresh the lease per item so long runs never look stale to the sweep.
        run.lease_expires_at = reference + RUN_LEASE_DURATION
        run.updated_at = reference
        mbid = str(item["foreign_artist_id"])
        row = (
            db.execute(
                select(LidarrArtistAdd)
                .where(
                    LidarrArtistAdd.connection_id == connection_id,
                    LidarrArtistAdd.foreign_artist_id == mbid,
                )
                .with_for_update()
            )
            .scalars()
            .first()
        )
        if row is not None and row.state in _TERMINAL_ADD_STATES:
            db.commit()
            return {"action": "local_terminal", "state": row.state}
        if (
            row is not None
            and row.state == ADD_STATE_FAILED
            and row.last_error_code == "credential_rejected"
            and connection.state == CONNECTION_STATE_CIRCUIT_OPEN
        ):
            db.commit()
            return {"action": "skipped", "reason": "credential_rejected"}
        if (
            row is not None
            and row.state == ADD_STATE_PENDING
            and row.attempts >= MAX_ARTIST_ATTEMPTS
        ):
            db.commit()
            return {"action": "local_failed", "error_code": "max_attempts_exhausted"}

        day_start = reference.replace(hour=0, minute=0, second=0, microsecond=0)
        if _daily_attempt_count(db, connection_id, day_start) >= MAX_ADDS_PER_CONNECTION_PER_DAY:
            # No outbound call is made, so leave existing artist rows untouched
            # (their updated_at must not make a cap-skipped row look attempted).
            db.commit()
            return {"action": "skipped", "reason": "daily_cap"}

        if row is None:
            row = LidarrArtistAdd(
                connection_id=connection_id,
                artist_key=str(item["artist_key"])[:255],
                artist_display=str(item["artist_display"])[:255],
                foreign_artist_id=mbid,
                state=ADD_STATE_PENDING,
                attempts=0,
            )
            db.add(row)
            db.flush()
        else:
            if row.state in (ADD_STATE_FAILED, ADD_STATE_SKIPPED):
                # Explicit re-selection retries an earlier failure (for example
                # after a config fix or exhausted transient attempts).
                row.attempts = 0
                row.last_error_code = None
                row.last_error_summary = None
            row.state = ADD_STATE_PENDING
            row.artist_key = str(item["artist_key"])[:255]
            row.artist_display = str(item["artist_display"])[:255]
            row.updated_at = reference
        row_id = row.id
        db.add(
            LidarrAddAttempt(
                connection_id=connection_id,
                foreign_artist_id=mbid,
                attempted_at=reference,
            )
        )
        db.commit()
        return {"action": "attempt", "row_id": row_id}


def _record_outcome(
    factory: Any,
    *,
    run_id: int,
    connection_id: int,
    row_id: int,
    foreign_artist_id: str,
    artist_key: str,
    outcome: str,
    error: LidarrGatewayError | None,
    reference: datetime,
    lease_token: str,
) -> dict[str, Any]:
    """Persist one artist outcome and return a small result for finalization."""
    with factory() as db:
        run = (
            db.execute(select(LidarrAddRun).where(LidarrAddRun.id == run_id).with_for_update())
            .scalars()
            .first()
        )
        if (
            run is None
            or run.state != RUN_STATE_IN_FLIGHT
            or run.lease_token is None
            or run.lease_token != lease_token
        ):
            return {"lease_lost": True}
        connection = (
            db.execute(
                select(IntegrationConnection)
                .where(IntegrationConnection.id == connection_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        row = db.get(LidarrArtistAdd, row_id)
        if row is None or connection is None:
            return {"lease_lost": True}
        run.lease_expires_at = reference + RUN_LEASE_DURATION
        run.updated_at = reference
        row.attempts = int(row.attempts or 0) + 1
        row.updated_at = reference
        result: dict[str, Any] = {
            "artist_key": artist_key,
            "foreign_artist_id": foreign_artist_id,
        }
        if outcome == "added":
            row.state = ADD_STATE_ADDED
            row.last_error_code = None
            row.last_error_summary = None
            result["kind"] = "added"
        elif outcome == "exists":
            row.state = ADD_STATE_EXISTS
            row.last_error_code = None
            row.last_error_summary = None
            result["kind"] = "exists"
        else:
            code = error.code if error is not None else "transient_error"
            summary = _safe_summary(error.message if error is not None else None)
            row.last_error_code = code[:64]
            row.last_error_summary = summary
            result["kind"] = "error"
            result["error_code"] = code
            result["error_summary"] = summary
            if code in _RETRYABLE_ADD_ERRORS and code != "credential_rejected":
                if row.attempts >= MAX_ARTIST_ATTEMPTS:
                    row.state = ADD_STATE_FAILED
                else:
                    row.state = ADD_STATE_PENDING
            else:
                row.state = ADD_STATE_FAILED
            if code == "credential_rejected":
                connection.state = CONNECTION_STATE_CIRCUIT_OPEN
                connection.last_error_code = "credential_rejected"
                connection.last_error_summary = summary
                run.last_error_code = "credential_rejected"
                run.last_error_summary = summary
        db.commit()
        return result


def _finalize_run(
    factory: Any,
    *,
    run_id: int,
    connection_id: int,
    payload: dict[str, Any],
    credential_error: bool,
    transient_error: tuple[str, str] | None,
    reference: datetime,
    lease_token: str,
    skipped_items: dict[str, str] | None = None,
) -> tuple[str, float | None]:
    with factory() as db:
        run = (
            db.execute(select(LidarrAddRun).where(LidarrAddRun.id == run_id).with_for_update())
            .scalars()
            .first()
        )
        if run is None:
            return "missing", None
        if (
            run.state != RUN_STATE_IN_FLIGHT
            or run.lease_token is None
            or run.lease_token != lease_token
        ):
            return "skipped_lease_lost", None
        connection = (
            db.execute(
                select(IntegrationConnection)
                .where(IntegrationConnection.id == connection_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        items = list(payload.get("items") or [])
        mbids = [str(item.get("foreign_artist_id") or "") for item in items]
        rows = (
            db.execute(
                select(LidarrArtistAdd).where(
                    LidarrArtistAdd.connection_id == connection_id,
                    LidarrArtistAdd.foreign_artist_id.in_(mbids),
                )
            )
            .scalars()
            .all()
            if mbids
            else []
        )
        rows_by_mbid = {row.foreign_artist_id: row for row in rows}
        counts, skipped = _counts_from_rows(items, rows_by_mbid, skipped_items=skipped_items)
        run.counts = counts
        run.skipped = skipped
        run.lease_token = None
        run.lease_expires_at = None
        run.updated_at = reference
        if connection is not None:
            connection.last_used_at = reference
        if credential_error:
            run.state = RUN_STATE_FAILED
            summary = run.last_error_summary or "Lidarr rejected the API key (HTTP 401)."
            run.last_error_code = "credential_rejected"
            run.last_error_summary = summary
            run.next_attempt_at = None
            if connection is not None:
                connection.state = CONNECTION_STATE_CIRCUIT_OPEN
                connection.last_error_code = "credential_rejected"
                connection.last_error_summary = summary
            db.commit()
            return "failed_credential", None
        skipped_mbids = set((skipped_items or {}).keys())
        pending_rows = [
            row
            for row in rows
            if row.foreign_artist_id not in skipped_mbids
            and row.state == ADD_STATE_PENDING
            and row.attempts < MAX_ARTIST_ATTEMPTS
            and row.last_error_code != "daily_cap"
        ]
        if pending_rows and int(run.attempts or 0) < MAX_RUN_ATTEMPTS:
            delay = _run_backoff(int(run.attempts or 1))
            code, summary = transient_error or (
                pending_rows[0].last_error_code or "transient_error",
                pending_rows[0].last_error_summary or "Lidarr add run will be retried.",
            )
            run.state = RUN_STATE_PENDING
            run.last_error_code = code[:64]
            run.last_error_summary = _safe_summary(summary)
            run.next_attempt_at = reference + timedelta(seconds=delay)
            if connection is not None:
                connection.last_error_code = code[:64]
                connection.last_error_summary = _safe_summary(summary)
            db.commit()
            return "pending_retry", delay

        # Exhausted retries on still-pending rows become permanent failures.
        for row in pending_rows:
            row.state = ADD_STATE_FAILED
            row.last_error_code = row.last_error_code or "max_attempts_exhausted"
            row.last_error_summary = row.last_error_summary or "Lidarr add attempts exhausted."
            row.updated_at = reference
        if pending_rows:
            counts, skipped = _counts_from_rows(items, rows_by_mbid, skipped_items=skipped_items)
            run.counts = counts
            run.skipped = skipped
        if int(counts.get("failed", 0)) > 0:
            run.state = RUN_STATE_FAILED
            run.last_error_code = (
                transient_error[0] if transient_error else run.last_error_code or "add_failed"
            )[:64]
            run.last_error_summary = _safe_summary(
                transient_error[1]
                if transient_error
                else run.last_error_summary or "One or more artists could not be added to Lidarr."
            )
            if connection is not None:
                connection.last_error_code = run.last_error_code
                connection.last_error_summary = run.last_error_summary
            run.next_attempt_at = None
            db.commit()
            return "failed", None
        run.state = RUN_STATE_DONE
        run.last_error_code = None
        run.last_error_summary = None
        run.next_attempt_at = None
        if connection is not None:
            connection.last_error_code = None
            connection.last_error_summary = None
            connection.last_success_at = reference
            if connection.state == CONNECTION_STATE_OK:
                connection.state = CONNECTION_STATE_OK
        db.commit()
        return "done", None


def process_lidarr_add_run(
    run_id: int,
    *,
    session_factory: Any = None,
    gateway_cls: Any = None,
    now: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> str:
    """Claim and process one durable Lidarr artist-add run (sync worker).

    Bounded by per-run item cap (20), daily cap (50/connection), per-artist and
    run attempt caps, and request spacing. Disabled, disconnected, keyless,
    circuit-open or misconfigured connections make zero outbound calls.
    """

    def _current_reference() -> datetime:
        value = _ensure_utc(now()) if now is not None else _now()
        assert value is not None
        return value

    reference = _current_reference()
    factory = _svc()._sync_session_factory(session_factory)
    gateway_factory = gateway_cls or LidarrGateway
    sleeper = sleep if sleep is not None else _sleep
    # Ensure outbound Lidarr TLS uses the latest persisted trusted CAs.
    refresh_tls_context_sync(factory)

    with factory() as db:
        run = (
            db.execute(select(LidarrAddRun).where(LidarrAddRun.id == run_id).with_for_update())
            .scalars()
            .first()
        )
        if run is None:
            return "missing"
        if run.state in (RUN_STATE_DONE, RUN_STATE_FAILED, RUN_STATE_DEAD):
            return f"skipped_{run.state}"
        if run.state == RUN_STATE_IN_FLIGHT:
            expires = _ensure_utc(run.lease_expires_at)
            if expires is not None and reference < expires:
                return "skipped_busy"
            run.state = RUN_STATE_PENDING
            run.lease_token = None
            run.lease_expires_at = None
        next_attempt = _ensure_utc(run.next_attempt_at)
        if next_attempt is not None and next_attempt > reference:
            return "skipped_not_due"
        if int(run.attempts or 0) >= MAX_RUN_ATTEMPTS:
            run.state = RUN_STATE_FAILED
            run.last_error_code = run.last_error_code or "max_attempts_exhausted"
            run.last_error_summary = run.last_error_summary or "Lidarr add run attempts exhausted."
            run.next_attempt_at = None
            run.updated_at = reference
            db.commit()
            return "dead_max_attempts"
        connection = (
            db.execute(
                select(IntegrationConnection)
                .where(IntegrationConnection.id == run.connection_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )
        if connection is None:
            run.state = RUN_STATE_DEAD
            run.last_error_code = "config_error"
            run.last_error_summary = "Connection no longer exists."
            run.updated_at = reference
            db.commit()
            return "retired_config"
        if not connection.enabled or connection.state == CONNECTION_STATE_DISCONNECTED:
            run.state = RUN_STATE_DEAD
            run.last_error_code = "connection_disconnected"
            run.last_error_summary = "Connection is disabled or disconnected; run retired."
            run.updated_at = reference
            db.commit()
            return "retired_disconnected"
        if not (connection.secrets or {}).get("api_key"):
            run.state = RUN_STATE_DEAD
            run.last_error_code = "connection_disconnected"
            run.last_error_summary = "Connection has no stored API key; run retired."
            run.updated_at = reference
            db.commit()
            return "retired_no_key"
        if connection.state == CONNECTION_STATE_CIRCUIT_OPEN:
            run.state = RUN_STATE_FAILED
            run.last_error_code = connection.last_error_code or "circuit_open"
            run.last_error_summary = (
                "The Lidarr connection circuit is open. "
                "Update the API key and save before retrying."
            )
            run.updated_at = reference
            db.commit()
            return "skipped_circuit_open"
        try:
            config = LidarrConnectionConfig.model_validate(dict(connection.config or {}))
            ciphertext = (connection.secrets or {}).get("api_key") or ""
            api_key = decrypt_token(ciphertext)
        except Exception:  # noqa: BLE001 - validation/decryption tripwire, safe summary only
            run.state = RUN_STATE_FAILED
            run.last_error_code = "config_error"
            run.last_error_summary = (
                "The saved Lidarr configuration or API key cannot be read. Re-enter and save it."
            )
            run.updated_at = reference
            db.commit()
            return "failed_config"
        payload = dict(run.payload or {})
        items = list(payload.get("items") or [])[:MAX_ADD_ITEMS_PER_RUN]
        payload["items"] = items
        lease_token = uuid.uuid4().hex
        run.attempts = int(run.attempts or 0) + 1
        run.state = RUN_STATE_IN_FLIGHT
        run.lease_token = lease_token
        run.lease_expires_at = reference + RUN_LEASE_DURATION
        run.updated_at = reference
        connection.last_used_at = reference
        connection_id = connection.id
        connection_revision = int(connection.revision)
        created_by = connection.created_by
        db.commit()

    events: list[tuple[str, str, dict[str, Any]]] = []
    credential_error = False
    transient_error: tuple[str, str] | None = None
    attempted_any = False
    skipped_items: dict[str, str] = {}
    for item in items:
        item_reference = _current_reference()
        mbid = str(item.get("foreign_artist_id") or "")
        if credential_error:
            skipped_items[mbid] = "credential_rejected"
            continue
        prep = _prepare_attempt(
            factory,
            run_id=run_id,
            connection_id=connection_id,
            item=item,
            reference=item_reference,
            lease_token=lease_token,
        )
        action = prep.get("action")
        artist_key = str(item.get("artist_key") or "")
        if action == "lease_lost":
            return "skipped_lease_lost"
        if action == "local_terminal":
            events.append(
                (
                    "integration.lidarr.artist_exists",
                    "Lidarr artist already tracked locally",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                    },
                )
            )
            continue
        if action == "local_failed":
            events.append(
                (
                    "integration.lidarr.add_failed",
                    "Lidarr artist add skipped after earlier failure",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                        "error_code": prep.get("error_code") or "failed",
                    },
                )
            )
            continue
        if action == "skipped":
            skipped_items[mbid] = str(prep.get("reason") or "skipped")
            events.append(
                (
                    "integration.lidarr.artist_skipped",
                    "Lidarr artist add skipped",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                        "reason": prep.get("reason") or "skipped",
                    },
                )
            )
            continue
        if action != "attempt":
            continue
        if attempted_any and ADD_REQUEST_SPACING_SECONDS > 0:
            sleeper(ADD_REQUEST_SPACING_SECONDS)
        attempted_any = True
        row_id = int(prep["row_id"])
        outcome = "added"
        error: LidarrGatewayError | None = None
        try:
            outcome = asyncio.run(
                _gateway_add(
                    gateway_factory,
                    config,
                    api_key,
                    mbid,
                    str(item.get("artist_display") or "")[:255],
                )
            )
        except LidarrGatewayError as exc:
            outcome = "error"
            error = LidarrGatewayError(exc.code, _safe_summary(exc.message, api_key=api_key))
        except Exception as exc:  # noqa: BLE001 - never leak raw exception text
            outcome = "error"
            safe = LidarrGatewayError(
                "transient_error",
                "Lidarr request failed unexpectedly.",
            )
            _ = exc
            error = safe
        recorded = _record_outcome(
            factory,
            run_id=run_id,
            connection_id=connection_id,
            row_id=row_id,
            foreign_artist_id=mbid,
            artist_key=artist_key,
            outcome=outcome,
            error=error,
            reference=_current_reference(),
            lease_token=lease_token,
        )
        if recorded.get("lease_lost"):
            return "skipped_lease_lost"
        kind = recorded.get("kind")
        if kind == "added":
            events.append(
                (
                    "integration.lidarr.artist_added",
                    "Artist added to Lidarr",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                    },
                )
            )
        elif kind == "exists":
            events.append(
                (
                    "integration.lidarr.artist_exists",
                    "Artist already exists in Lidarr",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                    },
                )
            )
        else:
            code = str(recorded.get("error_code") or "transient_error")
            events.append(
                (
                    "integration.lidarr.add_failed",
                    "Lidarr artist add failed",
                    {
                        "connection_id": connection_id,
                        "run_id": run_id,
                        "artist_key": artist_key,
                        "foreign_artist_id": mbid,
                        "error_code": code,
                    },
                )
            )
            if code == "credential_rejected":
                credential_error = True
            elif code in _RETRYABLE_ADD_ERRORS:
                transient_error = (code, str(recorded.get("error_summary") or ""))
    _emit_audit_events(events, actor=created_by)
    outcome, delay = _finalize_run(
        factory,
        run_id=run_id,
        connection_id=connection_id,
        payload=payload,
        credential_error=credential_error,
        transient_error=transient_error,
        reference=_current_reference(),
        lease_token=lease_token,
        skipped_items=skipped_items or None,
    )
    lidarr_cache.invalidate_listing_cache_sync(connection_id, connection_revision)
    if outcome == "pending_retry":
        _enqueue_lidarr_run(run_id, countdown=delay)
    return outcome


def _sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)


def sweep_lidarr_add_runs(
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Daily sweep: recover expired leases and process due pending runs."""
    reference = _ensure_utc(now) or _now()
    factory = _svc()._sync_session_factory(session_factory)
    recovered = 0
    due_ids: list[int] = []
    with factory() as db:
        in_flight = (
            db.execute(select(LidarrAddRun).where(LidarrAddRun.state == RUN_STATE_IN_FLIGHT))
            .scalars()
            .all()
        )
        for run in in_flight:
            expires = _ensure_utc(run.lease_expires_at)
            updated = _ensure_utc(run.updated_at)
            stale = (expires is not None and expires < reference) or (
                updated is not None and reference - updated >= RUN_LEASE_DURATION
            )
            if not stale:
                continue
            run.lease_token = None
            run.lease_expires_at = None
            if int(run.attempts or 0) >= MAX_RUN_ATTEMPTS:
                run.state = RUN_STATE_FAILED
                run.last_error_code = run.last_error_code or "lease_expired"
                run.last_error_summary = "Lidarr add run lease expired after the final attempt."
            else:
                run.state = RUN_STATE_PENDING
                run.next_attempt_at = None
            run.updated_at = reference
            recovered += 1
        db.commit()
        pending = (
            db.execute(
                select(LidarrAddRun)
                .where(LidarrAddRun.state == RUN_STATE_PENDING)
                .order_by(LidarrAddRun.next_attempt_at.asc().nullsfirst(), LidarrAddRun.id)
            )
            .scalars()
            .all()
        )
        for run in pending:
            next_attempt = _ensure_utc(run.next_attempt_at)
            if next_attempt is not None and next_attempt > reference:
                continue
            due_ids.append(run.id)
            if len(due_ids) >= limit:
                break
    outcomes: dict[str, int] = {}
    for run_id in due_ids:
        result = process_lidarr_add_run(
            run_id,
            session_factory=session_factory,
            now=(lambda: reference) if now is not None else None,
        )
        outcomes[result] = outcomes.get(result, 0) + 1
    return {"recovered": recovered, "due": len(due_ids), "outcomes": outcomes}


# ── Connection lifecycle hooks (save/disconnect) ────────────────


async def rearm_credential_failed_runs(session: AsyncSession, connection_id: int) -> list[int]:
    """Re-arm credential-rejected runs/rows after an API key update."""
    now = _now()
    rows = (
        (
            await session.execute(
                select(LidarrArtistAdd).where(
                    LidarrArtistAdd.connection_id == connection_id,
                    LidarrArtistAdd.state == ADD_STATE_FAILED,
                    LidarrArtistAdd.last_error_code == "credential_rejected",
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.state = ADD_STATE_PENDING
        row.attempts = 0
        row.last_error_code = None
        row.last_error_summary = None
        row.updated_at = now
    runs = (
        (
            await session.execute(
                select(LidarrAddRun).where(
                    LidarrAddRun.connection_id == connection_id,
                    LidarrAddRun.state == RUN_STATE_FAILED,
                    LidarrAddRun.last_error_code == "credential_rejected",
                )
            )
        )
        .scalars()
        .all()
    )
    ids: list[int] = []
    for run in runs:
        run.state = RUN_STATE_PENDING
        run.attempts = 0
        run.next_attempt_at = None
        run.lease_token = None
        run.lease_expires_at = None
        run.last_error_code = None
        run.last_error_summary = None
        run.updated_at = now
        ids.append(run.id)
    return ids


async def retire_lidarr_rows(
    session: AsyncSession,
    connection_id: int,
    *,
    reason: str,
    summary: str,
    now: datetime | None = None,
) -> None:
    """Mark local open runs/pending adds retired; never touches Lidarr itself.

    Retired ``skipped`` artist rows stay re-attemptable when an operator later
    explicitly selects those artists again.
    """
    reference = _ensure_utc(now) or _now()
    await session.execute(
        update(LidarrAddRun)
        .where(
            LidarrAddRun.connection_id == connection_id,
            LidarrAddRun.state.in_(_OPEN_RUN_STATES),
        )
        .values(
            state=RUN_STATE_DEAD,
            last_error_code=reason,
            last_error_summary=summary[:500],
            lease_token=None,
            lease_expires_at=None,
            next_attempt_at=None,
            updated_at=reference,
        )
    )
    await session.execute(
        update(LidarrArtistAdd)
        .where(
            LidarrArtistAdd.connection_id == connection_id,
            LidarrArtistAdd.state == ADD_STATE_PENDING,
        )
        .values(
            state=ADD_STATE_SKIPPED,
            last_error_code=reason,
            last_error_summary=summary[:500],
            updated_at=reference,
        )
    )


async def reset_lidarr_server_history(
    session: AsyncSession,
    connection_id: int,
    *,
    reason: str,
    summary: str,
    now: datetime | None = None,
) -> None:
    """Retire open runs and clear local add/attempt history for a new server.

    Local ``added``/``exists`` rows belong to the previous Lidarr server, so a
    confirmed base-URL change drops them and the artist can be added to the
    newly configured server. Ampy3 never deletes artists from either server.
    """
    reference = _ensure_utc(now) or _now()
    await retire_lidarr_rows(session, connection_id, reason=reason, summary=summary, now=reference)
    await session.execute(
        delete(LidarrArtistAdd).where(LidarrArtistAdd.connection_id == connection_id)
    )
    await session.execute(
        delete(LidarrAddAttempt).where(LidarrAddAttempt.connection_id == connection_id)
    )


async def pending_lidarr_run_ids(
    session: AsyncSession, connection_id: int, *, now: datetime | None = None
) -> list[int]:
    """Return due pending run ids (used when a connection is enabled)."""
    reference = _ensure_utc(now) or _now()
    rows = (
        await session.execute(
            select(LidarrAddRun.id)
            .where(
                LidarrAddRun.connection_id == connection_id,
                LidarrAddRun.state == RUN_STATE_PENDING,
                or_(
                    LidarrAddRun.next_attempt_at.is_(None),
                    LidarrAddRun.next_attempt_at <= reference,
                ),
            )
            .order_by(LidarrAddRun.id)
        )
    ).scalars()
    return list(rows)
