"""Integration connection persistence and Dispatch settings operations.

This module owns the only write path for
``integration_connection.secrets``: every declared sensitive value is
encrypted with the application master key before it reaches the database and
undeclared secret keys are rejected. API responses are projected through the
secret-free schemas in :mod:`src.app.schemas.integrations`; token plaintext and
ciphertext never leave this module.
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
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.constants import AD_HOC_INTERVAL
from src.app.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from src.app.core.integrations.registry import IntegrationRegistry
from src.app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
)
from src.app.schemas.integrations import (
    IntegrationConnectionOut,
    IntegrationConnectionUpdate,
    IntegrationLastReconcile,
    IntegrationManagedTaskOut,
    IntegrationOut,
    IntegrationPushResponse,
    IntegrationRetryResponse,
    IntegrationTestResponse,
)
from src.app.services.audit import log_event, log_event_sync
from src.app.services.crypto import DecryptionError, decrypt_token, encrypt_token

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
    import src.app.core.targets  # noqa: F401 - trigger registration
    from src.app.core.targets.registry import TargetRegistry

    return {
        target_id: TargetRegistry.get(target_id).display_name for target_id in TargetRegistry.ids()
    }


def _require_target(target_id: str) -> str:
    targets = _registered_targets()
    if target_id not in targets:
        available = ", ".join(sorted(targets)) or "(none)"
        raise NotFoundError(f"Unknown target '{target_id}'. Available: {available}")
    return targets[target_id]


async def _connection(
    session: AsyncSession, integration_id: str, target_id: str
) -> IntegrationConnection | None:
    stmt = select(IntegrationConnection).where(
        IntegrationConnection.integration_id == integration_id,
        IntegrationConnection.target_id == target_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _require_connection(
    session: AsyncSession, integration_id: str, target_id: str
) -> IntegrationConnection:
    connection = await _connection(session, integration_id, target_id)
    if connection is None:
        raise NotFoundError(f"No {integration_id} connection for target '{target_id}'")
    return connection


# ── Projection (secret-free) ─────────────────────────────────────


def list_integrations() -> list[IntegrationOut]:
    """Registered integrations with display name, capabilities and field metadata."""
    payload: list[IntegrationOut] = []
    for integration in IntegrationRegistry.classes():
        payload.append(
            IntegrationOut(
                id=integration.integration_id,
                display_name=integration.display_name,
                capabilities=sorted(capability.value for capability in integration.capabilities),
                config_fields=integration.config_fields(),
            )
        )
    return payload


async def _managed_task_counts(session: AsyncSession, connection_id: int) -> dict[str, int]:
    stmt = (
        select(DispatchArtistTask.state, func.count())
        .where(DispatchArtistTask.connection_id == connection_id)
        .group_by(DispatchArtistTask.state)
    )
    return {state: count for state, count in (await session.execute(stmt)).all()}


def _bounded_int_map(value: Any, allowed: tuple[str, ...]) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, int] = {}
    for key in allowed:
        if key not in value:
            continue
        try:
            result[key] = max(0, int(value[key]))
        except TypeError, ValueError:
            continue
    return result


def _bounded_warning_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for raw in value[:20]:
        cleaned = " ".join(str(raw or "").split())[:300]
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


async def _last_reconcile(
    session: AsyncSession, connection_id: int
) -> IntegrationLastReconcile | None:
    stmt = (
        select(DispatchDelivery)
        .where(DispatchDelivery.connection_id == connection_id)
        .order_by(DispatchDelivery.id.desc())
        .limit(1)
    )
    delivery = (await session.execute(stmt)).scalar_one_or_none()
    if delivery is None:
        return None
    payload = delivery.payload if isinstance(delivery.payload, dict) else {}
    return IntegrationLastReconcile(
        delivery_id=delivery.id,
        kind=delivery.kind,
        state=delivery.state,
        attempts=delivery.attempts,
        error_code=delivery.last_error_code,
        created_at=delivery.created_at,
        updated_at=delivery.updated_at,
        counts=_bounded_int_map(payload.get("counts"), _COUNT_FIELDS),
        skipped=_bounded_int_map(payload.get("skipped"), _SKIPPED_FIELDS),
        warnings=_bounded_warning_list(payload.get("warnings")),
    )


async def connection_to_out(
    session: AsyncSession,
    connection: IntegrationConnection | None,
    *,
    integration_id: str,
    target_id: str,
    target_name: str,
) -> IntegrationConnectionOut:
    """Project one connection (or its absence) without any secret material."""
    if connection is None:
        return IntegrationConnectionOut(
            integration_id=integration_id,
            target_id=target_id,
            target_name=target_name,
            configured=False,
            enabled=False,
            auto_push=True,
            state="unconfigured",
            revision=0,
            config={},
        )
    try:
        sensitive = set(_integration(integration_id).sensitive_keys) | {"token"}
    except NotFoundError:
        sensitive = {"token"}
    stored_config = {
        str(key): value
        for key, value in dict(connection.config or {}).items()
        if str(key) not in sensitive
    }
    config = stored_config
    return IntegrationConnectionOut(
        integration_id=connection.integration_id,
        target_id=connection.target_id,
        target_name=target_name,
        configured=True,
        enabled=connection.enabled,
        auto_push=connection.auto_push,
        state=connection.state,
        revision=connection.revision,
        config=stored_config,
        base_url=config.get("base_url"),
        project_id=config.get("project_id"),
        project_name=None,
        resolve_status_id=config.get("resolve_status_id"),
        resolve_status_name=None,
        token_set=bool((connection.secrets or {}).get("token")),
        include_ad_hoc=bool(config.get("include_ad_hoc", False)),
        allow_private_network=bool(config.get("allow_private_network", False)),
        allow_insecure_http=bool(config.get("allow_insecure_http", False)),
        min_unique_tracks_per_artist=int(config.get("min_unique_tracks_per_artist", 1)),
        track_subtask_mode=str(config.get("track_subtask_mode", "off")),
        subtask_after_runs=int(config.get("subtask_after_runs", 2)),
        max_track_subtasks=int(config.get("max_track_subtasks", 20)),
        history_retention_days=int(config.get("history_retention_days", 365)),
        created_by=connection.created_by,
        last_used_at=connection.last_used_at,
        last_success_at=connection.last_success_at,
        last_error_code=connection.last_error_code,
        last_error_summary=connection.last_error_summary,
        managed_task_counts=await _managed_task_counts(session, connection.id),
        last_reconcile=await _last_reconcile(session, connection.id),
    )


async def list_connections(
    session: AsyncSession, integration_id: str
) -> list[IntegrationConnectionOut]:
    """One secret-free row per sync target, configured or not."""
    _integration(integration_id)
    rows = (
        (
            await session.execute(
                select(IntegrationConnection).where(
                    IntegrationConnection.integration_id == integration_id
                )
            )
        )
        .scalars()
        .all()
    )
    by_target = {row.target_id: row for row in rows}
    names = _registered_targets()
    # Registered targets in registry order, then any orphaned connection rows
    # (target plugin removed) so saved settings never become invisible.
    ordered = list(names) + sorted(set(by_target) - set(names))
    return [
        await connection_to_out(
            session,
            by_target.get(target_id),
            integration_id=integration_id,
            target_id=target_id,
            target_name=names.get(target_id, target_id),
        )
        for target_id in ordered
    ]


# ── Validation helpers ──────────────────────────────────────────


def _coerce_secret(value: Any) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


def _validation_error(exc: ValidationError) -> ValidationFailedError:
    """Map a pydantic rejection to a 422 that never echoes submitted values.

    ``details`` is a string-keyed ``{field_path: message}`` map so the HTTP
    envelope is ``{"detail": ..., "errors": {"base_url": "..."}}``.
    """
    issues: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ())) or "config"
        msg = str(error.get("msg", "Invalid value"))
        issues.append({"loc": loc.split("."), "msg": msg})
        if loc not in errors:
            errors[loc] = msg
    summary = "; ".join(f"{'.'.join(issue['loc']) or 'config'}: {issue['msg']}" for issue in issues)
    return ValidationFailedError(f"Invalid integration configuration: {summary}", details=errors)


def _revision_conflict() -> ConflictError:
    return ConflictError(
        "settings_revision_conflict: this connection changed since it was loaded. "
        "Reload it and try again.",
        details={"code": "settings_revision_conflict", "reload": True},
    )


def _project_change_conflict() -> ConflictError:
    return ConflictError(
        "project_change_requires_confirmation: changing the Dispatch project abandons "
        "the managed tasks created in the previous project. Resend with "
        "confirm_abandon=true.",
        details={"code": "project_change_requires_confirmation", "confirm_abandon": True},
    )


def _parse_if_match(value: str) -> int:
    candidate = value.strip()
    if candidate.startswith("W/"):
        candidate = candidate[2:].strip()
    candidate = candidate.strip('"')
    if not candidate.isdigit():
        raise BadRequestError('If-Match must be a connection revision, e.g. If-Match: "3"')
    return int(candidate)


def _stored_token(connection: IntegrationConnection | None) -> str | None:
    ciphertext = ((connection.secrets or {}) if connection is not None else {}).get("token")
    if not ciphertext:
        return None
    try:
        return decrypt_token(ciphertext)
    except DecryptionError as exc:
        raise ValidationFailedError(
            "The stored Dispatch token cannot be decrypted (the secret key may have "
            "rotated). Re-enter the token and save."
        ) from exc


# ── Save / disconnect ───────────────────────────────────────────


async def _abandon_managed_rows(
    session: AsyncSession,
    connection_id: int,
    *,
    reason: str,
    include_dead: bool = False,
) -> None:
    """Stop managing a connection's tasks/pointers and retire deliveries.

    Dispatch itself is never touched: only Ampy3's local bookkeeping changes,
    so the remote tasks remain exactly as the operator sees them. Suppressed
    pointers are deliberate suppression memory and are preserved across
    disconnect/re-enable.
    """
    now = datetime.now(UTC)
    await session.execute(
        update(DispatchArtistTask)
        .where(
            DispatchArtistTask.connection_id == connection_id,
            DispatchArtistTask.state.in_(_ABANDONABLE_TASK_STATES),
        )
        .values(state="abandoned", updated_at=now)
    )
    await session.execute(
        update(DispatchTrackPointer)
        .where(
            DispatchTrackPointer.connection_id == connection_id,
            DispatchTrackPointer.state.not_in(("abandoned", "suppressed")),
        )
        .values(state="abandoned", updated_at=now)
    )
    delivery_states = (
        (DELIVERY_STATE_PENDING, DELIVERY_STATE_IN_FLIGHT, DELIVERY_STATE_DEAD)
        if include_dead
        else _OPEN_DELIVERY_STATES
    )
    await session.execute(
        update(DispatchDelivery)
        .where(
            DispatchDelivery.connection_id == connection_id,
            DispatchDelivery.state.in_(delivery_states),
        )
        .values(
            state=DELIVERY_STATE_DEAD,
            last_error_code=reason,
            lease_token=None,
            lease_expires_at=None,
            updated_at=now,
        )
    )


async def save_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    body: IntegrationConnectionUpdate,
    if_match: str | None,
    actor_user_id: str,
) -> IntegrationConnectionOut:
    """Create or update one connection with all-or-nothing config validation.

    Optimistic concurrency: an existing row requires ``expected_revision`` (or
    ``If-Match``) and a stale value is a 409 ``settings_revision_conflict``.
    Secrets are kept/replaced/cleared inside ``config`` without ever being
    stored in plaintext.
    """
    integration = _integration(integration_id)
    target_name = _require_target(target_id)

    connection = (
        await session.execute(
            select(IntegrationConnection)
            .where(
                IntegrationConnection.integration_id == integration_id,
                IntegrationConnection.target_id == target_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    expected_revision = body.expected_revision
    if if_match is not None:
        header_revision = _parse_if_match(if_match)
        if expected_revision is not None and expected_revision != header_revision:
            raise BadRequestError("If-Match does not match expected_revision")
        expected_revision = header_revision
    if connection is not None:
        if expected_revision is None:
            raise BadRequestError("expected_revision is required to update an existing connection")
        if expected_revision != connection.revision:
            raise _revision_conflict()
    elif expected_revision not in (None, 0):
        raise _revision_conflict()

    submitted = dict(body.config)
    sensitive_keys = set(integration.sensitive_keys)

    # Non-secret fields merge over the stored document; explicit null clears an
    # optional field, omitted keys keep their stored value.
    candidate: dict[str, Any] = dict(connection.config or {}) if connection else {}
    for key, value in submitted.items():
        if key in sensitive_keys:
            continue
        if value is None:
            candidate.pop(key, None)
        else:
            candidate[key] = value

    # Secret semantics: omitted/empty keeps, non-empty replaces, null clears.
    existing_secrets = dict(connection.secrets or {}) if connection else {}
    new_secrets = dict(existing_secrets)
    token_cleared = False
    token_replaced = False
    effective_token: str | None = None
    if "token" in submitted:
        raw_token = submitted["token"]
        if raw_token is None:
            token_cleared = bool(existing_secrets.get("token"))
            new_secrets.pop("token", None)
        elif _coerce_secret(raw_token).strip():
            effective_token = _coerce_secret(raw_token)
            new_secrets["token"] = encrypt_token(effective_token) or ""
            token_replaced = True
        else:
            effective_token = _stored_token(connection)
    else:
        effective_token = _stored_token(connection)
    if effective_token is not None:
        candidate["token"] = effective_token

    try:
        validated = integration.config_model.model_validate(candidate)
    except ValidationError as exc:
        raise _validation_error(exc) from exc

    enabled = body.enabled if body.enabled is not None else bool(connection and connection.enabled)
    if enabled and not new_secrets.get("token"):
        raise ValidationFailedError(
            "A Dispatch token is required to enable this connection.",
            details={"token": "Required to enable the connection"},
        )

    previous_project = (connection.config or {}).get("project_id") if connection else None
    project_changed = (
        connection is not None
        and previous_project is not None
        and validated.project_id != previous_project
    )
    if project_changed and not body.confirm_abandon:
        raise _project_change_conflict()

    previous_state = connection.state if connection is not None else None
    if connection is None:
        connection = IntegrationConnection(
            integration_id=integration_id,
            target_id=target_id,
            created_by=actor_user_id,
            revision=1,
        )
        session.add(connection)
    else:
        connection.revision += 1
    connection.config = validated.model_dump(mode="json", exclude={"token"})
    connection.secrets = new_secrets
    if body.enabled is not None:
        connection.enabled = body.enabled
    if body.auto_push is not None:
        connection.auto_push = body.auto_push
    # Preserve an active delivery circuit for unrelated saves. Explicit
    # enable/disable, token replacement or token clearing reset it; a token
    # clear also drops a stale credential-rejected error.
    if body.enabled is not None or token_replaced or token_cleared or connection is None:
        connection.state = CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
    elif previous_state in ("circuit_open", "half_open"):
        connection.state = previous_state
    else:
        connection.state = CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
    if (token_replaced or token_cleared) and connection.last_error_code == "credential_rejected":
        connection.last_error_code = None
        connection.last_error_summary = None
    reenqueue_ids: list[int] = []
    if project_changed:
        await session.flush()
        await _abandon_managed_rows(
            session, connection.id, reason="project_changed", include_dead=True
        )
    elif token_replaced and connection.enabled:
        # Updating the token restores operation: reset dead credential rows
        # and re-arm any pending deliveries that were blocked by the circuit.
        now = datetime.now(UTC)
        rows = (
            (
                await session.execute(
                    select(DispatchDelivery).where(
                        DispatchDelivery.connection_id == connection.id,
                        or_(
                            DispatchDelivery.state == DELIVERY_STATE_PENDING,
                            (DispatchDelivery.state == DELIVERY_STATE_DEAD)
                            & (DispatchDelivery.last_error_code == "credential_rejected"),
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            if row.state == DELIVERY_STATE_DEAD:
                row.attempts = 0
                row.last_error_code = None
                row.last_error_summary = None
            row.state = DELIVERY_STATE_PENDING
            row.next_attempt_at = None
            row.lease_token = None
            row.lease_expires_at = None
            row.updated_at = now
            if row.id not in reenqueue_ids:
                reenqueue_ids.append(row.id)
    try:
        await session.commit()
    except IntegrityError:
        # Two operators created the same (integration, target) row at once:
        # the unique constraint is the tiebreaker, report it as a conflict.
        await session.rollback()
        raise _revision_conflict() from None
    await session.refresh(connection)
    for delivery_id in reenqueue_ids:
        await _enqueue_delivery_async(delivery_id)

    await log_event(
        "integration.dispatch.saved",
        f"Dispatch connection for '{target_id}' saved",
        resource_type="integration_connection",
        resource_id=str(connection.id),
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "project_id": connection.config.get("project_id"),
            "enabled": connection.enabled,
            "revision": connection.revision,
        },
        actor_user_id=actor_user_id,
    )
    if token_cleared:
        await log_event(
            "integration.dispatch.token_cleared",
            f"Dispatch token cleared for '{target_id}'",
            resource_type="integration_connection",
            resource_id=str(connection.id),
            details={"integration_id": integration_id, "target_id": target_id},
            actor_user_id=actor_user_id,
        )

    return await connection_to_out(
        session,
        connection,
        integration_id=integration_id,
        target_id=target_id,
        target_name=target_name,
    )


async def disconnect_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    actor_user_id: str,
) -> int:
    """Soft-disconnect: clear secrets, disable, abandon pointers.

    Dispatch tasks are untouched; only Ampy3's local bookkeeping is retired.
    Returns the connection id.
    """
    _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    had_token = bool((connection.secrets or {}).get("token"))
    connection.secrets = {}
    connection.enabled = False
    connection.state = CONNECTION_STATE_DISCONNECTED
    if connection.last_error_code == "credential_rejected":
        connection.last_error_code = None
        connection.last_error_summary = None
    connection.revision += 1
    await _abandon_managed_rows(session, connection.id, reason="connection_disconnected")
    await session.commit()
    await session.refresh(connection)

    if had_token:
        await log_event(
            "integration.dispatch.token_cleared",
            f"Dispatch token cleared for '{target_id}'",
            resource_type="integration_connection",
            resource_id=str(connection.id),
            details={"integration_id": integration_id, "target_id": target_id},
            actor_user_id=actor_user_id,
        )
    return connection.id


# ── Draft test ──────────────────────────────────────────────────


async def test_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    draft: dict[str, Any],
) -> IntegrationTestResponse:
    """Probe Dispatch with draft values merged over stored ones; persist nothing."""
    integration = _integration(integration_id)
    _require_target(target_id)
    connection = await _connection(session, integration_id, target_id)

    sensitive_keys = set(integration.sensitive_keys)
    merged: dict[str, Any] = dict(connection.config or {}) if connection else {}
    for key, value in draft.items():
        if key in sensitive_keys:
            continue
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value

    # Token: a non-empty draft value wins; omitted/empty/null falls back to the
    # stored token. Nothing is written back.
    draft_token = draft.get("token")
    if draft_token is not None and _coerce_secret(draft_token).strip():
        merged["token"] = _coerce_secret(draft_token)
    else:
        try:
            stored = _stored_token(connection)
        except ValidationFailedError as exc:
            # Not a malformed draft: report the unreadable stored credential as
            # a normal failed test so the UI can prompt for a re-entered token.
            return IntegrationTestResponse(
                ok=False, error_code="token_unreadable", error_message=exc.message
            )
        if stored is not None:
            merged["token"] = stored

    try:
        validated = integration.config_model.model_validate(merged)
    except ValidationError as exc:
        raise _validation_error(exc) from exc

    result = await integration.test_connection(validated)
    response = IntegrationTestResponse.model_validate(result)
    await log_event(
        "integration.dispatch.tested",
        f"Dispatch connection test for '{target_id}' completed",
        resource_type="integration_connection",
        resource_id=str(connection.id) if connection is not None else None,
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "ok": response.ok,
            "error_code": response.error_code,
            "project_id": response.project_id,
        },
    )
    return response


# ── Manual push / retry / tasks ──────────────────────────────────


async def push_connection(
    session: AsyncSession, *, integration_id: str, target_id: str
) -> IntegrationPushResponse:
    """Accept one manual reconcile delivery, deduped per connection-minute.

    The durable row is the stub: Task 9 adds the enqueue/processing that turns
    it into Dispatch writes.
    """
    _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    if not connection.enabled or not (connection.secrets or {}).get("token"):
        raise ConflictError(
            "The connection must be enabled with a saved token before pushing.",
            details={"code": "connection_not_configured"},
        )

    minute = int(datetime.now(UTC).timestamp() // 60)
    dedupe_key = f"manual:{connection.id}:{minute}"
    existing = (
        await session.execute(
            select(DispatchDelivery).where(DispatchDelivery.dedupe_key == dedupe_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return IntegrationPushResponse(
            delivery_id=existing.id, correlation_id=existing.correlation_id
        )

    delivery = DispatchDelivery(
        connection_id=connection.id,
        kind="manual_push",
        dedupe_key=dedupe_key,
        payload={
            "connection_id": connection.id,
            "target_id": connection.target_id,
            "project_id": (connection.config or {}).get("project_id"),
        },
        state=DELIVERY_STATE_PENDING,
        correlation_id=str(uuid.uuid4()),
        attempts=0,
    )
    session.add(delivery)
    try:
        await session.commit()
    except IntegrityError:
        # A concurrent push won the same minute's dedupe key.
        await session.rollback()
        existing = (
            await session.execute(
                select(DispatchDelivery).where(DispatchDelivery.dedupe_key == dedupe_key)
            )
        ).scalar_one()
        return IntegrationPushResponse(
            delivery_id=existing.id, correlation_id=existing.correlation_id
        )
    await session.refresh(delivery)
    await _enqueue_delivery_async(delivery.id)
    return IntegrationPushResponse(delivery_id=delivery.id, correlation_id=delivery.correlation_id)


async def retry_connection(
    session: AsyncSession, *, integration_id: str, target_id: str
) -> IntegrationRetryResponse:
    """Reset dead deliveries to pending after an operator fix.

    Only deliveries that failed on their own are reset. Rows retired because
    the connection was disconnected or its project abandoned (terminal
    ``last_error_code``) stay dead, rows whose payload targets a different
    project/connection scope stay dead, and a disabled or token-less
    connection cannot be retried at all.
    """
    _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    if not connection.enabled or not (connection.secrets or {}).get("token"):
        raise ConflictError(
            "The connection must be enabled with a saved token before retrying.",
            details={"code": "connection_not_configured"},
        )
    project_id = (connection.config or {}).get("project_id")
    rows = (
        (
            await session.execute(
                select(DispatchDelivery).where(
                    DispatchDelivery.connection_id == connection.id,
                    DispatchDelivery.state == DELIVERY_STATE_DEAD,
                    # NULL is "failed on its own"; only explicit retirement reasons
                    # are excluded (NOT IN is NULL-unsafe without the OR).
                    or_(
                        DispatchDelivery.last_error_code.is_(None),
                        DispatchDelivery.last_error_code.not_in(_RETIRED_DELIVERY_REASONS),
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    reset_ids: list[int] = []
    for row in rows:
        payload = row.payload or {}
        payload_project = payload.get("project_id")
        payload_connection = payload.get("connection_id")
        payload_target = payload.get("target_id")
        if payload_project is not None and payload_project != project_id:
            row.state = DELIVERY_STATE_DEAD
            row.last_error_code = "project_changed"
            row.updated_at = now
            continue
        if payload_connection is not None and payload_connection != connection.id:
            row.state = DELIVERY_STATE_DEAD
            row.last_error_code = "config_error"
            row.updated_at = now
            continue
        if payload_target is not None and payload_target != connection.target_id:
            row.state = DELIVERY_STATE_DEAD
            row.last_error_code = "config_error"
            row.updated_at = now
            continue
        row.state = DELIVERY_STATE_PENDING
        row.attempts = 0
        row.next_attempt_at = None
        row.lease_token = None
        row.lease_expires_at = None
        row.last_error_code = None
        row.last_error_summary = None
        row.updated_at = now
        reset_ids.append(row.id)
    if reset_ids:
        connection.state = CONNECTION_STATE_OK
        connection.last_error_code = None
        connection.last_error_summary = None
    await session.commit()
    for delivery_id in reset_ids:
        await _enqueue_delivery_async(delivery_id)
    return IntegrationRetryResponse(reset=len(reset_ids))


async def list_managed_tasks(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    state: str | None = None,
) -> list[IntegrationManagedTaskOut]:
    """Operator-visible managed artist tasks for one connection."""
    _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    stmt = (
        select(DispatchArtistTask)
        .where(DispatchArtistTask.connection_id == connection.id)
        .order_by(DispatchArtistTask.id.desc())
    )
    if state:
        stmt = stmt.where(DispatchArtistTask.state == state)
    rows = (await session.execute(stmt)).scalars().all()
    return [IntegrationManagedTaskOut.model_validate(row) for row in rows]


# ── Durable delivery outbox: hook, worker processing, retries, sweep ──────


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _sync_session_factory(session_factory: Any = None) -> Any:
    if session_factory is not None:
        return session_factory
    if SessionLocal is not None:
        return SessionLocal
    from src.app import db as app_db

    return app_db.SessionLocal


def _enqueue_delivery(delivery_id: int, *, countdown: float | None = None) -> bool:
    """Best-effort Celery enqueue bounded by a short join timeout.

    The durable row is already committed before this runs; if the broker is
    unavailable (or slow), the daily sweep still finds the due row.
    """
    outcome: dict[str, bool] = {"ok": False}

    def _send() -> None:
        try:
            from src.app.worker.integration_tasks import dispatch_reconcile_task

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
    from src.app.core.integrations.dispatch.reconcile import (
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
        updated_at = _as_utc(row.updated_at)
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
                created_at=_as_utc(row.created_at),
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
    row.updated_at = _as_utc(record.updated_at) or _as_utc(record.terminal_at) or now
    if row.created_at is None:
        row.created_at = _as_utc(record.created_at) or now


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
    from src.app.core.integrations.dispatch.reconcile import attach_pointers_to_task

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
                created_at=_as_utc(record.created_at) or now,
                updated_at=_as_utc(record.updated_at) or now,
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
    from src.app.core.integrations.dispatch.grouping import TrackEntry, compute_track_key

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
            recency=_as_utc(sync_row.last_synced_at)
            or _as_utc(sync_row.updated_at)
            or _as_utc(sync_row.created_at),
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
    last_success = _as_utc(connection.last_success_at)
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
        next_attempt = _as_utc(row.next_attempt_at)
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
        current_next = _as_utc(row.next_attempt_at)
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
        current_next = _as_utc(delivery_row.next_attempt_at)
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


def process_delivery(
    delivery_id: int,
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    traceparent: str | None = None,
) -> str:
    """Claim and process one durable delivery; returns a short status string."""
    reference = _as_utc(now) or datetime.now(UTC)
    factory = _sync_session_factory(session_factory)
    lease_token: str | None = None
    correlation_id = ""
    connection_id = 0
    target_id = ""
    attempts = 0
    payload_snapshot: dict[str, Any] = {}
    prior_connection_state = CONNECTION_STATE_OK
    actor_user_id: str | None = None
    post_commit_enqueue: list[tuple[int, float | None]] = []
    early_outcome: str | None = None

    with factory() as db:
        delivery = (
            db.execute(
                select(DispatchDelivery).where(DispatchDelivery.id == delivery_id).with_for_update()
            )
            .scalars()
            .first()
        )
        if delivery is None:
            return "missing"
        connection = _load_connection_locked(db, delivery.connection_id)
        if connection is None:
            _retire_delivery(
                db,
                delivery,
                reason="config_error",
                summary="Connection no longer exists.",
                now=reference,
            )
            db.commit()
            return "retired_config"
        if delivery.state in (DELIVERY_STATE_DONE, DELIVERY_STATE_DEAD):
            return f"skipped_{delivery.state}"
        if delivery.state == DELIVERY_STATE_IN_FLIGHT:
            expires = _as_utc(delivery.lease_expires_at)
            if expires is not None and reference < expires:
                return "skipped_busy"
            delivery.state = DELIVERY_STATE_PENDING
            delivery.lease_token = None
            delivery.lease_expires_at = None
        if delivery.state != DELIVERY_STATE_PENDING:
            return f"skipped_{delivery.state}"
        next_attempt = _as_utc(delivery.next_attempt_at)
        if next_attempt is not None and next_attempt > reference:
            return "skipped_not_due"

        payload = dict(delivery.payload or {})
        retirement = _delivery_scope_retirement(payload, connection)
        if retirement is None:
            retirement = _delivery_connection_retirement(connection)
        if retirement is not None:
            outcome, reason, summary = retirement
            _retire_delivery(db, delivery, reason=reason, summary=summary, now=reference)
            db.commit()
            return outcome

        if delivery.attempts >= MAX_DELIVERY_ATTEMPTS:
            delivery.state = DELIVERY_STATE_DEAD
            delivery.last_error_code = delivery.last_error_code or "max_attempts_exhausted"
            delivery.last_error_summary = (
                delivery.last_error_summary or "Delivery attempts exhausted."
            )
            delivery.next_attempt_at = None
            delivery.lease_token = None
            delivery.lease_expires_at = None
            delivery.updated_at = reference
            db.commit()
            return "dead_max_attempts"

        prior_connection_state = connection.state
        if connection.state == "half_open":
            # Another worker owns the half-open probe. Re-enqueue shortly so a
            # probe that vanishes cannot starve this sibling until the sweep.
            post_commit_enqueue.append((delivery_id, CIRCUIT_PROBE_SKIP_RETRY_SECONDS))
            early_outcome = "skipped_circuit_probe"
        elif connection.state == "circuit_open":
            if connection.last_error_code == "credential_rejected":
                return "skipped_circuit_credential"
            opened = _as_utc(connection.last_used_at) or reference
            open_until = opened + CIRCUIT_OPEN_DURATION
            if reference < open_until:
                current_next = _as_utc(delivery.next_attempt_at)
                target_until = open_until
                if current_next is not None and current_next > target_until:
                    target_until = current_next
                if current_next is None or current_next < open_until:
                    delivery.next_attempt_at = open_until
                    delivery.updated_at = reference
                    db.commit()
                delay = max(0.0, (target_until - reference).total_seconds())
                post_commit_enqueue.append((delivery_id, delay if delay > 0 else None))
                early_outcome = "skipped_circuit_open"
            else:
                connection.state = "half_open"
                prior_connection_state = "half_open"

        if early_outcome is None:
            lease_token = uuid.uuid4().hex
            delivery.attempts = int(delivery.attempts or 0) + 1
            delivery.state = DELIVERY_STATE_IN_FLIGHT
            delivery.lease_token = lease_token
            delivery.lease_expires_at = reference + LEASE_DURATION
            delivery.updated_at = reference
            connection.last_used_at = reference
            correlation_id = delivery.correlation_id
            connection_id = connection.id
            target_id = connection.target_id
            attempts = delivery.attempts
            payload_snapshot = dict(delivery.payload or {})
            actor_user_id = connection.created_by
            db.commit()
    if early_outcome is not None:
        for enqueue_id, countdown in post_commit_enqueue:
            _safe_enqueue_delivery(enqueue_id, countdown=countdown)
        return early_outcome

    audit_events: list[tuple[str, str, dict[str, Any]]] = []
    retry_delay: float | None = None
    outcome = "done"
    dispatch_request_id: str | None = None
    token_plain: str | None = None
    ciphertext: str | None = None
    failure_summary: str | None = None
    try:
        with factory() as db:
            # Claim committed and released its locks; re-validate everything
            # under the processing transaction's locks. Lock order matches the
            # claim transaction (delivery then connection) so duplicate workers
            # cannot deadlock with each other. A concurrent project change,
            # disconnect or lease hand-off must cause zero outbound calls and
            # must not mutate the connection.
            delivery_row = (
                db.execute(
                    select(DispatchDelivery)
                    .where(DispatchDelivery.id == delivery_id)
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            if (
                delivery_row is None
                or delivery_row.state != DELIVERY_STATE_IN_FLIGHT
                or delivery_row.lease_token != lease_token
            ):
                return "skipped_lease_lost"
            connection = _load_connection_locked(db, connection_id)
            if connection is None:
                _retire_delivery(
                    db,
                    delivery_row,
                    reason="config_error",
                    summary="Connection no longer exists.",
                    now=reference,
                )
                db.commit()
                return "retired_config"
            retirement = _delivery_scope_retirement(payload_snapshot, connection)
            if retirement is None:
                retirement = _delivery_connection_retirement(connection)
            if retirement is not None:
                outcome, reason, summary = retirement
                _retire_delivery(
                    db,
                    delivery_row,
                    reason=reason,
                    summary=summary,
                    now=reference,
                )
                db.commit()
                return outcome
            token_plain, ciphertext = _secret_material(connection)
            from src.app.core.integrations.dispatch.audit_plugin import (
                begin_dispatch_request_context,
                end_dispatch_request_context,
            )
            from src.app.core.integrations.dispatch.client_factory import (
                build_client as default_build_client,
            )
            from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
            from src.app.core.integrations.dispatch.reconcile import (
                ReconcileEngine,
                ReconcileTrigger,
                WriteBudget,
            )
            from src.app.settings import settings as app_settings

            config = DispatchConnectionConfig.model_validate(dict(connection.config or {}))
            tasks, pointers, task_map, pointer_map = _load_dispatch_records(db, connection_id)
            tracks = _build_track_entries(
                db, connection=connection, config=config, pointers=pointers
            )

            day_start = reference.replace(hour=0, minute=0, second=0, microsecond=0)
            created_today = sum(
                1
                for row in task_map.values()
                if row.created_at is not None
                and (_as_utc(row.created_at) or reference) >= day_start
            )
            creation_budget = max(0, MAX_TASK_CREATIONS_PER_CONNECTION_PER_DAY - created_today)
            write_budget = WriteBudget(
                max_artist_writes=MAX_ARTIST_WRITES_PER_DELIVERY,
                max_subtask_writes=MAX_SUBTASK_WRITES_PER_DELIVERY,
                max_artist_creations=creation_budget,
            )

            delivery_row = db.get(DispatchDelivery, delivery_id)
            kind = delivery_row.kind if delivery_row is not None else "run"
            if kind == "manual_push":
                trigger = ReconcileTrigger.MANUAL_PUSH
                latest = _latest_run_for_connection(db, connection=connection, config=config)
                latest_status = latest.status if latest is not None else "completed"
                run_status = latest_status or "completed"
                latest_run_failed = latest is not None and latest.status == "failed"
            else:
                trigger = ReconcileTrigger.COMPLETED_RUN
                run_id = payload_snapshot.get("run_id")
                run_row = db.get(SyncRun, run_id) if isinstance(run_id, int) else None
                run_status = run_row.status if run_row is not None else "completed"
                latest_run_failed = False

            request_id = f"{_DELIVERY_REQUEST_ID_PREFIX}{correlation_id}"
            trace_candidate = traceparent or payload_snapshot.get("traceparent")
            ctx_token, req_state = begin_dispatch_request_context(request_id, trace_candidate)
            try:
                client_builder = build_client or default_build_client
                client = client_builder(connection, async_=False)
                try:
                    engine = ReconcileEngine(
                        client,
                        config=config,
                        connection_id=connection_id,
                        target_id=target_id,
                        app_url=app_settings.app_url,
                        target_display=_target_display_name(target_id),
                        project_connection_count=_project_connection_count(db, config.project_id),
                        clock=lambda: reference,
                        cooldown_days=7,
                    )
                    report = engine.reconcile(
                        tracks=tracks,
                        tasks=tasks,
                        pointers=pointers,
                        trigger=trigger,
                        run_status=run_status,
                        latest_run_failed=latest_run_failed,
                        connection_active=True,
                        write_budget=write_budget,
                    )
                finally:
                    try:
                        client.close()
                    except Exception:
                        logger.debug("Failed to close Dispatch delivery client", exc_info=True)
                dispatch_request_id = req_state.last_echoed_request_id
            finally:
                end_dispatch_request_context(ctx_token)

            _persist_dispatch_records(
                db,
                tasks=tasks,
                pointers=pointers,
                task_map=task_map,
                pointer_map=pointer_map,
                correlation_id=correlation_id,
                now=reference,
            )

            transient_issue = next(
                (issue for issue in (report.issues or []) if issue in _TRANSIENT_DEFERRED_ISSUES),
                None,
            )
            raw_failure_code: str | None = None
            raw_failure_message: str | None = None
            raw_status: int | None = None
            raw_retry_after: float | None = None
            if report.connection_error_code:
                raw_failure_code = report.connection_error_code
                raw_failure_message = report.connection_error_message
                raw_status = report.connection_error_status
                raw_retry_after = report.connection_error_retry_after
            elif transient_issue is not None:
                raw_failure_code = transient_issue
                raw_failure_message = f"Reconcile deferred: {transient_issue}"
            elif report.skipped_reason and report.skipped_reason != "run_not_completed":
                raw_failure_code = report.skipped_reason
                raw_failure_message = f"Reconcile skipped: {report.skipped_reason}"

            delivery_row = db.get(DispatchDelivery, delivery_id)
            if report.skipped_reason == "run_not_completed":
                if delivery_row is not None and delivery_row.lease_token == lease_token:
                    delivery_row.state = DELIVERY_STATE_DONE
                    delivery_row.next_attempt_at = None
                    delivery_row.lease_token = None
                    delivery_row.lease_expires_at = None
                    delivery_row.last_error_code = None
                    delivery_row.last_error_summary = None
                    delivery_row.updated_at = reference
                    delivery_row.payload = _updated_payload(
                        delivery_row.payload or {},
                        report,
                        dispatch_request_id=dispatch_request_id,
                        token_plain=token_plain,
                        ciphertext=ciphertext,
                    )
                connection.state = (
                    CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
                )
                connection.last_used_at = reference
                if prior_connection_state in ("circuit_open", "half_open"):
                    post_commit_enqueue.extend(
                        _requeue_due_pending_siblings(
                            db, connection_id, delivery_id, reference=reference
                        )
                    )
                db.commit()
                outcome = "done_skipped"
                counts = _counts_dict(report)
                audit_events = [
                    (
                        "integration.dispatch.reconcile_completed",
                        f"Dispatch reconcile skipped for '{target_id}': run not completed",
                        {
                            "connection_id": connection_id,
                            "target_id": target_id,
                            "correlation_id": correlation_id,
                            "delivery_id": delivery_id,
                            "skipped_reason": report.skipped_reason,
                            "counts": counts,
                            **counts,
                        },
                    )
                ]
            elif raw_failure_code is None:
                # Success: persisted pointer/version/hash state above.
                if delivery_row is not None and delivery_row.lease_token == lease_token:
                    delivery_row.state = DELIVERY_STATE_DONE
                    delivery_row.next_attempt_at = None
                    delivery_row.lease_token = None
                    delivery_row.lease_expires_at = None
                    delivery_row.last_error_code = None
                    delivery_row.last_error_summary = None
                    delivery_row.updated_at = reference
                    delivery_row.payload = _updated_payload(
                        delivery_row.payload or {},
                        report,
                        dispatch_request_id=dispatch_request_id,
                        token_plain=token_plain,
                        ciphertext=ciphertext,
                    )
                connection.state = (
                    CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
                )
                connection.last_used_at = reference
                connection.last_success_at = reference
                connection.last_error_code = None
                connection.last_error_summary = None
                if prior_connection_state in ("circuit_open", "half_open"):
                    post_commit_enqueue.extend(
                        _requeue_due_pending_siblings(
                            db, connection_id, delivery_id, reference=reference
                        )
                    )
                db.commit()
                outcome = "done"
                counts = _counts_dict(report)
                details: dict[str, Any] = {
                    "connection_id": connection_id,
                    "target_id": target_id,
                    "correlation_id": correlation_id,
                    "delivery_id": delivery_id,
                    "counts": counts,
                    "skipped": _skipped_dict(report),
                    **counts,
                }
                if dispatch_request_id:
                    details["dispatch_request_id"] = dispatch_request_id
                audit_events = _audit_transition_events(
                    report,
                    connection_id=connection_id,
                    target_id=target_id,
                    correlation_id=correlation_id,
                    delivery_id=delivery_id,
                )
                audit_events.append(
                    (
                        "integration.dispatch.reconcile_completed",
                        f"Dispatch reconcile completed for '{target_id}'",
                        details,
                    )
                )
            else:
                error_code, failure_kind, retry_after = _classify_failure(
                    code=raw_failure_code,
                    status=raw_status,
                    message=raw_failure_message,
                    retry_after=raw_retry_after,
                    token_plain=token_plain,
                    ciphertext=ciphertext,
                )
                failure_summary = _failure_summary(
                    error_code=error_code,
                    kind=failure_kind,
                    status=raw_status,
                    message=raw_failure_message,
                    token_plain=token_plain,
                    ciphertext=ciphertext,
                )
                permanent = failure_kind in ("permanent", "credential_rejected", "config_error")
                if permanent or attempts >= MAX_DELIVERY_ATTEMPTS:
                    if delivery_row is not None and delivery_row.lease_token == lease_token:
                        delivery_row.state = DELIVERY_STATE_DEAD
                        delivery_row.next_attempt_at = None
                        delivery_row.lease_token = None
                        delivery_row.lease_expires_at = None
                        delivery_row.last_error_code = error_code
                        delivery_row.last_error_summary = failure_summary
                        delivery_row.updated_at = reference
                        delivery_row.payload = _updated_payload(
                            delivery_row.payload or {},
                            report,
                            dispatch_request_id=dispatch_request_id,
                            token_plain=token_plain,
                            ciphertext=ciphertext,
                        )
                    outcome = "dead"
                    retry_delay = None
                else:
                    if retry_after is not None:
                        delay = float(retry_after)
                    else:
                        delay = backoff_delay_seconds(attempts)
                    next_at = reference + timedelta(seconds=delay)
                    if delivery_row is not None and delivery_row.lease_token == lease_token:
                        delivery_row.state = DELIVERY_STATE_PENDING
                        delivery_row.next_attempt_at = next_at
                        delivery_row.lease_token = None
                        delivery_row.lease_expires_at = None
                        delivery_row.last_error_code = error_code
                        delivery_row.last_error_summary = failure_summary
                        delivery_row.updated_at = reference
                        delivery_row.payload = _updated_payload(
                            delivery_row.payload or {},
                            report,
                            dispatch_request_id=dispatch_request_id,
                            token_plain=token_plain,
                            ciphertext=ciphertext,
                        )
                    outcome = "retry"
                    retry_delay = delay
                connection.last_used_at = reference
                connection.last_error_code = error_code
                connection.last_error_summary = failure_summary
                connection_was_circuit = prior_connection_state in (
                    "circuit_open",
                    "half_open",
                )
                if error_code == "credential_rejected":
                    connection.state = "circuit_open"
                elif error_code in _CIRCUIT_FAILURE_CODES:
                    db.flush()
                    failures = _failure_count_since_success(db, connection)
                    if (
                        prior_connection_state == "half_open"
                        or failures >= CIRCUIT_FAILURE_THRESHOLD
                    ):
                        connection.state = "circuit_open"
                    elif connection.state in ("circuit_open", "half_open"):
                        connection.state = CONNECTION_STATE_OK
                elif connection.state in ("circuit_open", "half_open"):
                    connection.state = CONNECTION_STATE_OK
                if connection.state == "circuit_open" and error_code != "credential_rejected":
                    # A retry already scheduled after open_until keeps its
                    # original delay/countdown so the enqueued task matches
                    # the persisted next_attempt_at exactly.
                    retry_delay, deferred = _open_circuit_and_defer_siblings(
                        db,
                        connection,
                        delivery_id=delivery_id,
                        delivery_row=delivery_row,
                        reference=reference,
                        current_delay=retry_delay,
                    )
                    post_commit_enqueue.extend(deferred)
                elif connection_was_circuit and connection.state != "circuit_open":
                    # The probe failed with a permanent non-circuit error (or
                    # otherwise closed the circuit): release due siblings.
                    post_commit_enqueue.extend(
                        _requeue_due_pending_siblings(
                            db, connection_id, delivery_id, reference=reference
                        )
                    )
                db.commit()
                counts = _counts_dict(report)
                details = {
                    "connection_id": connection_id,
                    "target_id": target_id,
                    "correlation_id": correlation_id,
                    "delivery_id": delivery_id,
                    "error_code": error_code,
                    "summary": failure_summary,
                    "counts": counts,
                    **counts,
                }
                if raw_status is not None:
                    details["status"] = raw_status
                if dispatch_request_id:
                    details["dispatch_request_id"] = dispatch_request_id
                audit_events = _audit_transition_events(
                    report,
                    connection_id=connection_id,
                    target_id=target_id,
                    correlation_id=correlation_id,
                    delivery_id=delivery_id,
                )
                audit_events.append(
                    (
                        "integration.dispatch.reconcile_failed",
                        f"Dispatch reconcile failed for '{target_id}': {error_code}",
                        details,
                    )
                )
    except Exception as exc:
        logger.warning("Dispatch delivery %s failed unexpectedly", delivery_id, exc_info=True)
        outcome = "error"
        failure_error_code = "internal_error"
        failure_summary = _bounded_summary(
            f"{type(exc).__name__}: {exc}",
            token_plain=token_plain,
            ciphertext=ciphertext,
        )
        with factory() as db:
            delivery_row = (
                db.execute(
                    select(DispatchDelivery)
                    .where(DispatchDelivery.id == delivery_id)
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            connection = _load_connection_locked(db, connection_id)
            lease_owned = delivery_row is not None and delivery_row.lease_token == lease_token
            if lease_owned:
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    delivery_row.state = DELIVERY_STATE_DEAD
                    delivery_row.next_attempt_at = None
                    outcome = "dead"
                    retry_delay = None
                else:
                    delay = backoff_delay_seconds(max(1, attempts))
                    delivery_row.state = DELIVERY_STATE_PENDING
                    delivery_row.next_attempt_at = reference + timedelta(seconds=delay)
                    outcome = "retry"
                    retry_delay = delay
                delivery_row.lease_token = None
                delivery_row.lease_expires_at = None
                delivery_row.last_error_code = failure_error_code
                delivery_row.last_error_summary = failure_summary
                delivery_row.updated_at = reference
            if connection is not None and _connection_still_accepts_delivery(
                connection, payload_snapshot
            ):
                connection.last_used_at = reference
                connection.last_error_code = failure_error_code
                connection.last_error_summary = failure_summary
                if prior_connection_state == "half_open" or connection.state == "half_open":
                    retry_delay, deferred = _open_circuit_and_defer_siblings(
                        db,
                        connection,
                        delivery_id=delivery_id,
                        delivery_row=delivery_row if lease_owned else None,
                        reference=reference,
                        current_delay=retry_delay,
                    )
                    post_commit_enqueue.extend(deferred)
            db.commit()
        audit_events = [
            (
                "integration.dispatch.reconcile_failed",
                f"Dispatch reconcile failed for '{target_id}': internal_error",
                {
                    "connection_id": connection_id,
                    "target_id": target_id,
                    "correlation_id": correlation_id,
                    "delivery_id": delivery_id,
                    "error_code": failure_error_code,
                    "summary": failure_summary,
                },
            )
        ]

    _log_audit_events(audit_events, actor_user_id=actor_user_id)
    if retry_delay is not None:
        _safe_enqueue_delivery(delivery_id, countdown=retry_delay)
    for enqueue_id, countdown in post_commit_enqueue:
        _safe_enqueue_delivery(enqueue_id, countdown=countdown)
    return outcome


def sweep_dispatch_deliveries(
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    limit: int = 100,
    traceparent: str | None = None,
) -> dict[str, Any]:
    """Daily sweep: recover stale leases, then process due pending deliveries."""
    reference = _as_utc(now) or datetime.now(UTC)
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
            expires = _as_utc(delivery.lease_expires_at)
            updated = _as_utc(delivery.updated_at)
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
            next_attempt = _as_utc(delivery.next_attempt_at)
            if next_attempt is not None and next_attempt > reference:
                continue
            due_ids.append(delivery.id)
            if len(due_ids) >= limit:
                break

    outcomes: dict[str, int] = {}
    for delivery_id in due_ids:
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

    reference = _as_utc(now) or datetime.now(UTC)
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
