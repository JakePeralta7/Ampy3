"""Secret-free observability plugin for Dispatch client calls.

The plugin logs only the operation id, HTTP status, Dispatch request id and
attempt count. It never reads headers, bodies or the bearer token, so audit
trails cannot leak credentials.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from dispatch_client import Plugin, PluginSlot

logger = logging.getLogger(__name__)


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
