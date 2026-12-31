"""WebSocket connection manager for real-time sync/pipeline updates."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

# Bounded per-connection buffer for queued dashboard deliveries. A client that
# falls far behind loses intermediate deltas and recovers via the next fresh
# snapshot on reconnect rather than growing memory without bound.
MAX_OUTBOUND_MESSAGES = 1000


class OutboundConnection:
    """Ordered per-connection queue with an initial snapshot hold gate.

    The dashboard connection registers before its snapshot is built so no
    delta can be lost in the snapshot/delta race. Messages broadcast while the
    gate is held accumulate in ``_pending``; :meth:`activate` releases them
    after the snapshot has been sent, keeping snapshot-before-delta order.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=MAX_OUTBOUND_MESSAGES)
        self._pending: list[str] = []
        self._held = True
        self._closed = False
        self._overflowed = False

    @property
    def overflowed(self) -> bool:
        return self._overflowed

    def _mark_overflow(self, state: str) -> None:
        if self._overflowed or self._closed:
            return
        self._overflowed = True
        self._closed = True
        self._pending.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        logger.warning(
            "Dashboard outbound %s buffer overflow; closing socket for reconnect/resync", state
        )
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    def enqueue(self, message: str) -> None:
        if self._closed:
            return
        if self._held:
            if len(self._pending) >= MAX_OUTBOUND_MESSAGES:
                self._mark_overflow("pending")
                return
            self._pending.append(message)
            return
        try:
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            self._mark_overflow("active")

    def activate(self) -> None:
        if self._closed or not self._held:
            return
        self._held = False
        for message in self._pending:
            try:
                self._queue.put_nowait(message)
            except asyncio.QueueFull:
                self._mark_overflow("active")
                return
        self._pending.clear()

    async def next_message(self, timeout: float) -> str | None:
        return await asyncio.wait_for(self._queue.get(), timeout=timeout)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pending.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)


class WebSocketConnectionManager:
    """Manages WebSocket connections and broadcasts messages to subscribers.

    Tracks active connections per subscription type (e.g., syncs, pipeline).
    Handles reconnections, stale connections, and cleanup on disconnect.
    """

    def __init__(self):
        """Initialize the connection manager with empty connection maps."""
        # subscription_type -> set of WebSocket connections
        self._subscriptions: dict[str, set[WebSocket]] = {}
        # WebSocket -> subscription types (for cleanup on disconnect)
        self._connection_subscriptions: dict[WebSocket, set[str]] = {}
        # WebSocket -> user_id (for filtering)
        self._connection_user_id: dict[WebSocket, str] = {}
        # WebSocket -> queued outbound channel (dashboard connections)
        self._outboxes: dict[WebSocket, OutboundConnection] = {}
        self._lock = asyncio.Lock()

    async def connect(
        self,
        websocket: WebSocket,
        subscription_type: str,
        user_id: str,
        *,
        outbox: OutboundConnection | None = None,
    ) -> None:
        """Accept and register a WebSocket connection.

        Args:
            websocket: The WebSocket connection to register
            subscription_type: The subscription category (e.g., 'syncs', 'pipeline_{sync_id}')
            user_id: The authenticated user's plex_user_id
            outbox: Optional queued delivery channel (dashboard connections)
        """
        await websocket.accept()
        async with self._lock:
            if subscription_type not in self._subscriptions:
                self._subscriptions[subscription_type] = set()
            self._subscriptions[subscription_type].add(websocket)
            if websocket not in self._connection_subscriptions:
                self._connection_subscriptions[websocket] = set()
            self._connection_subscriptions[websocket].add(subscription_type)
            self._connection_user_id[websocket] = user_id
            if outbox is not None:
                self._outboxes[websocket] = outbox
            count = len(self._subscriptions[subscription_type])
            logger.debug(f"WebSocket connected to '{subscription_type}' ({count} total)")

    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove a WebSocket connection from all subscriptions.

        Args:
            websocket: The WebSocket connection to disconnect
        """
        async with self._lock:
            try:
                if websocket in self._connection_subscriptions:
                    for subscription_type in self._connection_subscriptions[websocket]:
                        self._subscriptions[subscription_type].discard(websocket)
                        if not self._subscriptions[subscription_type]:
                            del self._subscriptions[subscription_type]
                    del self._connection_subscriptions[websocket]
            finally:
                # Always clean up user_id/outbox mappings even if cleanup fails
                if websocket in self._connection_user_id:
                    del self._connection_user_id[websocket]
                self._outboxes.pop(websocket, None)
        logger.debug("WebSocket disconnected")

    async def broadcast(
        self,
        subscription_type: str,
        message_type: str,
        data: dict[str, Any],
        owner_id: str | None = None,
    ) -> None:
        """Broadcast a message to all subscribers of a subscription type.

        Args:
            subscription_type: The subscription category to broadcast to
            message_type: The type of message (e.g., 'sync_updated', 'pipeline_stage_changed')
            data: The data payload to send
            owner_id: If provided, only send to the user with this id (for multi-user filtering)
        """
        payload = {
            "type": message_type,
            "data": data,
        }
        await self.broadcast_message(subscription_type, payload, owner_id=owner_id)

    async def broadcast_message(
        self,
        subscription_type: str,
        message: dict[str, Any],
        owner_id: str | None = None,
    ) -> None:
        """Broadcast an already-built message object to subscribers.

        Connections registered with an :class:`OutboundConnection` are
        enqueued (never awaited on the socket) so their writer task serializes
        snapshot, deltas and heartbeat; legacy direct-send behavior is kept
        for the syncs/pipeline channels.
        """
        message_json = json.dumps(message)

        async with self._lock:
            connections = list(self._subscriptions.get(subscription_type, set()))
            user_ids = {ws: self._connection_user_id.get(ws) for ws in connections}
            outboxes = {ws: self._outboxes.get(ws) for ws in connections}

        disconnected = []
        for websocket in connections:
            # Filter by owner if specified
            if owner_id is not None and user_ids.get(websocket) != owner_id:
                continue
            outbox = outboxes.get(websocket)
            if outbox is not None:
                outbox.enqueue(message_json)
                continue
            try:
                await websocket.send_text(message_json)
            except Exception as e:
                logger.warning(f"Failed to send message to WebSocket: {e}")
                disconnected.append(websocket)

        # Clean up disconnected sockets
        for websocket in disconnected:
            await self.disconnect(websocket)

    async def send_to_connection(
        self,
        websocket: WebSocket,
        message_type: str,
        data: dict[str, Any],
    ) -> None:
        """Send a message to a specific WebSocket connection.

        Args:
            websocket: The WebSocket connection to send to
            message_type: The type of message
            data: The data payload to send
        """
        payload = {
            "type": message_type,
            "data": data,
        }
        message_json = json.dumps(payload)

        try:
            await websocket.send_text(message_json)
        except Exception as e:
            logger.warning(f"Failed to send message to WebSocket: {e}")
            await self.disconnect(websocket)

    def get_connection_count(self, subscription_type: str) -> int:
        """Get the number of active connections for a subscription type.

        Args:
            subscription_type: The subscription category

        Returns:
            The number of active connections
        """
        return len(self._subscriptions.get(subscription_type, set()))

    async def close_all(self, *, code: int = 1000, reason: str = "") -> None:
        """Close all active WebSocket connections gracefully."""
        async with self._lock:
            connections = [
                ws for subscription_set in self._subscriptions.values() for ws in subscription_set
            ]
            outboxes = list(self._outboxes.values())
        for outbox in outboxes:
            outbox.close()
        for websocket in connections:
            try:
                await websocket.close(code=code, reason=reason)
            except Exception as e:
                logger.warning(f"Error closing WebSocket: {e}")
        async with self._lock:
            self._subscriptions.clear()
            self._connection_subscriptions.clear()
            self._connection_user_id.clear()
            self._outboxes.clear()

    async def close_user_connections(
        self, user_id: str, *, code: int = 1000, reason: str = ""
    ) -> None:
        """Close every socket belonging to *user_id* (logout / revocation).

        Other users' connections are untouched. Sockets are removed from
        the registry even when the close frame itself fails.
        """
        async with self._lock:
            targets = [ws for ws, uid in self._connection_user_id.items() if uid == user_id]
            outboxes = [self._outboxes[ws] for ws in targets if ws in self._outboxes]
            for outbox in outboxes:
                outbox.close()
        for websocket in targets:
            try:
                await websocket.close(code=code, reason=reason)
            except Exception as e:
                logger.warning(f"Error closing WebSocket for user {user_id}: {e}")
            await self.disconnect(websocket)
        if targets:
            logger.info("Closed %d WebSocket connection(s) for user %s", len(targets), user_id)


# Global singleton instance
_manager: WebSocketConnectionManager | None = None


def get_websocket_manager() -> WebSocketConnectionManager:
    """Get the global WebSocket connection manager singleton.

    Returns:
        The WebSocket connection manager instance
    """
    global _manager
    if _manager is None:
        _manager = WebSocketConnectionManager()
    return _manager


def reset_websocket_manager() -> None:
    """Reset the WebSocket connection manager (for testing)."""
    global _manager
    _manager = None


async def broadcast_sync_event(user_id: str, event_type: str, data: dict[str, Any]) -> None:
    """Push a sync event to the WebSocket clients of a single user.

    The broadcast is scoped to the owner: a user must never receive another
    user's sync events. Failures are swallowed — a broken socket must not
    fail the API request that produced the event.
    """
    try:
        await get_websocket_manager().broadcast("syncs", event_type, data, owner_id=user_id)
    except Exception as e:
        logger.warning("Failed to broadcast %s to user %s: %s", event_type, user_id, e)
