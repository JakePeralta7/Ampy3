"""Integration connection CRUD and secret-free projection.

This module owns connection persistence and the API-facing views for the
optional Dispatch integration. It was split out of
``app.services.integration_service``, which keeps the shared delivery
helpers and re-exports this module's surface through its public facade.

Mutable hooks (``datetime``, ``log_event``, ``_enqueue_delivery_async``) are
resolved through that facade at call time so existing monkeypatch seams keep
working.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import SecretStr, ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from app.core.integrations.base import (
    GLOBAL_TARGET_ID,
    GLOBAL_TARGET_NAME,
    Capability,
)
from app.core.integrations.registry import IntegrationRegistry
from app.models import (
    DispatchArtistTask,
    DispatchDelivery,
    DispatchTrackPointer,
    IntegrationConnection,
)
from app.services.crypto import DecryptionError, decrypt_token, encrypt_token
from app.services.integration_domain import (
    ArtistSelection,
    ConnectionUpdateCommand,
    ConnectionView,
    IntegrationMetadata,
    LastAddRunView,
    LastReconcileView,
    PushAccepted,
    RetryReset,
    TestResultView,
)
from app.services.integration_service import (
    _ABANDONABLE_TASK_STATES,
    _COUNT_FIELDS,
    _OPEN_DELIVERY_STATES,
    _RETIRED_DELIVERY_REASONS,
    _SKIPPED_FIELDS,
    CONNECTION_STATE_DISABLED,
    CONNECTION_STATE_DISCONNECTED,
    CONNECTION_STATE_OK,
    DELIVERY_STATE_DEAD,
    DELIVERY_STATE_IN_FLIGHT,
    DELIVERY_STATE_PENDING,
    _integration,
    _registered_targets,
    _target_name_for_connection,
)


def _svc() -> Any:
    """The ``integration_service`` facade holding the mutable hooks."""
    from app.services import integration_service

    return integration_service


def _now() -> datetime:
    return _svc().datetime.now(UTC)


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


def list_integrations() -> list[IntegrationMetadata]:
    """Registered integrations with display name, capabilities and field metadata."""
    payload: list[IntegrationMetadata] = []
    for integration in IntegrationRegistry.classes():
        payload.append(
            IntegrationMetadata(
                id=integration.integration_id,
                display_name=integration.display_name,
                capabilities=sorted(capability.value for capability in integration.capabilities),
                config_fields=integration.config_fields(),
                scope=getattr(integration, "scope", "target"),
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


async def _last_reconcile(session: AsyncSession, connection_id: int) -> LastReconcileView | None:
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
    return LastReconcileView(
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
) -> ConnectionView:
    """Project one connection (or its absence) without any secret material."""
    try:
        integration = _integration(integration_id)
    except NotFoundError:
        integration = None
    declared_sensitive = set(integration.sensitive_keys) if integration is not None else {"token"}
    field_keys = (
        {str(field.get("key")) for field in integration.config_fields()}
        if integration is not None
        else set()
    )
    empty_secrets_set = {key: False for key in sorted(declared_sensitive)}
    if connection is None:
        return ConnectionView(
            integration_id=integration_id,
            target_id=target_id,
            target_name=target_name,
            configured=False,
            enabled=False,
            auto_push=True,
            state="unconfigured",
            revision=0,
            config={},
            secrets_set=empty_secrets_set,
            token_set=False,
        )
    sensitive = declared_sensitive | {"token"}
    stored_config = {
        str(key): value
        for key, value in dict(connection.config or {}).items()
        if str(key) not in sensitive
    }
    config = stored_config
    stored_secrets = dict(connection.secrets or {})
    secrets_set = {key: bool(stored_secrets.get(key)) for key in sorted(declared_sensitive)}

    def projected(key: str, default: Any) -> Any:
        # Legacy typed projections only exist for integrations whose metadata
        # declares the field; generic integrations return None instead of
        # fabricating Dispatch defaults.
        if key not in field_keys:
            return None
        return config.get(key, default)

    return ConnectionView(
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
        secrets_set=secrets_set,
        token_set=secrets_set.get("token", False),
        include_ad_hoc=projected("include_ad_hoc", False),
        allow_private_network=projected("allow_private_network", False),
        allow_insecure_http=projected("allow_insecure_http", False),
        min_unique_tracks_per_artist=projected("min_unique_tracks_per_artist", 1),
        track_subtask_mode=projected("track_subtask_mode", "off"),
        subtask_after_runs=projected("subtask_after_runs", 2),
        max_track_subtasks=projected("max_track_subtasks", 20),
        history_retention_days=projected("history_retention_days", 365),
        created_by=connection.created_by,
        last_used_at=connection.last_used_at,
        last_success_at=connection.last_success_at,
        last_error_code=connection.last_error_code,
        last_error_summary=connection.last_error_summary,
        managed_task_counts=await _managed_task_counts(session, connection.id),
        last_reconcile=await _last_reconcile(session, connection.id),
        last_add_run=await _last_add_run_for(session, integration, connection.id),
    )


async def _last_add_run_for(
    session: AsyncSession, integration: type | None, connection_id: int
) -> LastAddRunView | None:
    if integration is None:
        return None
    if not any(
        getattr(capability, "value", capability) == Capability.PREVIEW_PUSH.value
        for capability in getattr(integration, "capabilities", ())
    ):
        return None
    from app.services import lidarr_service

    return await lidarr_service.last_add_run_for_connection(session, connection_id)


async def list_connections(session: AsyncSession, integration_id: str) -> list[ConnectionView]:
    """One secret-free row per sync target (or one global row), configured or not."""
    integration = _integration(integration_id)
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
    if getattr(integration, "scope", "target") == "global":
        return [
            await connection_to_out(
                session,
                by_target.get(GLOBAL_TARGET_ID),
                integration_id=integration_id,
                target_id=GLOBAL_TARGET_ID,
                target_name=GLOBAL_TARGET_NAME,
            )
        ]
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


def _stored_secret(connection: IntegrationConnection | None, key: str) -> str | None:
    ciphertext = ((connection.secrets or {}) if connection is not None else {}).get(key)
    if not ciphertext:
        return None
    try:
        return decrypt_token(ciphertext)
    except DecryptionError as exc:
        label = "Dispatch token" if key == "token" else key
        raise ValidationFailedError(
            f"The stored {label} cannot be decrypted (the secret key may have "
            f"rotated). Re-enter the {key} and save."
        ) from exc


def _stored_token(connection: IntegrationConnection | None) -> str | None:
    """Backward-compatible helper for the Dispatch token secret."""
    return _stored_secret(connection, "token")


def _has_saved_secrets(integration: Any, connection: IntegrationConnection) -> bool:
    """True when every declared sensitive key has a stored value."""
    sensitive_keys = set(integration.sensitive_keys)
    stored = connection.secrets or {}
    if not sensitive_keys:
        return True
    return all(bool(stored.get(key)) for key in sensitive_keys)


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
    now = _now()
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
    from app.services import lidarr_service

    await lidarr_service.retire_lidarr_rows(
        session,
        connection_id,
        reason=reason,
        summary="Connection disconnected or configuration changed; local Lidarr rows retired.",
        now=now,
    )


async def save_connection(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    body: ConnectionUpdateCommand,
    if_match: str | None,
    actor_user_id: str,
) -> ConnectionView:
    """Create or update one connection with all-or-nothing config validation.

    Optimistic concurrency: an existing row requires ``expected_revision`` (or
    ``If-Match``) and a stale value is a 409 ``settings_revision_conflict``.
    Secrets are kept/replaced/cleared inside ``config`` without ever being
    stored in plaintext.
    """
    integration = _integration(integration_id)
    target_name = _target_name_for_connection(integration, target_id)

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

    # Secret semantics (all declared sensitive keys): omitted/empty keeps,
    # non-empty replaces, null clears. Values are encrypted into ``secrets``
    # and never persisted in ``config``.
    existing_secrets = dict(connection.secrets or {}) if connection else {}
    new_secrets = dict(existing_secrets)
    cleared_secrets: set[str] = set()
    replaced_secrets: set[str] = set()
    effective_secrets: dict[str, str] = {}
    for key in sorted(sensitive_keys):
        if key in submitted:
            raw_secret = submitted[key]
            if raw_secret is None:
                if existing_secrets.get(key):
                    cleared_secrets.add(key)
                new_secrets.pop(key, None)
            elif _coerce_secret(raw_secret).strip():
                plaintext = _coerce_secret(raw_secret)
                new_secrets[key] = encrypt_token(plaintext) or ""
                replaced_secrets.add(key)
                effective_secrets[key] = plaintext
            else:
                stored = _stored_secret(connection, key)
                if stored is not None:
                    effective_secrets[key] = stored
        else:
            stored = _stored_secret(connection, key)
            if stored is not None:
                effective_secrets[key] = stored
    for key, plaintext in effective_secrets.items():
        candidate[key] = plaintext

    try:
        validated = integration.config_model.model_validate(candidate)
    except ValidationError as exc:
        raise _validation_error(exc) from exc

    validated_values = validated.model_dump(mode="json", exclude=sensitive_keys)
    enabled = body.enabled if body.enabled is not None else bool(connection and connection.enabled)
    missing_secret = next((key for key in sorted(sensitive_keys) if not new_secrets.get(key)), None)
    if enabled and missing_secret is not None:
        raise ValidationFailedError(
            f"A {integration.display_name} {missing_secret} is required to enable this connection.",
            details={missing_secret: "Required to enable the connection"},
        )

    previous_project = (connection.config or {}).get("project_id") if connection else None
    project_changed = (
        connection is not None
        and previous_project is not None
        and "project_id" in validated_values
        and validated_values["project_id"] != previous_project
    )
    if project_changed and not body.confirm_abandon:
        raise _project_change_conflict()

    credentials_replaced = bool(replaced_secrets)
    credentials_cleared = bool(cleared_secrets)
    previous_state = connection.state if connection is not None else None
    previous_enabled = bool(connection.enabled) if connection is not None else False
    previous_base_url = (connection.config or {}).get("base_url") if connection else None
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
    connection.config = validated_values
    connection.secrets = new_secrets
    if body.enabled is not None:
        connection.enabled = body.enabled
    if body.auto_push is not None:
        connection.auto_push = body.auto_push
    enabled_transition = bool(connection.enabled) != previous_enabled
    # Preserve an active delivery circuit for unrelated saves (even when the
    # UI resends the unchanged enabled flag). Credential replacement/clearing
    # and a real disabled->enabled transition reset it.
    if previous_state is None or credentials_replaced or credentials_cleared or enabled_transition:
        connection.state = CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
    elif previous_state in ("circuit_open", "half_open"):
        connection.state = previous_state
    else:
        connection.state = CONNECTION_STATE_OK if connection.enabled else CONNECTION_STATE_DISABLED
    if (
        credentials_replaced
        or credentials_cleared
        or (enabled_transition and bool(connection.enabled))
    ) and connection.last_error_code == "credential_rejected":
        connection.last_error_code = None
        connection.last_error_summary = None
    reenqueue_ids: list[int] = []
    lidarr_reenqueue_ids: list[int] = []
    base_url_changed = (
        connection is not None
        and previous_base_url is not None
        and "base_url" in validated_values
        and validated_values["base_url"] != previous_base_url
    )
    if project_changed:
        await session.flush()
        await _abandon_managed_rows(
            session, connection.id, reason="project_changed", include_dead=True
        )
    elif base_url_changed:
        from app.services import lidarr_service

        await session.flush()
        await lidarr_service.reset_lidarr_server_history(
            session,
            connection.id,
            reason="server_changed",
            summary="Lidarr server URL changed; local add history was reset and open runs retired.",
            now=_now(),
        )
    if connection is not None and (
        credentials_replaced or (enabled_transition and bool(connection.enabled))
    ):
        from app.services import lidarr_service

        rearmed_run_ids = await lidarr_service.rearm_credential_failed_runs(session, connection.id)
        if connection.enabled:
            pending_run_ids = await lidarr_service.pending_lidarr_run_ids(session, connection.id)
            lidarr_reenqueue_ids = sorted(set(rearmed_run_ids) | set(pending_run_ids))
    if credentials_replaced and connection.enabled:
        # Updating a credential restores operation: reset dead credential rows
        # and re-arm any pending deliveries that were blocked by the circuit.
        now = _now()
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
        await _svc()._enqueue_delivery_async(delivery_id)
    if lidarr_reenqueue_ids:
        from app.services import lidarr_service

        for run_id in lidarr_reenqueue_ids:
            await lidarr_service._enqueue_lidarr_run_async(run_id)

    await _svc().log_event(
        f"integration.{integration_id}.saved",
        f"{integration.display_name} connection for '{target_id}' saved",
        resource_type="integration_connection",
        resource_id=str(connection.id),
        details={
            "integration_id": integration_id,
            "target_id": target_id,
            "project_id": validated_values.get("project_id"),
            "enabled": connection.enabled,
            "revision": connection.revision,
        },
        actor_user_id=actor_user_id,
    )
    for cleared_key in sorted(cleared_secrets):
        if cleared_key == "token":
            await _svc().log_event(
                f"integration.{integration_id}.token_cleared",
                f"{integration.display_name} token cleared for '{target_id}'",
                resource_type="integration_connection",
                resource_id=str(connection.id),
                details={"integration_id": integration_id, "target_id": target_id},
                actor_user_id=actor_user_id,
            )
        else:
            await _svc().log_event(
                f"integration.{integration_id}.secret_cleared",
                f"{integration.display_name} {cleared_key} cleared for '{target_id}'",
                resource_type="integration_connection",
                resource_id=str(connection.id),
                details={
                    "integration_id": integration_id,
                    "target_id": target_id,
                    "secret_key": cleared_key,
                },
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
    integration = _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    cleared_secret_keys = sorted(key for key, value in (connection.secrets or {}).items() if value)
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

    for cleared_key in cleared_secret_keys:
        if cleared_key == "token":
            await _svc().log_event(
                f"integration.{integration_id}.token_cleared",
                f"{integration.display_name} token cleared for '{target_id}'",
                resource_type="integration_connection",
                resource_id=str(connection.id),
                details={"integration_id": integration_id, "target_id": target_id},
                actor_user_id=actor_user_id,
            )
        else:
            await _svc().log_event(
                f"integration.{integration_id}.secret_cleared",
                f"{integration.display_name} {cleared_key} cleared for '{target_id}'",
                resource_type="integration_connection",
                resource_id=str(connection.id),
                details={
                    "integration_id": integration_id,
                    "target_id": target_id,
                    "secret_key": cleared_key,
                },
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
) -> TestResultView:
    """Probe Dispatch with draft values merged over stored ones; persist nothing."""
    integration = _integration(integration_id)
    _target_name_for_connection(integration, target_id)
    connection = await _connection(session, integration_id, target_id)

    sensitive_keys = set(integration.sensitive_keys)
    # Secrets: a non-empty draft value wins; omitted/empty/null falls back to
    # the stored value for that declared sensitive key. Nothing is written back.
    merged: dict[str, Any] = dict(connection.config or {}) if connection else {}
    for key, value in draft.items():
        if key in sensitive_keys:
            continue
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    for key in sorted(sensitive_keys):
        draft_secret = draft.get(key)
        if draft_secret is not None and _coerce_secret(draft_secret).strip():
            merged[key] = _coerce_secret(draft_secret)
            continue
        try:
            stored = _stored_secret(connection, key)
        except ValidationFailedError as exc:
            # Not a malformed draft: report the unreadable stored credential as
            # a normal failed test so the UI can prompt for a re-entered value.
            return TestResultView(
                ok=False,
                error_code="token_unreadable" if key == "token" else f"{key}_unreadable",
                error_message=exc.message,
            )
        if stored is not None:
            merged[key] = stored

    try:
        validated = integration.validate_test_draft(merged)
    except ValidationError as exc:
        raise _validation_error(exc) from exc

    from app.services.trusted_cas import refresh_tls_context

    await refresh_tls_context(session)
    result = await integration.test_connection(validated)
    response = TestResultView(
        ok=bool(result.get("ok")),
        project_id=result.get("project_id"),
        project_name=result.get("project_name"),
        resolve_status=result.get("resolve_status"),
        statuses=list(result.get("statuses") or []),
        error_code=result.get("error_code"),
        error_message=result.get("error_message"),
        server_version=result.get("server_version"),
        instance_name=result.get("instance_name"),
        root_folders=list(result.get("root_folders") or []),
        quality_profiles=list(result.get("quality_profiles") or []),
        metadata_profiles=list(result.get("metadata_profiles") or []),
    )
    test_event = getattr(integration, "test_event", "tested")
    await _svc().log_event(
        f"integration.{integration_id}.{test_event}",
        f"{integration.display_name} connection test for '{target_id}' completed",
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
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    selection: list[ArtistSelection] | None = None,
    actor_user_id: str | None = None,
) -> PushAccepted:
    """Accept one manual push: Dispatch reconcile or Lidarr artist-add run.

    Dispatch keeps the per-connection-minute dedupe and ignores no body; a
    Lidarr connection routes the approved artist selection to its durable,
    capped add-run outbox.
    """
    integration = _integration(integration_id)
    if any(
        getattr(capability, "value", capability) == Capability.PREVIEW_PUSH.value
        for capability in integration.capabilities
    ):
        from app.services import lidarr_service

        return await lidarr_service.push_lidarr_selection(
            session,
            integration_id=integration_id,
            target_id=target_id,
            selection=selection or [],
            actor_user_id=actor_user_id,
        )
    if selection:
        raise ValidationFailedError(
            f"Integration '{integration_id}' does not support artist selection.",
            details={"selection": "Artist selection is not supported by this integration"},
        )
    _target_name_for_connection(integration, target_id)
    connection = await _require_connection(session, integration_id, target_id)
    if not connection.enabled or not _has_saved_secrets(integration, connection):
        credential_word = "token" if set(integration.sensitive_keys) == {"token"} else "credentials"
        raise ConflictError(
            f"The connection must be enabled with a saved {credential_word} before pushing.",
            details={"code": "connection_not_configured"},
        )

    minute = int(_now().timestamp() // 60)
    dedupe_key = f"manual:{connection.id}:{minute}"
    existing = (
        await session.execute(
            select(DispatchDelivery).where(DispatchDelivery.dedupe_key == dedupe_key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return PushAccepted(delivery_id=existing.id, correlation_id=existing.correlation_id)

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
        return PushAccepted(delivery_id=existing.id, correlation_id=existing.correlation_id)
    await session.refresh(delivery)
    await _svc()._enqueue_delivery_async(delivery.id)
    return PushAccepted(delivery_id=delivery.id, correlation_id=delivery.correlation_id)


async def retry_connection(
    session: AsyncSession, *, integration_id: str, target_id: str
) -> RetryReset:
    """Reset dead deliveries to pending after an operator fix.

    Only deliveries that failed on their own are reset. Rows retired because
    the connection was disconnected or its project abandoned (terminal
    ``last_error_code``) stay dead, rows whose payload targets a different
    project/connection scope stay dead, and a disabled or token-less
    connection cannot be retried at all.
    """
    integration = _integration(integration_id)
    connection = await _require_connection(session, integration_id, target_id)
    if not connection.enabled or not _has_saved_secrets(integration, connection):
        credential_word = "token" if set(integration.sensitive_keys) == {"token"} else "credentials"
        raise ConflictError(
            f"The connection must be enabled with a saved {credential_word} before retrying.",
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
    now = _now()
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
        await _svc()._enqueue_delivery_async(delivery_id)
    return RetryReset(reset=len(reset_ids))


async def list_managed_tasks(
    session: AsyncSession,
    *,
    integration_id: str,
    target_id: str,
    state: str | None = None,
) -> list[DispatchArtistTask]:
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
    return list((await session.execute(stmt)).scalars().all())
