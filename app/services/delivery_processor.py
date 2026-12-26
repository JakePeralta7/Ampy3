"""Durable Dispatch delivery processing.

This module owns the claim/execute/finalize lifecycle of one delivery row:

* ``DeliveryProcessor.claim`` locks the delivery and connection, applies
  the retirement/attempt/circuit guards and leases the row.
* ``DeliveryProcessor.guard_circuit`` is the connection circuit gate used
  by the claim (half-open probe, open-circuit deferral, credential lockout).
* ``DeliveryProcessor.execute`` re-validates the lease under a second
  transaction, runs the Dispatch reconcile and persists its records.
* ``DeliveryProcessor.finalize`` writes the terminal/retry state, circuit
  transitions and audit events for the reconcile outcome.
* ``DeliveryProcessor.schedule_retry`` publishes the post-commit Celery
  enqueues (retry, sibling requeue/deferral).

``process_delivery`` remains the module-level compatibility entry point used by
the worker task; ``integration_service`` re-exports it through its facade.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.core.time import ensure_utc
from app.models import DispatchDelivery, IntegrationConnection, SyncRun
from app.services.integration_service import (
    _CIRCUIT_FAILURE_CODES,
    _DELIVERY_REQUEST_ID_PREFIX,
    _TRANSIENT_DEFERRED_ISSUES,
    CIRCUIT_OPEN_DURATION,
    CIRCUIT_PROBE_SKIP_RETRY_SECONDS,
    CONNECTION_STATE_DISABLED,
    CONNECTION_STATE_OK,
    DELIVERY_STATE_DEAD,
    DELIVERY_STATE_DONE,
    DELIVERY_STATE_IN_FLIGHT,
    DELIVERY_STATE_PENDING,
    LEASE_DURATION,
    MAX_ARTIST_WRITES_PER_DELIVERY,
    MAX_DELIVERY_ATTEMPTS,
    MAX_SUBTASK_WRITES_PER_DELIVERY,
    MAX_TASK_CREATIONS_PER_CONNECTION_PER_DAY,
    _audit_transition_events,
    _build_track_entries,
    _classify_failure,
    _connection_still_accepts_delivery,
    _counts_dict,
    _delivery_connection_retirement,
    _delivery_scope_retirement,
    _failure_count_since_success,
    _failure_summary,
    _latest_run_for_connection,
    _open_circuit_and_defer_siblings,
    _persist_dispatch_records,
    _project_connection_count,
    _requeue_due_pending_siblings,
    _retire_delivery,
    _secret_material,
    _skipped_dict,
    _target_display_name,
    _updated_payload,
)

logger = logging.getLogger(__name__)


def _svc() -> Any:
    """The ``integration_service`` facade.

    Mutable hooks (``datetime``, ``log_event_sync``, ``_enqueue_delivery``,
    ``_load_connection_locked``, ``_sync_session_factory``, ``build_client``)
    stay on the facade so tests and operators can patch them; resolving the
    module at call time keeps those patches effective after the split.
    """
    from app.services import integration_service

    return integration_service


@dataclass
class DeliveryClaim:
    """State shared by the claim/execute/finalize phases of one delivery."""

    delivery_id: int
    reference: datetime
    lease_token: str | None = None
    correlation_id: str = ""
    connection_id: int = 0
    target_id: str = ""
    attempts: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    prior_connection_state: str = CONNECTION_STATE_OK
    actor_user_id: str | None = None
    post_commit: list[tuple[int, float | None]] = field(default_factory=list)
    early_outcome: str | None = None


@dataclass
class DeliveryResult:
    """Outcome of one processed delivery plus its post-commit side effects."""

    delivery_id: int
    outcome: str = "done"
    retry_delay: float | None = None
    post_commit: list[tuple[int, float | None]] = field(default_factory=list)
    audit_events: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    actor_user_id: str | None = None


class DeliveryProcessor:
    """Claims and processes durable Dispatch deliveries.

    Collaborators are injected so the retry/circuit state machine can be
    unit-tested with fakes: ``clock`` returns the processing reference time,
    ``session_factory`` is the sync SQLAlchemy session factory and
    ``enqueue(delivery_id, countdown)`` publishes a Celery reconcile task.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        session_factory: Any = None,
        enqueue: Callable[..., bool] | None = None,
    ) -> None:
        self._clock = clock
        self._session_factory = session_factory
        self._enqueue = enqueue

    # ── Collaborators ───────────────────────────────────────────

    def reference_time(self) -> datetime:
        raw = self._clock() if self._clock is not None else None
        if raw is None:
            raw = _svc().datetime.now(UTC)
        return ensure_utc(raw) or _svc().datetime.now(UTC)

    def _session(self) -> Any:
        return _svc()._sync_session_factory(self._session_factory)()

    def _enqueue_one(self, delivery_id: int, *, countdown: float | None = None) -> bool:
        if self._enqueue is not None:
            return bool(self._enqueue(delivery_id, countdown=countdown))
        return bool(_svc()._safe_enqueue_delivery(delivery_id, countdown=countdown))

    # ── Orchestration ──────────────────────────────────────────

    def process(self, delivery_id: int, *, traceparent: str | None = None) -> str:
        """Claim, execute and finalize one delivery; returns a short outcome."""
        claim = self.claim(delivery_id, self.reference_time())
        if claim.early_outcome is not None:
            self.schedule_retry(
                DeliveryResult(
                    delivery_id=delivery_id,
                    outcome=claim.early_outcome,
                    post_commit=claim.post_commit,
                )
            )
            return claim.early_outcome
        result = self.execute(claim, traceparent=traceparent)
        self.schedule_retry(result)
        return result.outcome

    # ── Claim phase ────────────────────────────────────────────

    def claim(self, delivery_id: int, reference: datetime) -> DeliveryClaim:
        """Lock, validate, gate and lease one delivery row (first transaction)."""
        claim = DeliveryClaim(delivery_id=delivery_id, reference=reference)
        with self._session() as db:
            delivery = (
                db.execute(
                    select(DispatchDelivery)
                    .where(DispatchDelivery.id == delivery_id)
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            if delivery is None:
                claim.early_outcome = "missing"
                return claim
            connection = _svc()._load_connection_locked(db, delivery.connection_id)
            if connection is None:
                _retire_delivery(
                    db,
                    delivery,
                    reason="config_error",
                    summary="Connection no longer exists.",
                    now=reference,
                )
                db.commit()
                claim.early_outcome = "retired_config"
                return claim
            if delivery.state in (DELIVERY_STATE_DONE, DELIVERY_STATE_DEAD):
                claim.early_outcome = f"skipped_{delivery.state}"
                return claim
            if delivery.state == DELIVERY_STATE_IN_FLIGHT:
                expires = ensure_utc(delivery.lease_expires_at)
                if expires is not None and reference < expires:
                    claim.early_outcome = "skipped_busy"
                    return claim
                delivery.state = DELIVERY_STATE_PENDING
                delivery.lease_token = None
                delivery.lease_expires_at = None
            if delivery.state != DELIVERY_STATE_PENDING:
                claim.early_outcome = f"skipped_{delivery.state}"
                return claim
            next_attempt = ensure_utc(delivery.next_attempt_at)
            if next_attempt is not None and next_attempt > reference:
                claim.early_outcome = "skipped_not_due"
                return claim

            claim.payload = dict(delivery.payload or {})
            retirement = _delivery_scope_retirement(claim.payload, connection)
            if retirement is None:
                retirement = _delivery_connection_retirement(connection)
            if retirement is not None:
                outcome, reason, summary = retirement
                _retire_delivery(db, delivery, reason=reason, summary=summary, now=reference)
                db.commit()
                claim.early_outcome = outcome
                return claim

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
                claim.early_outcome = "dead_max_attempts"
                return claim

            claim.prior_connection_state = connection.state
            early = self.guard_circuit(db, delivery, connection, claim, reference)
            if early is not None:
                claim.early_outcome = early
                return claim

            claim.lease_token = uuid.uuid4().hex
            delivery.attempts = int(delivery.attempts or 0) + 1
            delivery.state = DELIVERY_STATE_IN_FLIGHT
            delivery.lease_token = claim.lease_token
            delivery.lease_expires_at = reference + LEASE_DURATION
            delivery.updated_at = reference
            connection.last_used_at = reference
            claim.correlation_id = delivery.correlation_id
            claim.connection_id = connection.id
            claim.target_id = connection.target_id
            claim.attempts = delivery.attempts
            claim.payload = dict(delivery.payload or {})
            claim.actor_user_id = connection.created_by
            db.commit()
        return claim

    def guard_circuit(
        self,
        db: Any,
        delivery: DispatchDelivery,
        connection: IntegrationConnection,
        claim: DeliveryClaim,
        reference: datetime,
    ) -> str | None:
        """Circuit gate: return an early outcome, or ``None`` to run."""
        if connection.state == "half_open":
            # Another worker owns the half-open probe. Re-enqueue shortly so a
            # probe that vanishes cannot starve this sibling until the sweep.
            claim.post_commit.append((claim.delivery_id, CIRCUIT_PROBE_SKIP_RETRY_SECONDS))
            return "skipped_circuit_probe"
        if connection.state == "circuit_open":
            if connection.last_error_code == "credential_rejected":
                return "skipped_circuit_credential"
            opened = ensure_utc(connection.last_used_at) or reference
            open_until = opened + CIRCUIT_OPEN_DURATION
            if reference < open_until:
                current_next = ensure_utc(delivery.next_attempt_at)
                target_until = open_until
                if current_next is not None and current_next > target_until:
                    target_until = current_next
                if current_next is None or current_next < open_until:
                    delivery.next_attempt_at = open_until
                    delivery.updated_at = reference
                    db.commit()
                delay = max(0.0, (target_until - reference).total_seconds())
                claim.post_commit.append((claim.delivery_id, delay if delay > 0 else None))
                return "skipped_circuit_open"
            connection.state = "half_open"
            claim.prior_connection_state = "half_open"
        return None

    # ── Execute phase ─────────────────────────────────────────

    def execute(self, claim: DeliveryClaim, *, traceparent: str | None = None) -> DeliveryResult:
        """Re-validate the lease, reconcile and finalize (second transaction)."""
        token_plain: str | None = None
        ciphertext: str | None = None
        try:
            with self._session() as db:
                # Claim committed and released its locks; re-validate everything
                # under the processing transaction's locks. Lock order matches the
                # claim transaction (delivery then connection) so duplicate workers
                # cannot deadlock with each other. A concurrent project change,
                # disconnect or lease hand-off must cause zero outbound calls and
                # must not mutate the connection.
                delivery_row = (
                    db.execute(
                        select(DispatchDelivery)
                        .where(DispatchDelivery.id == claim.delivery_id)
                        .with_for_update()
                    )
                    .scalars()
                    .first()
                )
                if (
                    delivery_row is None
                    or delivery_row.state != DELIVERY_STATE_IN_FLIGHT
                    or delivery_row.lease_token != claim.lease_token
                ):
                    return DeliveryResult(
                        delivery_id=claim.delivery_id, outcome="skipped_lease_lost"
                    )
                connection = _svc()._load_connection_locked(db, claim.connection_id)
                if connection is None:
                    _retire_delivery(
                        db,
                        delivery_row,
                        reason="config_error",
                        summary="Connection no longer exists.",
                        now=claim.reference,
                    )
                    db.commit()
                    return DeliveryResult(delivery_id=claim.delivery_id, outcome="retired_config")
                retirement = _delivery_scope_retirement(claim.payload, connection)
                if retirement is None:
                    retirement = _delivery_connection_retirement(connection)
                if retirement is not None:
                    outcome, reason, summary = retirement
                    _retire_delivery(
                        db,
                        delivery_row,
                        reason=reason,
                        summary=summary,
                        now=claim.reference,
                    )
                    db.commit()
                    return DeliveryResult(delivery_id=claim.delivery_id, outcome=outcome)

                token_plain, ciphertext = _secret_material(connection)
                report, dispatch_request_id = self._reconcile(
                    db, claim, connection, traceparent=traceparent
                )
                result = self.finalize(
                    db,
                    claim,
                    connection,
                    report,
                    dispatch_request_id=dispatch_request_id,
                    token_plain=token_plain,
                    ciphertext=ciphertext,
                )
                db.commit()
                return result
        except Exception as exc:
            return self.finalize_unexpected(
                claim, exc, token_plain=token_plain, ciphertext=ciphertext
            )

    def _reconcile(
        self,
        db: Any,
        claim: DeliveryClaim,
        connection: IntegrationConnection,
        *,
        traceparent: str | None,
    ) -> tuple[Any, str | None]:
        from app.core.integrations.dispatch.audit_plugin import (
            begin_dispatch_request_context,
            end_dispatch_request_context,
        )
        from app.core.integrations.dispatch.client_factory import (
            build_client as default_build_client,
        )
        from app.core.integrations.dispatch.config import DispatchConnectionConfig
        from app.core.integrations.dispatch.reconcile import (
            ReconcileEngine,
            ReconcileTrigger,
            WriteBudget,
        )
        from app.settings_context import current_settings

        config = DispatchConnectionConfig.model_validate(dict(connection.config or {}))
        tasks, pointers, task_map, pointer_map = _svc()._load_dispatch_records(
            db, claim.connection_id
        )
        tracks = _build_track_entries(db, connection=connection, config=config, pointers=pointers)

        day_start = claim.reference.replace(hour=0, minute=0, second=0, microsecond=0)
        created_today = sum(
            1
            for row in task_map.values()
            if row.created_at is not None
            and (ensure_utc(row.created_at) or claim.reference) >= day_start
        )
        creation_budget = max(0, MAX_TASK_CREATIONS_PER_CONNECTION_PER_DAY - created_today)
        write_budget = WriteBudget(
            max_artist_writes=MAX_ARTIST_WRITES_PER_DELIVERY,
            max_subtask_writes=MAX_SUBTASK_WRITES_PER_DELIVERY,
            max_artist_creations=creation_budget,
        )

        delivery_row = db.get(DispatchDelivery, claim.delivery_id)
        kind = delivery_row.kind if delivery_row is not None else "run"
        if kind == "manual_push":
            trigger = ReconcileTrigger.MANUAL_PUSH
            latest = _latest_run_for_connection(db, connection=connection, config=config)
            latest_status = latest.status if latest is not None else "completed"
            run_status = latest_status or "completed"
            latest_run_failed = latest is not None and latest.status == "failed"
        else:
            trigger = ReconcileTrigger.COMPLETED_RUN
            run_id = claim.payload.get("run_id")
            run_row = db.get(SyncRun, run_id) if isinstance(run_id, int) else None
            run_status = run_row.status if run_row is not None else "completed"
            latest_run_failed = False

        request_id = f"{_DELIVERY_REQUEST_ID_PREFIX}{claim.correlation_id}"
        trace_candidate = traceparent or claim.payload.get("traceparent")
        ctx_token, req_state = begin_dispatch_request_context(request_id, trace_candidate)
        try:
            client_builder = _svc().build_client or default_build_client
            client = client_builder(connection, async_=False)
            try:
                engine = ReconcileEngine(
                    client,
                    config=config,
                    connection_id=claim.connection_id,
                    target_id=claim.target_id,
                    app_url=current_settings().app_url,
                    target_display=_target_display_name(claim.target_id),
                    project_connection_count=_project_connection_count(db, config.project_id),
                    clock=lambda: claim.reference,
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
            correlation_id=claim.correlation_id,
            now=claim.reference,
        )
        return report, dispatch_request_id

    # ── Finalize phase ────────────────────────────────────────

    def finalize(
        self,
        db: Any,
        claim: DeliveryClaim,
        connection: IntegrationConnection,
        report: Any,
        *,
        dispatch_request_id: str | None,
        token_plain: str | None,
        ciphertext: str | None,
    ) -> DeliveryResult:
        """Persist the reconcile outcome, circuit transition and audit events."""
        delivery_id = claim.delivery_id
        connection_id = claim.connection_id
        target_id = claim.target_id
        correlation_id = claim.correlation_id
        attempts = claim.attempts
        reference = claim.reference
        prior_connection_state = claim.prior_connection_state
        retry_delay: float | None = None
        outcome = "done"
        audit_events: list[tuple[str, str, dict[str, Any]]] = []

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
            if delivery_row is not None and delivery_row.lease_token == claim.lease_token:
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
                claim.post_commit.extend(
                    _requeue_due_pending_siblings(
                        db, connection_id, delivery_id, reference=reference
                    )
                )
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
            if delivery_row is not None and delivery_row.lease_token == claim.lease_token:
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
                claim.post_commit.extend(
                    _requeue_due_pending_siblings(
                        db, connection_id, delivery_id, reference=reference
                    )
                )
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
                if delivery_row is not None and delivery_row.lease_token == claim.lease_token:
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
                    delay = _svc().backoff_delay_seconds(attempts)
                next_at = reference + timedelta(seconds=delay)
                if delivery_row is not None and delivery_row.lease_token == claim.lease_token:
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
            connection_was_circuit = prior_connection_state in ("circuit_open", "half_open")
            if error_code == "credential_rejected":
                connection.state = "circuit_open"
            elif error_code in _CIRCUIT_FAILURE_CODES:
                db.flush()
                failures = _failure_count_since_success(db, connection)
                if (
                    prior_connection_state == "half_open"
                    or failures >= _svc().CIRCUIT_FAILURE_THRESHOLD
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
                claim.post_commit.extend(deferred)
            elif connection_was_circuit and connection.state != "circuit_open":
                # The probe failed with a permanent non-circuit error (or
                # otherwise closed the circuit): release due siblings.
                claim.post_commit.extend(
                    _requeue_due_pending_siblings(
                        db, connection_id, delivery_id, reference=reference
                    )
                )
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

        return DeliveryResult(
            delivery_id=delivery_id,
            outcome=outcome,
            retry_delay=retry_delay,
            post_commit=claim.post_commit,
            audit_events=audit_events,
            actor_user_id=claim.actor_user_id,
        )

    def finalize_unexpected(
        self,
        claim: DeliveryClaim,
        exc: Exception,
        *,
        token_plain: str | None = None,
        ciphertext: str | None = None,
    ) -> DeliveryResult:
        """Best-effort retry/circuit bookkeeping after an unexpected error."""
        delivery_id = claim.delivery_id
        connection_id = claim.connection_id
        target_id = claim.target_id
        correlation_id = claim.correlation_id
        attempts = claim.attempts
        reference = claim.reference
        prior_connection_state = claim.prior_connection_state
        logger.warning("Dispatch delivery %s failed unexpectedly", delivery_id, exc_info=True)
        outcome = "error"
        failure_error_code = "internal_error"
        failure_summary = _svc()._bounded_summary(
            f"{type(exc).__name__}: {exc}",
            token_plain=token_plain,
            ciphertext=ciphertext,
        )
        retry_delay: float | None = None
        with self._session() as db:
            delivery_row = (
                db.execute(
                    select(DispatchDelivery)
                    .where(DispatchDelivery.id == delivery_id)
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            connection = _svc()._load_connection_locked(db, connection_id)
            lease_owned = delivery_row is not None and delivery_row.lease_token == claim.lease_token
            if lease_owned:
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    delivery_row.state = DELIVERY_STATE_DEAD
                    delivery_row.next_attempt_at = None
                    outcome = "dead"
                    retry_delay = None
                else:
                    delay = _svc().backoff_delay_seconds(max(1, attempts))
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
                connection, claim.payload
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
                    claim.post_commit.extend(deferred)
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
        return DeliveryResult(
            delivery_id=delivery_id,
            outcome=outcome,
            retry_delay=retry_delay,
            post_commit=claim.post_commit,
            audit_events=audit_events,
            actor_user_id=claim.actor_user_id,
        )

    # ── Post-commit phase ────────────────────────────────────

    def schedule_retry(self, result: DeliveryResult) -> None:
        """Publish audit and the post-commit enqueues for one result."""
        _svc()._log_audit_events(result.audit_events, actor_user_id=result.actor_user_id)
        if result.retry_delay is not None:
            self._enqueue_one(result.delivery_id, countdown=result.retry_delay)
        for enqueue_id, countdown in result.post_commit:
            self._enqueue_one(enqueue_id, countdown=countdown)


def process_delivery(
    delivery_id: int,
    *,
    now: datetime | None = None,
    session_factory: Any = None,
    traceparent: str | None = None,
) -> str:
    """Claim and process one durable delivery; returns a short status string."""
    clock = (lambda: now) if now is not None else None
    processor = DeliveryProcessor(clock=clock, session_factory=session_factory)
    return processor.process(delivery_id, traceparent=traceparent)
