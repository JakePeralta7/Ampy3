"""Dashboard realtime fanout: snapshots, deltas, worker bridge and subscriber.

The dashboard WebSocket endpoint and the API service layer broadcast deltas
directly inside the web process. Celery workers run in a separate container,
so they publish small schedule-changed signals to an internal Valkey channel;
the web lifespan owns a resilient async subscriber that validates those
signals, queries fresh schedule state through the async session factory and
fans out owner-scoped ``dashboard.delta`` envelopes to local sockets.

All delivery is fail-open: broker/DB/socket failures are logged and swallowed
so they never fail a mutation or worker task.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from app.services.dashboard_protocol import (
    DASHBOARD_DELTA_TYPE,
    DASHBOARD_EVENTS_CHANNEL,
    DASHBOARD_SNAPSHOT_TYPE,
    PROTOCOL_VERSION,
    dashboard_envelope,
    schedule_to_dict,
    source_catalog,
    utc_now_iso,
)
from app.services.websocket_manager import get_websocket_manager

logger = logging.getLogger(__name__)

#: Per-connection heartbeat cadence for the dashboard WebSocket.
DASHBOARD_HEARTBEAT_SECONDS = 30.0

#: Subscriber reconnect/backoff bounds.
SUBSCRIBER_RETRY_MIN_SECONDS = 1.0
SUBSCRIBER_RETRY_MAX_SECONDS = 30.0
SUBSCRIBER_POLL_TIMEOUT_SECONDS = 1.0

#: Defensive bounds for internal bridge signals.
MAX_SIGNAL_IDS = 1000
MAX_SIGNAL_BYTES = 64 * 1024


def _normalize_ids(values: Iterable[object]) -> tuple[int, ...]:
    result: list[int] = []
    seen: set[int] = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            continue
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return tuple(result)


@dataclass(frozen=True)
class DashboardSignal:
    """Validated internal schedule-changed signal from the worker bridge."""

    user_id: str
    schedule_ids: tuple[int, ...]
    deleted_ids: tuple[int, ...]


def _parse_id_list(value: object) -> tuple[int, ...] | None:
    if not isinstance(value, list) or len(value) > MAX_SIGNAL_IDS:
        return None
    ids: list[int] = []
    seen: set[int] = set()
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            return None
        if item not in seen:
            seen.add(item)
            ids.append(item)
    return tuple(ids)


def parse_dashboard_signal(raw: object) -> DashboardSignal | None:
    """Validate an internal Valkey message; ``None`` for anything malformed."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str) or not raw or len(raw.encode("utf-8")) > MAX_SIGNAL_BYTES:
        return None
    try:
        payload = json.loads(raw)
    except TypeError, ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("v")
    if isinstance(version, bool) or version != PROTOCOL_VERSION:
        return None
    user_id = payload.get("user_id")
    if not isinstance(user_id, str) or not user_id or len(user_id) > 64:
        return None
    schedule_ids = _parse_id_list(payload.get("schedule_ids", []))
    deleted_ids = _parse_id_list(payload.get("deleted_ids", []))
    if schedule_ids is None or deleted_ids is None:
        return None
    if not schedule_ids and not deleted_ids:
        return None
    return DashboardSignal(
        user_id=user_id,
        schedule_ids=schedule_ids,
        deleted_ids=deleted_ids,
    )


async def _list_schedules_by_ids(db: Any, user_id: str, schedule_ids: tuple[int, ...]) -> list[Any]:
    from app.services import schedule_service

    return await schedule_service.list_schedules_by_ids(
        db, user_id=user_id, sync_ids=list(schedule_ids)
    )


async def _open_session_and_list(
    user_id: str,
    schedule_ids: tuple[int, ...],
    session_factory: Any = None,
) -> list[Any]:
    factory = session_factory
    if factory is None:
        from app.db import AsyncSessionLocal

        factory = AsyncSessionLocal
    async with factory() as session:
        return await _list_schedules_by_ids(session, user_id, schedule_ids)


async def build_dashboard_snapshot(
    user_id: str,
    *,
    db: Any = None,
    session_factory: Any = None,
) -> dict[str, Any]:
    """Authoritative dashboard snapshot data for one owner."""
    from app.services import schedule_service

    if db is not None:
        schedules = await schedule_service.list_schedules(db, user_id=user_id)
    else:
        factory = session_factory
        if factory is None:
            from app.db import AsyncSessionLocal

            factory = AsyncSessionLocal
        async with factory() as session:
            schedules = await schedule_service.list_schedules(session, user_id=user_id)
    return {
        "schedules": [schedule_to_dict(schedule) for schedule in schedules],
        "sources": source_catalog(),
        "generated_at": utc_now_iso(),
    }


async def build_dashboard_delta(
    user_id: str,
    *,
    schedule_ids: Iterable[int] = (),
    deleted_ids: Iterable[int] = (),
    db: Any = None,
    session_factory: Any = None,
) -> dict[str, Any] | None:
    """Fresh delta data for one owner, or ``None`` when nothing changed."""
    ids = _normalize_ids(schedule_ids)
    deleted = _normalize_ids(deleted_ids)
    if not ids and not deleted:
        return None
    rows: list[Any] = []
    if ids:
        if db is not None:
            rows = await _list_schedules_by_ids(db, user_id, ids)
        else:
            rows = await _open_session_and_list(user_id, ids, session_factory=session_factory)
    upserts = [schedule_to_dict(row) for row in rows]
    if not upserts and not deleted:
        return None
    return {
        "upserts": upserts,
        "deleted_ids": list(deleted),
        "generated_at": utc_now_iso(),
    }


def dashboard_snapshot_message(data: dict[str, Any]) -> str:
    """Serialize a snapshot envelope for the dashboard WebSocket."""
    return json.dumps(dashboard_envelope(DASHBOARD_SNAPSHOT_TYPE, data))


async def notify_dashboard_change(
    user_id: str | None,
    *,
    schedule_ids: Iterable[int] = (),
    deleted_ids: Iterable[int] = (),
    db: Any = None,
    session_factory: Any = None,
) -> None:
    """Broadcast a fresh owner-scoped delta to local dashboard sockets.

    Fail-open: a DB or socket failure must never fail the mutation that
    triggered the notification. An absent owner is never broadcast globally.
    """
    if not user_id:
        return
    try:
        data = await build_dashboard_delta(
            user_id,
            schedule_ids=schedule_ids,
            deleted_ids=deleted_ids,
            db=db,
            session_factory=session_factory,
        )
        if data is None:
            return
        envelope = dashboard_envelope(DASHBOARD_DELTA_TYPE, data)
        await get_websocket_manager().broadcast_message("dashboard", envelope, owner_id=user_id)
    except Exception as exc:
        logger.warning(
            "Could not broadcast dashboard delta for user %s: %s", user_id, type(exc).__name__
        )


def publish_dashboard_change_sync(
    *,
    user_id: str | None,
    schedule_ids: Iterable[int] = (),
    deleted_ids: Iterable[int] = (),
) -> None:
    """Publish a worker-side schedule-changed signal to the internal channel.

    Sync callers only (Celery tasks / scheduler dispatch thread). The signal
    carries only owner + ids; the web subscriber queries the authoritative
    schedule state itself. Fail-open on broker outage.
    """
    if not user_id:
        return
    ids = _normalize_ids(schedule_ids)
    deleted = _normalize_ids(deleted_ids)
    if not ids and not deleted:
        return
    payload = {
        "v": PROTOCOL_VERSION,
        "user_id": user_id,
        "schedule_ids": list(ids),
        "deleted_ids": list(deleted),
    }
    try:
        from app.services.valkey import ValkeyService

        client = ValkeyService.get_sync_instance()
        client.publish(DASHBOARD_EVENTS_CHANNEL, json.dumps(payload))
    except Exception as exc:
        logger.warning(
            "Could not publish dashboard change for user %s: %s", user_id, type(exc).__name__
        )


class DashboardSubscriber:
    """Resilient async Valkey subscriber feeding the local dashboard manager."""

    def __init__(
        self,
        *,
        client_factory: Callable[[], Any] | None = None,
        session_factory: Any = None,
        retry_min: float = SUBSCRIBER_RETRY_MIN_SECONDS,
        retry_max: float = SUBSCRIBER_RETRY_MAX_SECONDS,
        poll_timeout: float = SUBSCRIBER_POLL_TIMEOUT_SECONDS,
        channel: str = DASHBOARD_EVENTS_CHANNEL,
    ) -> None:
        self._client_factory = client_factory
        self._session_factory = session_factory
        self._retry_min = retry_min
        self._retry_max = retry_max
        self._poll_timeout = poll_timeout
        self._channel = channel
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._stop_event: asyncio.Event | None = None

    def _get_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        from app.services import get_valkey_client

        return get_valkey_client()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="ampy3-dashboard-subscriber")

    async def stop(self) -> None:
        self._stopped = True
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover - defensive teardown
            logger.warning("Dashboard subscriber stopped with error: %s", type(exc).__name__)

    async def _close_pubsub(self, pubsub: Any) -> None:
        for name in ("aclose", "close"):
            method = getattr(pubsub, name, None)
            if not callable(method):
                continue
            try:
                result = method()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.debug("Error closing dashboard pubsub: %s", type(exc).__name__)
            return

    async def _next_raw_message(self, pubsub: Any) -> Any:
        result = pubsub.get_message(ignore_subscribe_messages=True, timeout=self._poll_timeout)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, dict):
            return None
        if result.get("type") != "message":
            return None
        return result.get("data")

    async def _handle_raw(self, raw: Any) -> None:
        signal = parse_dashboard_signal(raw)
        if signal is None:
            logger.warning("Ignoring malformed dashboard bridge signal")
            return
        await notify_dashboard_change(
            signal.user_id,
            schedule_ids=signal.schedule_ids,
            deleted_ids=signal.deleted_ids,
            session_factory=self._session_factory,
        )

    async def _handle_message(self, raw: Any) -> None:
        """Test seam: process one raw pub/sub payload."""
        await self._handle_raw(raw)

    async def _run(self) -> None:
        delay = self._retry_min
        while not self._stopped:
            pubsub: Any = None
            try:
                client = self._get_client()
                if inspect.isawaitable(client):
                    client = await client
                pubsub = client.pubsub()
                subscribe = pubsub.subscribe(self._channel)
                if inspect.isawaitable(subscribe):
                    await subscribe
                delay = self._retry_min
                while not self._stopped:
                    raw = await self._next_raw_message(pubsub)
                    if raw is None:
                        continue
                    await self._handle_raw(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stopped:
                    break
                logger.warning(
                    "Dashboard subscriber disconnected (%s); retrying in %.1fs",
                    type(exc).__name__,
                    delay,
                )
                stop_event = self._stop_event
                if stop_event is not None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=delay)
                delay = min(delay * 2, self._retry_max)
            finally:
                if pubsub is not None:
                    await self._close_pubsub(pubsub)


_subscriber: DashboardSubscriber | None = None


def get_dashboard_subscriber() -> DashboardSubscriber:
    global _subscriber
    if _subscriber is None:
        _subscriber = DashboardSubscriber()
    return _subscriber


def reset_dashboard_subscriber() -> None:
    global _subscriber
    _subscriber = None


def start_dashboard_subscriber() -> None:
    get_dashboard_subscriber().start()


async def stop_dashboard_subscriber() -> None:
    global _subscriber
    subscriber = _subscriber
    if subscriber is not None:
        await subscriber.stop()


__all__ = [
    "DASHBOARD_HEARTBEAT_SECONDS",
    "DASHBOARD_EVENTS_CHANNEL",
    "DashboardSignal",
    "DashboardSubscriber",
    "build_dashboard_delta",
    "build_dashboard_snapshot",
    "dashboard_snapshot_message",
    "get_dashboard_subscriber",
    "notify_dashboard_change",
    "parse_dashboard_signal",
    "publish_dashboard_change_sync",
    "reset_dashboard_subscriber",
    "start_dashboard_subscriber",
    "stop_dashboard_subscriber",
]
