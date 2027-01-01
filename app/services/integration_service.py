"""Shared Dispatch delivery kernel and public integration facade.

Connection CRUD and secret-free projection live in
:mod:`app.services.integration_connections``; the durable delivery
lifecycle lives in :mod:`app.services.delivery_processor``. This module
keeps the helpers shared by both (dispatch records, failure classification,
backoff, outbox sweep, post-sync hook) and re-exports the moved public surface
through ``__getattr__`` so existing imports keep working.

The connection module owns the only write path for
``integration_connection.secrets``: every declared sensitive value is
encrypted with the application master key before it reaches the database and
undeclared secret keys are rejected. API responses are projected through the
secret-free schemas in :mod:`app.schemas.integrations`; token plaintext and
ciphertext never leave the service layer.
"""

from __future__ import annotations

import asyncio
import logging
import random
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import AD_HOC_INTERVAL
from app.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from app.core.integrations.base import GLOBAL_TARGET_ID, GLOBAL_TARGET_NAME
from app.core.integrations.registry import IntegrationRegistry
from app.core.time import ensure_utc
from app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
)
from app.services.audit import log_event, log_event_sync
from app.services.crypto import DecryptionError, decrypt_token, encrypt_token
from app.services.integration_domain import (
    ConnectionUpdateCommand,
    ConnectionView,
    IntegrationMetadata,
    LastReconcileView,
    PushAccepted,
    RetryReset,
    TestResultView,
)

logger = logging.getLogger(__name__)

# Optional test/injection hooks; ``None`` resolves the canonical factories.
SessionLocal: Any = None
build_client: Any = None

CONNECTION_STATE_OK = "ok"
CONNECTION_STATE_DISABLED = "disabled"
CONNECTION_STATE_DISCONNECTED = "disconnected"

DELIVERY_STATE_PENDING = "pending"
DELIVERY_STATE_IN_FLIGHT = "in_flight"
DELIVERY_STATE_DONE = "done"
DELIVERY_STATE_DEAD = "dead"

_ABANDONABLE_TASK_STATES = ("active", "failed", "operator_owned")
_OPEN_DELIVERY_STATES = (DELIVERY_STATE_PENDING, DELIVERY_STATE_IN_FLIGHT)
# Deliveries retired by disconnect / a confirmed project change carry these
# reason codes and must never be resurrected by the operator retry.
_RETIRED_DELIVERY_REASONS = ("connection_disconnected", "project_changed")

# ── Durable delivery constants (Task 9) ─────────────────────────
MAX_DELIVERY_ATTEMPTS = 5
MAX_ARTIST_WRITES_PER_DELIVERY = 20
MAX_SUBTASK_WRITES_PER_DELIVERY = 20
MAX_TASK_CREATIONS_PER_CONNECTION_PER_DAY = 50
MAX_SCAN_UNMATCHED_ROWS = 100
LEASE_DURATION = timedelta(minutes=30)
CIRCUIT_FAILURE_THRESHOLD = 5
CIRCUIT_OPEN_DURATION = timedelta(minutes=15)
# A sibling that arrives while a half-open probe is in flight is retried
# shortly instead of waiting for the daily sweep if the probe vanishes.
CIRCUIT_PROBE_SKIP_RETRY_SECONDS = 60.0
# 1 min, 5 min, 15 min, 1 h, 6 h with bounded jitter.
DELIVERY_BACKOFF_SECONDS: tuple[float, ...] = (60.0, 300.0, 900.0, 3600.0, 21600.0)
MAX_RETRY_AFTER_SECONDS = DELIVERY_BACKOFF_SECONDS[-1]
_BACKOFF_JITTER_FRACTION = 0.10
_DELIVERY_REQUEST_ID_PREFIX = "ampy3-dispatch-"
_TERMINAL_TASK_STATES = (
    "resolved",
    "closed_externally",
    "deleted_externally",
    "suppressed",
    "abandoned",
)
# Error classifications that affect the connection-level delivery circuit.
_CIRCUIT_FAILURE_CODES = frozenset(
    {
        "credential_rejected",
        "config_error",
        "rate_limited",
        "server_error",
        "transport_error",
        "protocol_error",
        "version_conflict",
    }
)
_TRANSIENT_DEFERRED_ISSUES = frozenset(
    {
        "timeout_unconfirmed",
        "task_create_unconfirmed",
        "idempotency_in_progress",
        "version_conflict",
    }
)
_AUDIT_EVENT_NAMES = {
    "task_created": "integration.dispatch.task_created",
    "task_resolved": "integration.dispatch.task_resolved",
    "subtask_created": "integration.dispatch.subtask_created",
    "subtask_resolved": "integration.dispatch.subtask_resolved",
    "subtask_operator_owned": "integration.dispatch.subtask_operator_owned",
    "task_closed_externally": "integration.dispatch.task_closed_externally",
    "task_operator_owned": "integration.dispatch.task_operator_owned",
    "task_deleted_externally": "integration.dispatch.task_deleted_externally",
}


# ── Lookup helpers ───────────────────────────────────────────────


def _integration(integration_id: str) -> type:
    try:
        return IntegrationRegistry.get(integration_id)
    except KeyError as exc:
        raise NotFoundError(str(exc)) from exc


def _registered_targets() -> dict[str, str]:
    """Registered sync targets as ``target_id -> display name``."""
    import app.core.targets  # noqa: F401 - trigger registration
    from app.core.targets.registry import TargetRegistry

    return {
        target_id: TargetRegistry.get(target_id).display_name for target_id in TargetRegistry.ids()
    }


def _require_target(target_id: str) -> str:
    targets = _registered_targets()
    if target_id not in targets:
        available = ", ".join(sorted(targets)) or "(none)"
        raise NotFoundError(f"Unknown target '{target_id}'. Available: {available}")
    return targets[target_id]


def _target_name_for_connection(integration: Any, target_id: str) -> str:
    """Validate a connection target id for target- or global-scope integrations."""
    if getattr(integration, "scope", "target") == "global":
        if target_id != GLOBAL_TARGET_ID:
            raise NotFoundError(
                f"Unknown connection target '{target_id}' for global integration "
                f"'{getattr(integration, 'integration_id', '')}'. Use '{GLOBAL_TARGET_ID}'."
            )
        return GLOBAL_TARGET_NAME
    return _require_target(target_id)


# ── Durable delivery outbox: hook, worker processing, retries, sweep ──────


def _sync_session_factory(session_factory: Any = None) -> Any:
    if session_factory is not None:
        return session_factory
    if SessionLocal is not None:
        return SessionLocal
    from app import db as app_db

    return app_db.SessionLocal


def _enqueue_delivery(delivery_id: int, *, countdown: float | None = None) -> bool:
    """Best-effort Celery enqueue bounded by a short join timeout.

    The durable row is already committed before this runs; if the broker is
    unavailable (or slow), the daily sweep still finds the due row.
    """
    outcome: dict[str, bool] = {"ok": False}

    def _send() -> None:
        try:
            from app.worker.integration_tasks import dispatch_reconcile_task

            if countdown is not None and countdown > 0:
                dispatch_reconcile_task.apply_async(args=[delivery_id], countdown=countdown)
            else:
                dispatch_reconcile_task.delay(delivery_id=delivery_id)
            outcome["ok"] = True
        except Exception:
            logger.warning(
                "Failed to enqueue Dispatch delivery %s; sweep will pick it up",
                delivery_id,
                exc_info=True,
            )

    worker = threading.Thread(target=_send, name="dispatch-enqueue", daemon=True)
    worker.start()
    worker.join(timeout=1.0)
    if worker.is_alive():
        logger.warning(
            "Timed out enqueueing Dispatch delivery %s; sweep will pick it up", delivery_id
        )
        return False
    return outcome["ok"]


async def _enqueue_delivery_async(delivery_id: int) -> bool:
    try:
        return await asyncio.to_thread(_enqueue_delivery, delivery_id)
    except Exception:
        logger.warning(
            "Failed to enqueue Dispatch delivery %s; sweep will pick it up",
            delivery_id,
            exc_info=True,
        )
        return False


def _registered_integration_classes() -> list[type]:
    try:
        return IntegrationRegistry.classes()
    except Exception:
        return []


def after_sync_completed(*, sync_id: int, target_id: str, user_id: str | None) -> int:
    """Post-sync hook: durable-first dispatch delivery insert + best-effort enqueue.

    Opens its own short-lived sync session, resolves the latest completed
    ``SyncRun`` for ``(sync_id, target_id)`` and inserts at most one
    ``dispatch_delivery`` per run (``dedupe_key = run:{run_id}``) for each
    eligible enabled connection targeting the same target. The row is
    committed before any Celery enqueue; enqueue failures are logged and the
    sweep will pick the row up later.
    """
    if not sync_id or not target_id:
        return 0
    factory = _sync_session_factory()
    inserted: list[int] = []
    with factory() as db:
        run = (
            db.execute(
                select(SyncRun)
                .where(
                    SyncRun.sync_id == sync_id,
                    SyncRun.target_id == target_id,
                    SyncRun.status == "completed",
                )
                .order_by(SyncRun.created_at.desc(), SyncRun.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if run is None:
            return 0
        sync_row = db.get(ScheduledPlaylistSync, sync_id)
        if sync_row is None:
            return 0
        if user_id is not None and sync_row.user_id != user_id:
            # A worker task may only trigger deliveries for its own owner.
            return 0
        integrations = _registered_integration_classes()
        capable_ids = {
            integration.integration_id
            for integration in integrations
            if any(
                getattr(capability, "value", capability) == "reconcile_after_sync"
                for capability in getattr(integration, "capabilities", ())
            )
        }
        connections = (
            db.execute(
                select(IntegrationConnection).where(
                    IntegrationConnection.target_id == target_id,
                    IntegrationConnection.enabled.is_(True),
                    IntegrationConnection.auto_push.is_(True),
                )
            )
            .scalars()
            .all()
        )
        for connection in connections:
            if connection.integration_id not in capable_ids:
                continue
            if not (connection.secrets or {}).get("token"):
                continue
            config = dict(connection.config or {})
            if sync_row.user_id != connection.created_by:
                continue
            include_ad_hoc = bool(config.get("include_ad_hoc", False))
            if not include_ad_hoc and sync_row.schedule_interval == AD_HOC_INTERVAL:
                continue
            dedupe_key = f"run:{run.id}"
            existing = (
                db.execute(
                    select(DispatchDelivery).where(DispatchDelivery.dedupe_key == dedupe_key)
                )
            ).scalar_one_or_none()
            if existing is not None:
                continue
            delivery = DispatchDelivery(
                connection_id=connection.id,
                kind="run",
                dedupe_key=dedupe_key,
                payload={
                    "connection_id": connection.id,
                    "target_id": connection.target_id,
                    "project_id": config.get("project_id"),
                    "run_id": run.id,
                    "sync_id": sync_id,
                },
                state=DELIVERY_STATE_PENDING,
                correlation_id=str(uuid.uuid4()),
                attempts=0,
            )
            db.add(delivery)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return len(inserted)
            inserted.append(delivery.id)
        if inserted:
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                return 0
    for delivery_id in inserted:
        try:
            _enqueue_delivery(delivery_id)
        except Exception:
            logger.warning(
                "Failed to enqueue Dispatch delivery %s; sweep will pick it up",
                delivery_id,
                exc_info=True,
            )
    return len(inserted)


def _bounded_summary(
    message: str | None,
    *,
    token_plain: str | None = None,
    ciphertext: str | None = None,
    limit: int = 300,
) -> str:
    value = " ".join(str(message or "").split())
    for secret in (token_plain, ciphertext):
        if secret:
            value = value.replace(secret, "[redacted]")
    if len(value) > limit:
        value = value[: limit - 3] + "..."
    return value


def _secret_material(connection: IntegrationConnection) -> tuple[str | None, str | None]:
    ciphertext = (connection.secrets or {}).get("token")
    if not ciphertext:
        return None, None
    try:
        return decrypt_token(ciphertext), ciphertext
    except Exception:
        return None, ciphertext


def _safe_error_code(code: str | None, fallback: str = "dispatch_error") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in str(code or ""))
    return (cleaned or fallback)[:60]


def backoff_delay_seconds(attempt: int, *, rng: Callable[[], float] | None = None) -> float:
    """Jittered backoff for failure number *attempt* (1-based)."""
    index = max(0, min(int(attempt) - 1, len(DELIVERY_BACKOFF_SECONDS) - 1))
    base = DELIVERY_BACKOFF_SECONDS[index]
    roll = rng() if rng is not None else random.uniform(0.0, 1.0)
    return base + base * _BACKOFF_JITTER_FRACTION * roll


def _classify_failure(
    *,
    code: str | None,
    status: int | None,
    message: str | None,
    retry_after: float | None,
    token_plain: str | None = None,
    ciphertext: str | None = None,
) -> tuple[str, str, float | None]:
    """Return ``(error_code, kind, delay_seconds)`` for one failed delivery.

    ``kind`` is one of ``permanent``, ``credential_rejected``, ``config_error``,
    ``rate_limited`` or ``transient``.
    """
    raw = _safe_error_code(code)
    if status == 401 or raw in ("credential_rejected", "authentication_failed"):
        return ("credential_rejected", "credential_rejected", None)
    if status in (403, 404) or raw in ("permission_denied", "insufficient_scope", "not_found"):
        return ("config_error", "config_error", None)
    if status == 429 or raw == "rate_limited":
        delay = None
        if retry_after is not None:
            try:
                delay = max(0.0, min(float(retry_after), float(MAX_RETRY_AFTER_SECONDS)))
            except TypeError, ValueError:
                delay = None
        return ("rate_limited", "rate_limited", delay)
    if status in (400, 422) or raw in ("validation_failed", "idempotency_key_reused"):
        return ("validation_failed", "permanent", None)
    if status is not None and status >= 500:
        return ("server_error", "transient", None)
    if raw in (
        "server_error",
        "transport_error",
        "protocol_error",
        "version_conflict",
        "idempotency_in_progress",
        "timeout_unconfirmed",
        "task_create_unconfirmed",
    ):
        return (raw, "transient", None)
    if status is not None and status >= 400:
        return (raw, "permanent", None)
    return (raw, "transient", None)


def _failure_summary(
    *,
    error_code: str,
    kind: str,
    status: int | None,
    message: str | None,
    token_plain: str | None,
    ciphertext: str | None,
) -> str:
    if kind == "credential_rejected":
        return (
            "Dispatch rejected the API token (HTTP 401). Update or clear the token in "
            "Ampy3 Settings."
        )
    if kind == "config_error":
        detail = f"HTTP {status}" if status else "configuration error"
        return (
            f"Dispatch rejected the request ({detail}). Verify the token's role/scope "
            "and that the configured Dispatch project exists and is visible to the token owner."
        )
    if error_code == "validation_failed":
        detail = f"HTTP {status}" if status else "validation error"
        return f"Dispatch rejected the task payload ({detail}); fix the payload before retrying."
    return _bounded_summary(
        message or f"Dispatch request failed ({error_code})",
        token_plain=token_plain,
        ciphertext=ciphertext,
    )


_COUNT_FIELDS = (
    "artists_scanned",
    "created",
    "updated",
    "unchanged",
    "resolved",
    "closed_externally",
    "operator_owned",
    "skipped_operator_owned",
    "deleted_externally",
    "failed",
    "abandoned",
    "suppressed",
    "flapping",
    "below_threshold",
    "below_threshold_tracks",
    "missing_artist",
    "unstable",
    "content_conflicts",
    "deferred",
    "duplicate_tasks",
    "adopted",
    "resolve_unavailable",
    "subtasks_created",
    "subtasks_adopted",
    "subtasks_updated",
    "subtasks_resolved",
    "subtasks_operator_owned",
    "subtasks_capped",
    "operator_owned_subtasks_open",
    "artist_writes",
    "subtask_writes",
)


def _counts_dict(report: Any) -> dict[str, int]:
    return {name: int(getattr(report, name, 0) or 0) for name in _COUNT_FIELDS}


_SKIPPED_FIELDS = (
    "below_threshold",
    "below_threshold_tracks",
    "missing_artist",
    "unstable",
    "skipped_operator_owned",
    "deferred",
)


def _skipped_dict(report: Any) -> dict[str, int]:
    return {name: int(getattr(report, name, 0) or 0) for name in _SKIPPED_FIELDS}


def _bounded_warnings(
    report: Any,
    *,
    token_plain: str | None = None,
    ciphertext: str | None = None,
) -> list[str]:
    cleaned: list[str] = []
    for raw in list(getattr(report, "warnings", None) or [])[:20]:
        message = _bounded_summary(
            str(raw or ""),
            token_plain=token_plain,
            ciphertext=ciphertext,
            limit=300,
        )
        if message and message not in cleaned:
            cleaned.append(message)
    return cleaned


def _updated_payload(
    payload: dict[str, Any],
    report: Any,
    *,
    dispatch_request_id: str | None,
    token_plain: str | None = None,
    ciphertext: str | None = None,
) -> dict[str, Any]:
    updated = dict(payload or {})
    updated["counts"] = _counts_dict(report)
    updated["skipped"] = _skipped_dict(report)
    if getattr(report, "skipped_reason", None):
        updated["skipped_reason"] = report.skipped_reason
    if dispatch_request_id:
        updated["dispatch_request_id"] = dispatch_request_id
    issues = [str(issue)[:64] for issue in (getattr(report, "issues", None) or [])][:20]
    if issues:
        updated["issues"] = issues
    warnings = _bounded_warnings(report, token_plain=token_plain, ciphertext=ciphertext)
    updated["warnings"] = warnings
    return updated


def _load_dispatch_records(
    db: Any, connection_id: int
) -> tuple[list[Any], list[Any], dict[int, Any], dict[int, Any]]:
    from app.core.integrations.dispatch.reconcile import (
        ArtistTaskRecord,
        TaskState,
        TrackPointerRecord,
    )

    terminal_states = {state.value for state in TaskState} - {
        "active",
        "failed",
        "operator_owned",
    }
    task_rows = (
        db.execute(
            select(DispatchArtistTask).where(DispatchArtistTask.connection_id == connection_id)
        )
        .scalars()
        .all()
    )
    task_map: dict[int, Any] = {}
    tasks: list[Any] = []
    for row in task_rows:
        task_map[row.id] = row
        updated_at = ensure_utc(row.updated_at)
        tasks.append(
            ArtistTaskRecord(
                connection_id=row.connection_id,
                project_id=row.project_id,
                artist_key=row.artist_key,
                artist_display=row.artist_display,
                episode=row.episode,
                id=row.id,
                dispatch_task_id=row.dispatch_task_id,
                dispatch_task_key=row.dispatch_task_key,
                last_status_id=row.last_status_id,
                last_status_category=row.last_status_category,
                last_task_version=row.last_task_version,
                content_hash=row.content_hash,
                state=row.state,
                listed_count=row.listed_count,
                correlation_id=row.correlation_id,
                attempts=row.attempts,
                created_at=ensure_utc(row.created_at),
                updated_at=updated_at,
                terminal_at=updated_at if row.state in terminal_states else None,
            )
        )
    pointer_rows = (
        db.execute(
            select(DispatchTrackPointer).where(DispatchTrackPointer.connection_id == connection_id)
        )
        .scalars()
        .all()
    )
    pointer_map: dict[int, Any] = {}
    pointers: list[Any] = []
    for row in pointer_rows:
        pointer_map[row.id] = row
        pointer = TrackPointerRecord(
            connection_id=row.connection_id,
            sync_id=row.sync_id,
            track_key=row.track_key,
            artist_key=row.artist_key,
            artist_display=row.artist_display,
            track_metadata=dict(row.track_metadata or {}),
            state=row.state,
            unmatched_run_count=row.unmatched_run_count,
            parent_artist_task_id=row.parent_artist_task_id,
            dispatch_subtask_id=row.dispatch_subtask_id,
            subtask_state=row.subtask_state,
            subtask_decision_reason=row.subtask_decision_reason,
            id=row.id,
        )
        pointer.load_bookkeeping_from_metadata()
        pointers.append(pointer)
    return tasks, pointers, task_map, pointer_map


def _apply_task_record(row: Any, record: Any, *, now: datetime) -> None:
    row.project_id = record.project_id
    row.artist_key = record.artist_key
    row.artist_display = record.artist_display
    row.episode = record.episode
    row.dispatch_task_id = record.dispatch_task_id
    row.dispatch_task_key = record.dispatch_task_key
    row.last_status_id = record.last_status_id
    row.last_status_category = record.last_status_category
    row.last_task_version = record.last_task_version
    row.content_hash = record.content_hash
    row.state = str(record.state)
    row.listed_count = record.listed_count
    row.correlation_id = record.correlation_id
    row.attempts = record.attempts
    row.updated_at = ensure_utc(record.updated_at) or ensure_utc(record.terminal_at) or now
    if row.created_at is None:
        row.created_at = ensure_utc(record.created_at) or now


def _persist_dispatch_records(
    db: Any,
    *,
    tasks: list[Any],
    pointers: list[Any],
    task_map: dict[int, Any],
    pointer_map: dict[int, Any],
    correlation_id: str,
    now: datetime,
) -> None:
    from app.core.integrations.dispatch.reconcile import attach_pointers_to_task

    new_records: list[Any] = []
    for record in tasks:
        row = task_map.get(record.id) if record.id is not None else None
        if row is None:
            row = DispatchArtistTask(
                connection_id=record.connection_id,
                project_id=record.project_id,
                artist_key=record.artist_key,
                artist_display=record.artist_display,
                episode=record.episode,
                dispatch_task_id=record.dispatch_task_id,
                state=str(record.state),
                listed_count=record.listed_count,
                attempts=record.attempts,
                created_at=ensure_utc(record.created_at) or now,
                updated_at=ensure_utc(record.updated_at) or now,
            )
            _apply_task_record(row, record, now=now)
            if record.correlation_id is None:
                record.correlation_id = correlation_id
                row.correlation_id = correlation_id
            db.add(row)
            db.flush()
            record.id = row.id
            task_map[row.id] = row
            new_records.append(record)
        else:
            _apply_task_record(row, record, now=now)
    for record in new_records:
        if record.id is not None:
            attach_pointers_to_task(record, record.id, pointers)
    for pointer in pointers:
        pointer.write_bookkeeping_to_metadata()
        row = pointer_map.get(pointer.id) if pointer.id is not None else None
        if row is None:
            row = DispatchTrackPointer(
                connection_id=pointer.connection_id,
                sync_id=pointer.sync_id,
                track_key=pointer.track_key,
                artist_key=pointer.artist_key,
                artist_display=pointer.artist_display,
                track_metadata=dict(pointer.track_metadata or {}),
                state=str(pointer.state),
                unmatched_run_count=pointer.unmatched_run_count,
                parent_artist_task_id=pointer.parent_artist_task_id,
                dispatch_subtask_id=pointer.dispatch_subtask_id,
                subtask_state=pointer.subtask_state,
                subtask_decision_reason=pointer.subtask_decision_reason,
                updated_at=now,
            )
            db.add(row)
            db.flush()
            pointer.id = row.id
            pointer_map[row.id] = row
        else:
            metadata = dict(pointer.track_metadata or {})
            state = str(pointer.state)
            changed = (
                row.artist_key != pointer.artist_key
                or row.artist_display != pointer.artist_display
                or dict(row.track_metadata or {}) != metadata
                or row.state != state
                or row.unmatched_run_count != pointer.unmatched_run_count
                or row.parent_artist_task_id != pointer.parent_artist_task_id
                or row.dispatch_subtask_id != pointer.dispatch_subtask_id
                or row.subtask_state != pointer.subtask_state
                or row.subtask_decision_reason != pointer.subtask_decision_reason
            )
            if changed:
                row.artist_key = pointer.artist_key
                row.artist_display = pointer.artist_display
                row.track_metadata = metadata
                row.state = state
                row.unmatched_run_count = pointer.unmatched_run_count
                row.parent_artist_task_id = pointer.parent_artist_task_id
                row.dispatch_subtask_id = pointer.dispatch_subtask_id
                row.subtask_state = pointer.subtask_state
                row.subtask_decision_reason = pointer.subtask_decision_reason
                row.updated_at = now


def _build_track_entries(
    db: Any,
    *,
    connection: IntegrationConnection,
    config: Any,
    pointers: list[Any],
) -> list[Any]:
    from app.core.integrations.dispatch.grouping import TrackEntry, compute_track_key

    sync_stmt = select(ScheduledPlaylistSync).where(
        ScheduledPlaylistSync.user_id == connection.created_by
    )
    if not bool(getattr(config, "include_ad_hoc", False)):
        sync_stmt = sync_stmt.where(ScheduledPlaylistSync.schedule_interval != AD_HOC_INTERVAL)
    syncs = db.execute(sync_stmt).scalars().all()
    if not syncs:
        return []
    sync_by_id = {row.id: row for row in syncs}
    sync_ids = list(sync_by_id)
    matched_exists = (
        select(PlaylistTrackTarget.id)
        .where(
            PlaylistTrackTarget.playlist_track_id == PlaylistTrack.id,
            PlaylistTrackTarget.target_id == connection.target_id,
        )
        .exists()
    )
    base_stmt = (
        select(PlaylistTrack, ScheduledPlaylistSync)
        .join(ScheduledPlaylistSync, PlaylistTrack.sync_id == ScheduledPlaylistSync.id)
        .where(PlaylistTrack.sync_id.in_(sync_ids))
    )

    def _entry(row: PlaylistTrack, sync_row: ScheduledPlaylistSync, matched: bool) -> Any:
        return TrackEntry(
            sync_id=sync_row.id,
            playlist_track_id=row.id,
            source=sync_row.source,
            playlist_name=sync_row.target_playlist_name,
            position=row.position,
            item_id=row.item_id,
            title=row.source_title,
            artist=row.source_artist,
            album=row.source_album,
            duration_ms=row.source_duration_ms,
            matched=matched,
            recency=ensure_utc(sync_row.last_synced_at)
            or ensure_utc(sync_row.updated_at)
            or ensure_utc(sync_row.created_at),
        )

    entries: list[Any] = []
    seen_entries: set[tuple[int, str]] = set()

    # Scan cap: at most 100 eligible unmatched rows.
    unmatched_rows = db.execute(
        base_stmt.where(~matched_exists)
        .order_by(ScheduledPlaylistSync.id, PlaylistTrack.position, PlaylistTrack.id)
        .limit(MAX_SCAN_UNMATCHED_ROWS)
    ).all()
    for row, sync_row in unmatched_rows:
        key = compute_track_key(
            source=sync_row.source,
            item_id=row.item_id,
            title=row.source_title,
            artist=row.source_artist,
            album=row.source_album,
            duration_ms=row.source_duration_ms,
        )
        entries.append(_entry(row, sync_row, False))
        if key is not None:
            seen_entries.add((sync_row.id, key))

    # Existing pointers stay observed even past the scan cap so a pointer is
    # never misclassified as source_removed just because the scan was capped.
    pointer_keys_by_sync: dict[int, set[str]] = {}
    for pointer in pointers:
        if pointer.sync_id in sync_by_id:
            pointer_keys_by_sync.setdefault(pointer.sync_id, set()).add(pointer.track_key)
    if pointer_keys_by_sync:
        pointer_sync_ids = list(pointer_keys_by_sync)
        rows = db.execute(
            base_stmt.where(PlaylistTrack.sync_id.in_(pointer_sync_ids)).order_by(
                PlaylistTrack.sync_id, PlaylistTrack.position, PlaylistTrack.id
            )
        ).all()
        matched_ids = set(
            db.execute(
                select(PlaylistTrackTarget.playlist_track_id).where(
                    PlaylistTrackTarget.target_id == connection.target_id,
                    PlaylistTrackTarget.playlist_track_id.in_([row.id for row, _ in rows]),
                )
            )
            .scalars()
            .all()
        )
        for row, sync_row in rows:
            key = compute_track_key(
                source=sync_row.source,
                item_id=row.item_id,
                title=row.source_title,
                artist=row.source_artist,
                album=row.source_album,
                duration_ms=row.source_duration_ms,
            )
            if key is None or key not in pointer_keys_by_sync.get(sync_row.id, set()):
                continue
            if (sync_row.id, key) in seen_entries:
                continue
            entries.append(_entry(row, sync_row, row.id in matched_ids))
            seen_entries.add((sync_row.id, key))
    return entries


def _project_connection_count(db: Any, project_id: int) -> int:
    rows = (
        db.execute(
            select(IntegrationConnection).where(IntegrationConnection.integration_id == "dispatch")
        )
        .scalars()
        .all()
    )
    count = 0
    for row in rows:
        if (row.config or {}).get("project_id") == project_id and row.state != "disconnected":
            count += 1
    return max(1, count)


def _target_display_name(target_id: str) -> str:
    try:
        return _registered_targets().get(target_id, target_id) or target_id
    except Exception:
        return target_id


def _latest_run_for_connection(
    db: Any, *, connection: IntegrationConnection, config: Any
) -> SyncRun | None:
    sync_stmt = select(ScheduledPlaylistSync.id).where(
        ScheduledPlaylistSync.user_id == connection.created_by
    )
    if not bool(getattr(config, "include_ad_hoc", False)):
        sync_stmt = sync_stmt.where(ScheduledPlaylistSync.schedule_interval != AD_HOC_INTERVAL)
    sync_ids = list(db.execute(sync_stmt).scalars().all())
    if not sync_ids:
        return None
    return (
        db.execute(
            select(SyncRun)
            .where(
                SyncRun.sync_id.in_(sync_ids),
                SyncRun.target_id == connection.target_id,
            )
            .order_by(SyncRun.created_at.desc(), SyncRun.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def _failure_count_since_success(db: Any, connection: IntegrationConnection) -> int:
    stmt = select(DispatchDelivery).where(
        DispatchDelivery.connection_id == connection.id,
        DispatchDelivery.state != DELIVERY_STATE_DONE,
        DispatchDelivery.last_error_code.in_(_CIRCUIT_FAILURE_CODES),
    )
    last_success = ensure_utc(connection.last_success_at)
    if last_success is not None:
        stmt = stmt.where(DispatchDelivery.updated_at > last_success)
    rows = db.execute(stmt).scalars().all()
    return sum(int(row.attempts or 0) for row in rows)


def _audit_transition_events(
    report: Any,
    *,
    connection_id: int,
    target_id: str,
    correlation_id: str,
    delivery_id: int,
) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []
    for raw in getattr(report, "events", None) or []:
        name = raw.get("event")
        mapped = _AUDIT_EVENT_NAMES.get(str(name))
        if mapped is None:
            continue
        details: dict[str, Any] = {
            "connection_id": connection_id,
            "target_id": target_id,
            "correlation_id": correlation_id,
            "delivery_id": delivery_id,
        }
        for key, value in raw.items():
            if key == "event":
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                details[key] = value[:255] if isinstance(value, str) else value
        summary = f"Dispatch {str(name).replace('_', ' ')} for '{target_id}'"
        events.append((mapped, summary, details))
    return events


def _log_audit_events(
    events: list[tuple[str, str, dict[str, Any]]], *, actor_user_id: str | None
) -> None:
    for event_type, summary, details in events:
        log_event_sync(
            event_type,
            summary,
            resource_type="integration_connection",
            resource_id=str(details.get("connection_id")),
            details=details,
            actor_user_id=actor_user_id,
        )


def _retire_delivery(
    db: Any,
    delivery: DispatchDelivery,
    *,
    reason: str,
    summary: str,
    now: datetime,
) -> None:
    delivery.state = DELIVERY_STATE_DEAD
    delivery.last_error_code = reason
    delivery.last_error_summary = summary[:500]
    delivery.next_attempt_at = None
    delivery.lease_token = None
    delivery.lease_expires_at = None
    delivery.updated_at = now


def _connection_for_update_query(connection_id: int) -> Any:
    """Row-lock query serialising delivery work per connection."""
    return (
        select(IntegrationConnection)
        .where(IntegrationConnection.id == connection_id)
        .with_for_update()
    )


def _load_connection_locked(db: Any, connection_id: int) -> IntegrationConnection | None:
    """Load a connection while holding its row lock until the transaction ends."""
    return db.execute(_connection_for_update_query(connection_id)).scalars().first()


def _recover_stale_lease(db: Any, delivery: DispatchDelivery, *, reference: datetime) -> bool:
    """Conditionally recover one stale in-flight lease.

    The UPDATE re-checks the row state and exact lease token in SQL so a
    worker that completed (or re-claimed) the delivery between the sweep's
    read and write is never clobbered.
    """
    old_token = delivery.lease_token
    final_attempt = int(delivery.attempts or 0) >= MAX_DELIVERY_ATTEMPTS
    values: dict[str, Any] = {
        "state": DELIVERY_STATE_DEAD if final_attempt else DELIVERY_STATE_PENDING,
        "lease_token": None,
        "lease_expires_at": None,
        "next_attempt_at": None,
        "updated_at": reference,
    }
    if final_attempt:
        values["last_error_code"] = delivery.last_error_code or "lease_expired"
        values["last_error_summary"] = "Delivery lease expired after the final attempt."
    conditions = [
        DispatchDelivery.id == delivery.id,
        DispatchDelivery.state == DELIVERY_STATE_IN_FLIGHT,
    ]
    if old_token is None:
        conditions.append(DispatchDelivery.lease_token.is_(None))
    else:
        conditions.append(DispatchDelivery.lease_token == old_token)
    result = db.execute(
        update(DispatchDelivery)
        .where(*conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) != 1:
        return False
    db.execute(
        update(IntegrationConnection)
        .where(
            IntegrationConnection.id == delivery.connection_id,
            IntegrationConnection.state == "half_open",
        )
        .values(state="circuit_open", last_used_at=reference)
        .execution_options(synchronize_session=False)
    )
    return True


def _safe_enqueue_delivery(delivery_id: int, *, countdown: float | None = None) -> bool:
    try:
        return _enqueue_delivery(delivery_id, countdown=countdown)
    except Exception:
        logger.warning(
            "Failed to enqueue Dispatch delivery %s; sweep will pick it up",
            delivery_id,
            exc_info=True,
        )
        return False


def _pending_due_delivery_ids(
    db: Any, connection_id: int, delivery_id: int, *, reference: datetime
) -> list[int]:
    rows = (
        db.execute(
            select(DispatchDelivery)
            .where(
                DispatchDelivery.connection_id == connection_id,
                DispatchDelivery.state == DELIVERY_STATE_PENDING,
                DispatchDelivery.id != delivery_id,
            )
            .order_by(DispatchDelivery.id)
        )
        .scalars()
        .all()
    )
    due: list[int] = []
    for row in rows:
        next_attempt = ensure_utc(row.next_attempt_at)
        if next_attempt is None or next_attempt <= reference:
            due.append(row.id)
    return due


def _defer_pending_for_circuit(
    db: Any, connection_id: int, delivery_id: int, *, open_until: datetime, reference: datetime
) -> list[tuple[int, float]]:
    rows = (
        db.execute(
            select(DispatchDelivery)
            .where(
                DispatchDelivery.connection_id == connection_id,
                DispatchDelivery.state == DELIVERY_STATE_PENDING,
                DispatchDelivery.id != delivery_id,
            )
            .order_by(DispatchDelivery.id)
        )
        .scalars()
        .all()
    )
    deferred: list[tuple[int, float]] = []
    for row in rows:
        current_next = ensure_utc(row.next_attempt_at)
        target = open_until
        if current_next is not None and current_next > target:
            target = current_next
        if current_next is None or current_next < open_until:
            row.next_attempt_at = open_until
            row.updated_at = reference
        delay = max(0.0, (target - reference).total_seconds())
        deferred.append((row.id, delay))
    return deferred


def _delivery_scope_retirement(
    payload: dict[str, Any], connection: IntegrationConnection
) -> tuple[str, str, str] | None:
    current_project = dict(connection.config or {}).get("project_id")
    if payload.get("connection_id") is not None and payload.get("connection_id") != connection.id:
        return (
            "retired_config",
            "config_error",
            "Delivery connection scope does not match the configured connection.",
        )
    if payload.get("target_id") is not None and payload.get("target_id") != connection.target_id:
        return (
            "retired_config",
            "config_error",
            "Delivery target scope does not match the configured connection.",
        )
    if payload.get("project_id") is not None and payload.get("project_id") != current_project:
        return (
            "retired_project",
            "project_changed",
            "Delivery belongs to a previous Dispatch project and was retired.",
        )
    return None


def _delivery_connection_retirement(
    connection: IntegrationConnection,
) -> tuple[str, str, str] | None:
    if not connection.enabled or connection.state == CONNECTION_STATE_DISCONNECTED:
        return (
            "retired_disconnected",
            "connection_disconnected",
            "Connection is disabled or disconnected; delivery retired.",
        )
    if not (connection.secrets or {}).get("token"):
        return (
            "retired_no_token",
            "connection_disconnected",
            "Connection has no stored token; delivery retired.",
        )
    return None


def _connection_still_accepts_delivery(
    connection: IntegrationConnection, payload: dict[str, Any]
) -> bool:
    if not connection.enabled or connection.state == CONNECTION_STATE_DISCONNECTED:
        return False
    if not (connection.secrets or {}).get("token"):
        return False
    return _delivery_scope_retirement(payload, connection) is None


def _requeue_due_pending_siblings(
    db: Any, connection_id: int, delivery_id: int, *, reference: datetime
) -> list[tuple[int, float | None]]:
    db.flush()
    return [
        (pending_id, None)
        for pending_id in _pending_due_delivery_ids(
            db, connection_id, delivery_id, reference=reference
        )
    ]


def _open_circuit_and_defer_siblings(
    db: Any,
    connection: IntegrationConnection,
    *,
    delivery_id: int,
    delivery_row: DispatchDelivery | None,
    reference: datetime,
    current_delay: float | None,
) -> tuple[float | None, list[tuple[int, float | None]]]:
    """Reopen the circuit and defer/enqueue every pending sibling row.

    Centralised so every failure path (transient circuit error, permanent
    non-circuit probe failure, unexpected exception) treats siblings the same.
    """
    connection.state = "circuit_open"
    open_until = reference + CIRCUIT_OPEN_DURATION
    retry_delay = current_delay
    db.flush()
    if delivery_row is not None and delivery_row.state == DELIVERY_STATE_PENDING:
        current_next = ensure_utc(delivery_row.next_attempt_at)
        if current_next is None or current_next < open_until:
            delivery_row.next_attempt_at = open_until
            delivery_row.updated_at = reference
            retry_delay = max(0.0, (open_until - reference).total_seconds())
    deferred = [
        (pending_id, delay if delay > 0 else None)
        for pending_id, delay in _defer_pending_for_circuit(
            db,
            connection.id,
            delivery_id,
            open_until=open_until,
            reference=reference,
        )
    ]
    return retry_delay, deferred


def sweep_dispatch_deliveries(
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    limit: int = 100,
    traceparent: str | None = None,
) -> dict[str, Any]:
    """Daily sweep: recover stale leases, then process due pending deliveries."""
    reference = ensure_utc(now) or datetime.now(UTC)
    factory = _sync_session_factory(session_factory)
    recovered = 0
    due_ids: list[int] = []
    with factory() as db:
        leases = (
            db.execute(
                select(DispatchDelivery).where(DispatchDelivery.state == DELIVERY_STATE_IN_FLIGHT)
            )
            .scalars()
            .all()
        )
        for delivery in leases:
            expires = ensure_utc(delivery.lease_expires_at)
            updated = ensure_utc(delivery.updated_at)
            stale_by_lease = expires is not None and expires < reference
            stale_by_age = updated is not None and reference - updated >= LEASE_DURATION
            if not (stale_by_lease or stale_by_age):
                continue
            if _recover_stale_lease(db, delivery, reference=reference):
                recovered += 1
        db.commit()
        db.expire_all()
        pending = (
            db.execute(
                select(DispatchDelivery)
                .where(DispatchDelivery.state == DELIVERY_STATE_PENDING)
                .order_by(DispatchDelivery.next_attempt_at.asc().nullsfirst(), DispatchDelivery.id)
            )
            .scalars()
            .all()
        )
        for delivery in pending:
            next_attempt = ensure_utc(delivery.next_attempt_at)
            if next_attempt is not None and next_attempt > reference:
                continue
            due_ids.append(delivery.id)
            if len(due_ids) >= limit:
                break

    outcomes: dict[str, int] = {}
    for delivery_id in due_ids:
        from app.services.delivery_processor import process_delivery

        result = process_delivery(
            delivery_id,
            now=reference,
            session_factory=factory,
            traceparent=traceparent,
        )
        outcomes[result] = outcomes.get(result, 0) + 1
    return {"recovered": recovered, "due": len(due_ids), "outcomes": outcomes}


def run_dispatch_retention_sweep(
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    batch_size: int = 500,
) -> dict[str, int]:
    """Bounded retention sweep for terminal Dispatch tasks and track pointers."""
    from sqlalchemy import delete, or_

    reference = ensure_utc(now) or datetime.now(UTC)
    factory = _sync_session_factory(session_factory)
    batch = max(1, int(batch_size))
    pruned_tasks = 0
    pruned_pointers = 0
    with factory() as db:
        connections = db.execute(select(IntegrationConnection)).scalars().all()
        for connection in connections:
            config = dict(connection.config or {})
            days = int(config.get("history_retention_days", 365) or 365)
            cutoff = reference - timedelta(days=max(1, days))
            active_task_ids = select(DispatchArtistTask.id).where(
                DispatchArtistTask.connection_id == connection.id,
                DispatchArtistTask.state.not_in(_TERMINAL_TASK_STATES),
            )
            terminal_old_task_ids = select(DispatchArtistTask.id).where(
                DispatchArtistTask.connection_id == connection.id,
                DispatchArtistTask.state.in_(_TERMINAL_TASK_STATES),
                DispatchArtistTask.updated_at < cutoff,
            )
            while True:
                pointer_ids = (
                    db.execute(
                        select(DispatchTrackPointer.id)
                        .where(
                            DispatchTrackPointer.connection_id == connection.id,
                            DispatchTrackPointer.updated_at < cutoff,
                            or_(
                                DispatchTrackPointer.parent_artist_task_id.is_(None),
                                DispatchTrackPointer.parent_artist_task_id.not_in(active_task_ids),
                            ),
                            or_(
                                DispatchTrackPointer.state.in_(("suppressed", "abandoned")),
                                DispatchTrackPointer.parent_artist_task_id.in_(
                                    terminal_old_task_ids
                                ),
                            ),
                        )
                        .order_by(DispatchTrackPointer.id)
                        .limit(batch)
                    )
                    .scalars()
                    .all()
                )
                if not pointer_ids:
                    break
                db.execute(
                    delete(DispatchTrackPointer).where(DispatchTrackPointer.id.in_(pointer_ids))
                )
                db.commit()
                pruned_pointers += len(pointer_ids)
                if len(pointer_ids) < batch:
                    break
            while True:
                task_ids = (
                    db.execute(
                        select(DispatchArtistTask.id)
                        .where(
                            DispatchArtistTask.connection_id == connection.id,
                            DispatchArtistTask.state.in_(_TERMINAL_TASK_STATES),
                            DispatchArtistTask.updated_at < cutoff,
                        )
                        .order_by(DispatchArtistTask.id)
                        .limit(batch)
                    )
                    .scalars()
                    .all()
                )
                if not task_ids:
                    break
                db.execute(
                    update(DispatchTrackPointer)
                    .where(DispatchTrackPointer.parent_artist_task_id.in_(task_ids))
                    .values(parent_artist_task_id=None)
                )
                db.execute(delete(DispatchArtistTask).where(DispatchArtistTask.id.in_(task_ids)))
                db.commit()
                pruned_tasks += len(task_ids)
                if len(task_ids) < batch:
                    break
    logger.info(
        "Dispatch retention sweep pruned artist_tasks=%s track_pointers=%s",
        pruned_tasks,
        pruned_pointers,
    )
    return {"artist_tasks": pruned_tasks, "track_pointers": pruned_pointers}


# ── Public facade ───────────────────────────────────────────────
# The implementation is split into focused modules (connection CRUD and the
# durable delivery processor); this module keeps the shared helpers and
# re-exports the public surface so existing imports keep working.

_FACADE_EXPORTS: dict[str, str] = {
    "_connection": "app.services.integration_connections",
    "_require_connection": "app.services.integration_connections",
    "list_integrations": "app.services.integration_connections",
    "_managed_task_counts": "app.services.integration_connections",
    "_bounded_int_map": "app.services.integration_connections",
    "_bounded_warning_list": "app.services.integration_connections",
    "_last_reconcile": "app.services.integration_connections",
    "connection_to_out": "app.services.integration_connections",
    "list_connections": "app.services.integration_connections",
    "_coerce_secret": "app.services.integration_connections",
    "_validation_error": "app.services.integration_connections",
    "_revision_conflict": "app.services.integration_connections",
    "_project_change_conflict": "app.services.integration_connections",
    "_parse_if_match": "app.services.integration_connections",
    "_stored_token": "app.services.integration_connections",
    "_abandon_managed_rows": "app.services.integration_connections",
    "save_connection": "app.services.integration_connections",
    "disconnect_connection": "app.services.integration_connections",
    "test_connection": "app.services.integration_connections",
    "push_connection": "app.services.integration_connections",
    "preview_connection": "app.services.lidarr_service",
    "resolve_connection": "app.services.lidarr_service",
    "retry_connection": "app.services.integration_connections",
    "list_managed_tasks": "app.services.integration_connections",
    "DeliveryClaim": "app.services.delivery_processor",
    "DeliveryProcessor": "app.services.delivery_processor",
    "DeliveryResult": "app.services.delivery_processor",
    "process_delivery": "app.services.delivery_processor",
}


def __getattr__(name: str) -> Any:
    module_path = _FACADE_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    return getattr(import_module(module_path), name)
