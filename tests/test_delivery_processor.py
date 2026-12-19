"""DeliveryProcessor unit tests using injected clock/session/enqueue fakes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from src.app.models import DispatchDelivery, IntegrationConnection
from src.app.services import crypto, integration_service
from src.app.services.delivery_processor import DeliveryProcessor

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TOKEN = "processor-secret-token-value"
TARGET = "Plex"
USER = "user-1"
PROJECT_ID = 11


class FakeClock:
    """Callable clock fake recording how often the processor reads time."""

    def __init__(self, value: datetime = NOW) -> None:
        self.value = value
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return self.value


class FakeEnqueue:
    """Enqueue fake recording every post-commit publish."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, float | None]] = []

    def __call__(self, delivery_id: int, *, countdown: float | None = None) -> bool:
        self.calls.append((delivery_id, countdown))
        return True


def _seed_connection(
    factory,
    *,
    state: str = "ok",
    last_used_at: datetime | None = None,
    last_error_code: str | None = None,
) -> int:
    with factory() as db:
        connection = IntegrationConnection(
            integration_id="dispatch",
            target_id=TARGET,
            enabled=True,
            auto_push=True,
            config={"base_url": "https://93.184.216.34", "project_id": PROJECT_ID},
            secrets={"token": crypto.encrypt_token(TOKEN)},
            revision=1,
            state=state,
            last_used_at=last_used_at,
            last_error_code=last_error_code,
            created_by=USER,
        )
        db.add(connection)
        db.commit()
        return connection.id


def _seed_delivery(
    factory,
    connection_id: int,
    *,
    attempts: int = 0,
    correlation_id: str = "corr-processor",
) -> int:
    with factory() as db:
        delivery = DispatchDelivery(
            connection_id=connection_id,
            kind="manual_push",
            dedupe_key=f"test:{correlation_id}",
            payload={
                "connection_id": connection_id,
                "target_id": TARGET,
                "project_id": PROJECT_ID,
            },
            state="pending",
            attempts=attempts,
            correlation_id=correlation_id,
        )
        db.add(delivery)
        db.commit()
        return delivery.id


def _delivery(factory, delivery_id: int) -> DispatchDelivery:
    with factory() as db:
        return db.get(DispatchDelivery, delivery_id)


def _report(**overrides) -> SimpleNamespace:
    values = {
        "connection_error_code": None,
        "connection_error_message": None,
        "connection_error_status": None,
        "connection_error_retry_after": None,
        "issues": [],
        "skipped_reason": None,
        "events": [],
        "warnings": [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_process_uses_injected_clock(sync_db_factory, monkeypatch) -> None:
    clock = FakeClock()
    processor = DeliveryProcessor(clock=clock, session_factory=sync_db_factory)
    seen: list[datetime] = []
    original_claim = processor.claim

    def recording_claim(delivery_id, reference):
        seen.append(reference)
        return original_claim(delivery_id, reference)

    monkeypatch.setattr(processor, "claim", recording_claim)

    assert processor.process(999) == "missing"
    # The processor (not the test) must read the injected clock exactly once
    # and hand that reference to the claim phase.
    assert clock.calls == 1
    assert seen == [NOW]


def test_unexpected_error_summary_redacts_token_and_ciphertext(
    sync_db_factory, monkeypatch
) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    with sync_db_factory() as db:
        ciphertext = db.get(IntegrationConnection, connection_id).secrets["token"]
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )
    audits: list[dict] = []

    def fake_log(event_type: str, summary: str, **kwargs) -> None:
        audits.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event_sync", fake_log)

    def boom(*args, **kwargs):
        raise RuntimeError(f"transport exploded with {TOKEN} and {ciphertext}")

    monkeypatch.setattr(processor, "_reconcile", boom)

    assert processor.process(delivery_id) == "retry"
    row = _delivery(sync_db_factory, delivery_id)
    assert row.last_error_code == "internal_error"
    assert TOKEN not in (row.last_error_summary or "")
    assert ciphertext not in (row.last_error_summary or "")
    assert "[redacted]" in (row.last_error_summary or "")
    serialized = json.dumps(audits, default=str)
    assert TOKEN not in serialized
    assert ciphertext not in serialized


def test_process_defers_when_circuit_is_open(sync_db_factory) -> None:
    connection_id = _seed_connection(
        sync_db_factory,
        state="circuit_open",
        last_used_at=NOW - timedelta(minutes=1),
        last_error_code="server_error",
    )
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )

    outcome = processor.process(delivery_id)

    assert outcome == "skipped_circuit_open"
    # open_until = last_used_at + 15 min, one minute already elapsed.
    assert enqueue.calls == [(delivery_id, 840.0)]
    row = _delivery(sync_db_factory, delivery_id)
    assert row.next_attempt_at is not None
    assert row.state == "pending"


def test_process_defers_sibling_when_probe_is_half_open(sync_db_factory) -> None:
    connection_id = _seed_connection(sync_db_factory, state="half_open")
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )

    assert processor.process(delivery_id) == "skipped_circuit_probe"
    assert enqueue.calls == [(delivery_id, 60.0)]


def test_process_schedules_backoff_retry_for_transient_report(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )
    monkeypatch.setattr(
        processor,
        "_reconcile",
        lambda *args, **kwargs: (
            _report(
                connection_error_code="server_error",
                connection_error_message="peer exploded",
                connection_error_status=503,
            ),
            None,
        ),
    )

    outcome = processor.process(delivery_id)

    assert outcome == "retry"
    assert len(enqueue.calls) == 1
    assert enqueue.calls[0][0] == delivery_id
    # Jittered first backoff: 60 s + up to 10%.
    assert 60.0 <= enqueue.calls[0][1] <= 66.0
    row = _delivery(sync_db_factory, delivery_id)
    assert row.state == "pending"
    assert row.attempts == 1
    assert row.last_error_code == "server_error"
    assert row.next_attempt_at is not None


def test_process_retries_after_unexpected_error(sync_db_factory, monkeypatch) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )

    def boom(*args, **kwargs):
        raise RuntimeError("transport exploded")

    monkeypatch.setattr(processor, "_reconcile", boom)

    assert processor.process(delivery_id) == "retry"
    assert len(enqueue.calls) == 1
    assert 60.0 <= enqueue.calls[0][1] <= 66.0
    row = _delivery(sync_db_factory, delivery_id)
    assert row.state == "pending"
    assert row.attempts == 1
    assert row.last_error_code == "internal_error"


def test_claim_marks_exhausted_delivery_dead_without_enqueue(sync_db_factory) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id, attempts=5)
    enqueue = FakeEnqueue()
    processor = DeliveryProcessor(
        clock=FakeClock(), session_factory=sync_db_factory, enqueue=enqueue
    )

    assert processor.process(delivery_id) == "dead_max_attempts"
    assert enqueue.calls == []
    assert _delivery(sync_db_factory, delivery_id).state == "dead"


def test_claim_is_idempotent_for_terminal_delivery(sync_db_factory) -> None:
    connection_id = _seed_connection(sync_db_factory)
    delivery_id = _seed_delivery(sync_db_factory, connection_id)
    with sync_db_factory() as db:
        row = db.execute(select(DispatchDelivery)).scalar_one()
        row.state = "done"
        db.commit()

    processor = DeliveryProcessor(clock=FakeClock(), session_factory=sync_db_factory)
    assert processor.process(delivery_id) == "skipped_done"
