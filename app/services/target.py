"""Target service — singleton lifecycle for sync targets."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app.services.async_bridge import run_coroutine
from app.services.base import ServiceBase
from app.services.config_fingerprint import _config_fingerprint

logger = logging.getLogger(__name__)

# How often ``get_target_async`` re-derives the config fingerprint from the
# DB. The fingerprint query is one small indexed read, but doing it on
# every target lookup would put a DB round trip on hot paths; the TTL
# bounds staleness of the self-check to a few seconds in exchange.
_FINGERPRINT_CHECK_TTL_SECONDS = 10.0


class TargetService(ServiceBase):
    """Service for managing sync target instances (async initialization).

    Constructed target instances are cached per ``target_id`` for the process
    lifetime, so repeated lookups reuse a single HTTP client instead of leaking
    a new one on every call. ``reset()`` closes and drops the cache (called
    when target settings change and from ``reset_services()``).
    """

    _instances: dict[str, Any] = {}
    _lock: asyncio.Lock = asyncio.Lock()
    # Last config fingerprint the worker has already rebuilt its target cache
    # for. The worker compares against this instead of the Valkey fingerprint
    # because the web process writes that key on every settings change, which
    # would otherwise mask config changes from the worker's own reads.
    _processed_fp: str | None = None
    # Fingerprint the cached instances were built under, and when it was
    # last re-derived. ``get_target_async`` self-checks against these so a
    # missed explicit ``reset()`` (or a direct DB config write) still drops
    # stale instances instead of serving them indefinitely.
    _cached_fp: str | None = None
    _fp_last_checked: float = 0.0

    @classmethod
    def create(cls) -> Any:
        raise NotImplementedError("Use get_target_async() for TargetService")

    @classmethod
    async def create_async(cls) -> Any:
        raise NotImplementedError("Use get_target_async() for TargetService")

    @classmethod
    async def _current_fingerprint(cls) -> str | None:
        """Derive the current fingerprint off-loop; ``None`` when unavailable."""
        try:
            return await asyncio.to_thread(_config_fingerprint)
        except Exception as exc:  # noqa: BLE001 - self-check must fail open
            logger.debug("Target fingerprint self-check failed (keeping cache): %s", exc)
            return None

    @classmethod
    async def _self_check_fingerprint(cls) -> None:
        """Drop cached instances when the target config fingerprint changed.

        Throttled to ``_FINGERPRINT_CHECK_TTL_SECONDS`` between DB reads and
        fail-open: when the fingerprint cannot be derived (DB unreachable)
        the existing cache is kept rather than breaking target lookups.
        """
        if not cls._instances:
            return
        now = time.monotonic()
        if (
            cls._cached_fp is not None
            and now - cls._fp_last_checked < _FINGERPRINT_CHECK_TTL_SECONDS
        ):
            return
        fp = await cls._current_fingerprint()
        cls._fp_last_checked = time.monotonic()
        if fp is None:
            return
        if cls._cached_fp is None:
            cls._cached_fp = fp
            return
        if fp == cls._cached_fp:
            return
        logger.info("Target config fingerprint changed — rebuilding cached target instances")
        instances: list[Any] = []
        async with cls._lock:
            if cls._cached_fp == fp:
                return
            instances = list(cls._instances.values())
            cls._instances.clear()
            cls._cached_fp = fp
            cls._processed_fp = None
        for instance in instances:
            close = getattr(instance, "close", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:  # noqa: BLE001 - close must not mask the rebuild
                logger.debug(
                    "Failed to close stale cached target instance: %s",
                    getattr(instance, "target_id", "?"),
                )

    @classmethod
    async def get_target_async(cls, target_id: str) -> Any:
        """Get or create a sync target instance by ID.

        Uses the target registry's factory to construct the target from DB config.
        Returns a :class:`BaseTarget` implementation (e.g. ``PlexTarget``).
        Refreshes the trusted-CA TLS context first (dropping cached targets
        when it changed), then validates a cached instance against the config
        fingerprint (see :meth:`_self_check_fingerprint`) so config changes
        made without an explicit :meth:`reset` are still picked up.
        """
        from app.services.trusted_cas import refresh_tls_context_and_reset_targets

        await refresh_tls_context_and_reset_targets()
        if target_id in cls._instances:
            await cls._self_check_fingerprint()
            if target_id in cls._instances:
                return cls._instances[target_id]

        async with cls._lock:
            if target_id in cls._instances:
                return cls._instances[target_id]

            import app.core.targets  # noqa: F401 — trigger registrations
            from app.core.targets.registry import TargetRegistry

            TargetRegistry.get(target_id)  # validate target_id exists
            factory = TargetRegistry.get_factory(target_id)
            instance = await factory()
            cls._instances[target_id] = instance
            if cls._cached_fp is None:
                cls._cached_fp = await cls._current_fingerprint()
                cls._fp_last_checked = time.monotonic()
            logger.info("Created and cached %s target instance", target_id)
            return instance

    @classmethod
    async def get_configured_targets(cls) -> list[str]:
        """Return list of target IDs that have all required config in DB.

        Goes through each factory's shared loader (``is_configured``) so
        decryption failures map uniformly to "not configured" instead of a
        500 — the same semantics ``create()`` and connection tests apply.
        """
        import app.core.targets  # noqa: F401 — trigger registrations
        from app.core.targets.registry import TargetRegistry

        configured = []
        for target_id in TargetRegistry.ids():
            factory_class = TargetRegistry.get_factory_class(target_id)
            # A target registered with a bare callable declares no required
            # config; it is always considered available.
            if factory_class is None or await factory_class.is_configured():
                configured.append(target_id)
        return configured

    @classmethod
    async def test_target_connection(
        cls, target_id: str, config: dict[str, str]
    ) -> tuple[bool, str | None]:
        """Test connectivity to a target with merged config (provided + DB fallback).

        Args:
            target_id: Target identifier (e.g., "Plex", "Jellyfin")
            config: Transient config from request (may be partial)

        Returns:
            Tuple of (success: bool, error_message: str | None)
        """
        import app.core.targets  # noqa: F401 — trigger registrations
        from app.core.errors import TargetNotConfiguredError
        from app.core.targets.registry import TargetRegistry

        # Validate target exists (only this lookup maps to "unknown target")
        try:
            TargetRegistry.get(target_id)
        except KeyError:
            return False, f"Unknown target: {target_id}"

        factory = TargetRegistry.get_factory_class(target_id)
        if factory is None:
            return False, f"Target '{target_id}' does not expose a configurable factory"

        from app.services.trusted_cas import refresh_tls_context_and_reset_targets

        await refresh_tls_context_and_reset_targets()

        # Shared loader: DB fallback + decrypt, with provided values winning.
        # Decryption/missing-config failures are reported as a failed test
        # (False, message), never raised as a 500.
        try:
            merged = await factory.load_config(overrides=config)
            factory._validate_config(merged)
        except TargetNotConfiguredError as exc:
            return False, str(exc)
        except Exception as exc:  # noqa: BLE001 - uniform failure reporting
            logger.warning("Target config load failed for %s: %s", target_id, exc)
            return False, str(exc)

        # Build target instance from merged config
        target = None
        try:
            target = factory.target_class(**factory._build_kwargs(merged))
            await target.test_connection()
            return True, None
        except Exception as exc:
            logger.warning("Target test failed for %s: %s", target_id, exc)
            return False, str(exc)
        finally:
            if target is not None:
                try:
                    await target.close()
                except Exception:  # noqa: BLE001 - close must not mask the result
                    logger.debug("Failed to close test target %s", target_id, exc_info=True)

    @classmethod
    async def _close_instances(cls, instances: list[Any]) -> None:
        for instance in instances:
            close = getattr(instance, "close", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:
                logger.exception(
                    "Failed to close cached target instance: %s",
                    getattr(instance, "target_id", "?"),
                )

    @classmethod
    async def areset_instances(cls) -> None:
        """Drop and await-close cached target instances (TLS trust change)."""
        async with cls._lock:
            instances = list(cls._instances.values())
            cls._instances.clear()
        if not instances:
            return
        await cls._close_instances(instances)
        logger.info("Invalidated %d target instance(s) after TLS trust change", len(instances))

    @classmethod
    def reset_instances(cls) -> None:
        """Drop cached target instances synchronously (worker TLS refresh)."""
        instances = list(cls._instances.values())
        cls._instances.clear()
        if not instances:
            return
        run_coroutine(cls._close_instances(instances))
        logger.info("Invalidated %d target instance(s) after TLS trust change", len(instances))

    @classmethod
    def reset(cls) -> None:
        """Close cached target instances and clear the cache.

        Safe to call from both sync and async contexts: when an event loop is
        running the cleanup is scheduled in the background; otherwise it runs
        on the worker's persistent loop.
        """
        cls.reset_instances()
        cls._processed_fp = None
        cls._cached_fp = None
        cls._fp_last_checked = 0.0

        # NOTE (Task 13): reset no longer writes a Valkey
        # ``config:fingerprint`` key — nothing ever read it (the worker
        # derives fingerprints from the DB itself), and the write could
        # only mask changes from a future reader. Invalidation is purely
        # the in-process cache drop above plus the fingerprint self-check
        # in ``get_target_async``.
        #
        # The event-loop bridge is services.async_bridge, not this service:
        # TargetService only states that the closes must run on *some* loop.
