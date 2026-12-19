"""Readiness evaluation for the ``/readyz`` and ``/health/ready`` probes.

Owns the bounded database leg that used to live inline in ``main.py``. The
route only resolves the service, calls it and serializes the result; the
probes are resolved from ``app.state`` (injected at composition time), so
tests substitute one seam instead of monkeypatching database-module
internals. Every leg is bounded by a hard timeout and never raises:
``CancelledError`` is a ``BaseException`` and deliberately propagates.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: Hard bound on one readiness leg; a leg that misses it counts as
#: unavailable (503), never as a raise.
READY_TIMEOUT_SECONDS: float = 2.0

# Closed status literals reported under ``checks.database``.
OK = "ok"
UNAVAILABLE = "unavailable"
NOT_CONFIGURED = "not_configured"


class HealthProbes(Protocol):
    """Readiness legs; each resolves to one of the closed status literals."""

    async def database(self) -> str: ...


class DatabaseProbe:
    """Adapter over an async engine resolved at check time.

    The engine is read through a zero-argument getter on every check, never
    captured at import: startup may rebuild the engine in place when stored
    pool/statement timeouts differ from the bootstrap defaults.
    """

    def __init__(self, engine_getter: Callable[[], Any]) -> None:
        self._engine_getter = engine_getter

    async def database(self) -> str:
        from sqlalchemy import text

        engine = self._engine_getter()
        if engine is None:
            return NOT_CONFIGURED
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return OK


class ReadinessService:
    """Evaluates injected probes under a hard per-leg timeout."""

    def __init__(
        self,
        probes: HealthProbes,
        *,
        timeout: float = READY_TIMEOUT_SECONDS,
    ) -> None:
        self._probes = probes
        self._timeout = timeout

    @property
    def timeout(self) -> float:
        return self._timeout

    async def database_status(self) -> str:
        """The database leg, degraded to ``unavailable`` on timeout or error."""
        try:
            return await asyncio.wait_for(self._probes.database(), timeout=self._timeout)
        except TimeoutError:
            logger.warning("Readiness probe timed out after %ss", self._timeout)
            return UNAVAILABLE
        except Exception as exc:  # noqa: BLE001 - readiness must never raise
            logger.error("Readiness probe failed: %s", exc, exc_info=True)
            return UNAVAILABLE


def default_readiness_service() -> ReadinessService:
    """Build the production service over the process-wide async engine."""
    from src.app import db as db_module

    return ReadinessService(DatabaseProbe(lambda: db_module.async_engine))


def get_readiness_service(app: Any) -> ReadinessService:
    """Resolve *app*'s readiness service, defaulting when the lifespan did not run."""
    service = getattr(app.state, "readiness_service", None)
    if service is not None:
        return service
    return default_readiness_service()
