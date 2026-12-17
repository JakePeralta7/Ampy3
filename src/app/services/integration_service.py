"""Integration connection persistence and Dispatch settings operations.

This module owns the only write path for
``integration_connection.secrets``: every declared sensitive value is
encrypted with the application master key before it reaches the database and
undeclared secret keys are rejected. API responses are projected through the
secret-free schemas in :mod:`src.app.schemas.integrations`; token plaintext and
ciphertext never leave this module.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import SecretStr, ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
from src.app.services.audit import log_event
from src.app.services.crypto import DecryptionError, decrypt_token, encrypt_token

logger = logging.getLogger(__name__)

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


async def _last_reconcile(
    session: AsyncSession, connection_id: int
) -> IntegrationLastReconcile | None:
    # Delivery summary only: payloads are ids-only, so reconcile counts land
    # with Task 9's delivery processing.
    stmt = (
        select(DispatchDelivery)
        .where(DispatchDelivery.connection_id == connection_id)
        .order_by(DispatchDelivery.id.desc())
        .limit(1)
    )
    delivery = (await session.execute(stmt)).scalar_one_or_none()
    if delivery is None:
        return None
    return IntegrationLastReconcile(
        delivery_id=delivery.id,
        kind=delivery.kind,
        state=delivery.state,
        attempts=delivery.attempts,
        error_code=delivery.last_error_code,
        created_at=delivery.created_at,
        updated_at=delivery.updated_at,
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
        )
    config = dict(connection.config or {})
    return IntegrationConnectionOut(
        integration_id=connection.integration_id,
        target_id=connection.target_id,
        target_name=target_name,
        configured=True,
        enabled=connection.enabled,
        auto_push=connection.auto_push,
        state=connection.state,
        revision=connection.revision,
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
    """Map a pydantic rejection to a 422 that never echoes submitted values."""
    issues = [
        {
            "loc": [str(part) for part in error.get("loc", ())],
            "msg": str(error.get("msg", "Invalid value")),
        }
        for error in exc.errors()
    ]
    summary = "; ".join(f"{'.'.join(issue['loc']) or 'config'}: {issue['msg']}" for issue in issues)
    return ValidationFailedError(f"Invalid integration configuration: {summary}", details=issues)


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


async def _abandon_managed_rows(session: AsyncSession, connection_id: int, *, reason: str) -> None:
    """Stop managing a connection's tasks/pointers and retire open deliveries.

    Dispatch itself is never touched: only Ampy3's local bookkeeping changes,
    so the remote tasks remain exactly as the operator sees them.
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
            DispatchTrackPointer.state != "abandoned",
        )
        .values(state="abandoned", updated_at=now)
    )
    await session.execute(
        update(DispatchDelivery)
        .where(
            DispatchDelivery.connection_id == connection_id,
            DispatchDelivery.state.in_(_OPEN_DELIVERY_STATES),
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
    effective_token: str | None = None
    if "token" in submitted:
        raw_token = submitted["token"]
        if raw_token is None:
            token_cleared = bool(existing_secrets.get("token"))
            new_secrets.pop("token", None)
        elif _coerce_secret(raw_token).strip():
            effective_token = _coerce_secret(raw_token)
            new_secrets["token"] = encrypt_token(effective_token) or ""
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
            details=[{"loc": ["token"], "msg": "Required to enable the connection"}],
        )

    previous_project = (connection.config or {}).get("project_id") if connection else None
    project_changed = (
        connection is not None
        and previous_project is not None
        and validated.project_id != previous_project
    )
    if project_changed and not body.confirm_abandon:
        raise _project_change_conflict()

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
    connection.state = CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
    if project_changed:
        await session.flush()
        await _abandon_managed_rows(session, connection.id, reason="project_changed")
    try:
        await session.commit()
    except IntegrityError:
        # Two operators created the same (integration, target) row at once:
        # the unique constraint is the tiebreaker, report it as a conflict.
        await session.rollback()
        raise _revision_conflict() from None
    await session.refresh(connection)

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
    return IntegrationPushResponse(delivery_id=delivery.id, correlation_id=delivery.correlation_id)


async def retry_connection(
    session: AsyncSession, *, integration_id: str, target_id: str
) -> IntegrationRetryResponse:
    """Reset dead deliveries to pending after an operator fix.

    Only deliveries that failed on their own are reset. Rows retired because
    the connection was disconnected or its project abandoned (terminal
    ``last_error_code``) stay dead, and a disabled or token-less connection
    cannot be retried at all -- otherwise Task 9's worker would act on
    deliveries aimed at a retired project.

    The actual re-processing is Task 9's delivery worker; this restores the
    durable state so the next sweep picks the rows up.
    """
    _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    if not connection.enabled or not (connection.secrets or {}).get("token"):
        raise ConflictError(
            "The connection must be enabled with a saved token before retrying.",
            details={"code": "connection_not_configured"},
        )
    result = await session.execute(
        update(DispatchDelivery)
        .where(
            DispatchDelivery.connection_id == connection.id,
            DispatchDelivery.state == DELIVERY_STATE_DEAD,
            # NULL is "failed on its own"; only explicit retirement reasons
            # are excluded (NOT IN is NULL-unsafe without the OR).
            or_(
                DispatchDelivery.last_error_code.is_(None),
                DispatchDelivery.last_error_code.not_in(_RETIRED_DELIVERY_REASONS),
            ),
        )
        .values(
            state=DELIVERY_STATE_PENDING,
            attempts=0,
            next_attempt_at=None,
            lease_token=None,
            lease_expires_at=None,
            updated_at=datetime.now(UTC),
        )
    )
    await session.commit()
    return IntegrationRetryResponse(reset=result.rowcount or 0)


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
