"""Secret-free observability and correlation plugins for Dispatch client calls.

``AuditPlugin`` logs only the operation id, HTTP status, Dispatch request id
and attempt count; it never reads headers, bodies or the bearer token, so
audit trails cannot leak credentials.

``Ampy3CorrelationPlugin`` installs the delivery-scoped ``X-Request-ID``
(``ampy3-dispatch-<correlation_id>``) and an optional valid W3C ``traceparent``
for every outbound call, and records the Dispatch-echoed request ids in a
context-local collector for the delivery row/audit event.
"""

from __future__ import annotations

import logging
import re
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, ClassVar

from dispatch_client import CorrelationPlugin, Plugin, PluginSlot

logger = logging.getLogger(__name__)

_TRACEPARENT_RE = re.compile(r"^(?P<version>[0-9a-f]{2})-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


def is_valid_traceparent(value: str | None) -> bool:
    """Whether *value* is a valid W3C traceparent worth propagating."""
    if not isinstance(value, str):
        return False
    match = _TRACEPARENT_RE.match(value)
    if match is None:
        return False
    if match.group("version") == "ff":
        return False
    _, trace_id, span_id, _ = value.split("-")
    return trace_id != "0" * 32 and span_id != "0" * 16


@dataclass
class DispatchRequestContext:
    """Per-delivery correlation details collected from client responses."""

    request_id: str
    traceparent: str | None = None
    echoed_request_ids: list[str] = field(default_factory=list)

    def record_echo(self, request_id: str | None) -> None:
        if request_id:
            self.echoed_request_ids.append(request_id)

    @property
    def last_echoed_request_id(self) -> str | None:
        return self.echoed_request_ids[-1] if self.echoed_request_ids else None


_request_context: ContextVar[DispatchRequestContext | None] = ContextVar(
    "dispatch_delivery_request_context", default=None
)


def begin_dispatch_request_context(
    request_id: str, traceparent: str | None = None
) -> tuple[Token[DispatchRequestContext | None], DispatchRequestContext]:
    """Bind the delivery request id (and optional valid traceparent)."""
    valid_traceparent = traceparent if is_valid_traceparent(traceparent) else None
    state = DispatchRequestContext(request_id=request_id, traceparent=valid_traceparent)
    return _request_context.set(state), state


def end_dispatch_request_context(token: Token[DispatchRequestContext | None]) -> None:
    _request_context.reset(token)


class AuditPlugin(Plugin):
    """Record one secret-free log line per Dispatch call outcome."""

    id: ClassVar[str] = "ampy3_audit"
    slot: ClassVar[PluginSlot] = PluginSlot.OBSERVABILITY
    best_effort: ClassVar[bool] = True

    def before_request(self, ctx: Any) -> None:
        logger.debug("dispatch request operation=%s method=%s", ctx.operation.id, ctx.method)

    def after_response(self, ctx: Any) -> None:
        logger.info(
            "dispatch call operation=%s status=%s request_id=%s attempts=%s",
            ctx.operation.id,
            ctx.status,
            ctx.request_id,
            ctx.attempts,
        )

    def on_error(self, ctx: Any) -> None:
        logger.warning(
            "dispatch call failed operation=%s error=%s request_id=%s",
            ctx.operation.id,
            getattr(ctx.error, "code", type(ctx.error).__name__),
            ctx.request_id,
        )


class Ampy3CorrelationPlugin(Plugin):
    """Delivery-scoped ``X-Request-ID`` plus pass-through ``traceparent``."""

    id: ClassVar[str] = "correlation"
    slot: ClassVar[PluginSlot] = PluginSlot.CORRELATION

    def __init__(self) -> None:
        self._fallback = CorrelationPlugin()

    def before_request(self, ctx: Any) -> None:
        state = _request_context.get()
        if state is None:
            self._fallback.before_request(ctx)
            return
        ctx.headers.set("X-Request-ID", state.request_id)
        if state.traceparent and is_valid_traceparent(state.traceparent):
            ctx.headers.set("traceparent", state.traceparent)

    def after_response(self, ctx: Any) -> None:
        state = _request_context.get()
        if state is not None:
            state.record_echo(ctx.request_id)

    def on_error(self, ctx: Any) -> None:
        state = _request_context.get()
        if state is not None:
            state.record_echo(getattr(ctx.error, "request_id", None) or ctx.request_id)
