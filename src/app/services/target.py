"""Target service — singleton lifecycle for sync targets."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.app.services.base import ServiceBase
from src.app.services.config_fingerprint import _config_fingerprint
from src.app.worker.session import _worker_loop

logger = logging.getLogger(__name__)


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

    @classmethod
    def create(cls) -> Any:
        raise NotImplementedError("Use get_target_async() for TargetService")

    @classmethod
    async def create_async(cls) -> Any:
        raise NotImplementedError("Use get_target_async() for TargetService")

    @classmethod
    async def get_target_async(cls, target_id: str) -> Any:
        """Get or create a sync target instance by ID.

        Uses the target registry's factory to construct the target from DB config.
        Returns a :class:`BaseTarget` implementation (e.g. ``PlexTarget``).
        """
        if target_id in cls._instances:
            return cls._instances[target_id]

        async with cls._lock:
            if target_id in cls._instances:
                return cls._instances[target_id]

            import src.app.core.targets  # noqa: F401 — trigger registrations
            from src.app.core.targets.registry import TargetRegistry

            TargetRegistry.get(target_id)  # validate target_id exists
            factory = TargetRegistry.get_factory(target_id)
            instance = await factory()
            cls._instances[target_id] = instance
            logger.info("Created and cached %s target instance", target_id)
            return instance

    @classmethod
    async def get_configured_targets(cls) -> list[str]:
        """Return list of target IDs that have all required config in DB."""
        from sqlalchemy import select

        import src.app.core.targets  # noqa: F401 — trigger registrations
        from src.app.core.targets.registry import TargetRegistry
        from src.app.db import AsyncSessionLocal
        from src.app.models import Config

        configured = []
        for target_id in TargetRegistry._targets:
            factory_class = TargetRegistry.get_factory_class(target_id)
            # A target registered with a bare callable declares no required
            # config; it is always considered available.
            required_keys = factory_class.REQUIRED_KEYS if factory_class else []
            async with AsyncSessionLocal() as session:
                stmt = select(Config).where(Config.key.in_(required_keys))
                result = await session.execute(stmt)
                rows = {row.key: row.value for row in result.scalars().all()}
            # Check all required keys present and non-empty
            if all(rows.get(k, "").strip() for k in required_keys):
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
        from sqlalchemy import select

        import src.app.core.targets  # noqa: F401 — trigger registrations
        from src.app.core.targets.registry import TargetRegistry
        from src.app.db import AsyncSessionLocal
        from src.app.models import Config
        from src.app.services.crypto import decrypt_token

        # Validate target exists
        try:
            TargetRegistry.get(target_id)
        except KeyError:
            return False, f"Unknown target: {target_id}"

        factory = TargetRegistry.get_factory_class(target_id)
        if factory is None:
            return False, f"Target '{target_id}' does not expose a configurable factory"

        # Load existing DB config for fallback
        expected_keys = factory.REQUIRED_KEYS
        async with AsyncSessionLocal() as db:
            result = await db.execute(select(Config).where(Config.key.in_(expected_keys)))
            db_config = {}
            for row in result.scalars().all():
                value = row.value
                if row.key in factory.SENSITIVE_KEYS:
                    value = decrypt_token(value)
                db_config[row.key] = value

        # Merge: provided values take precedence, empty strings fall back to DB
        merged = {k: (config.get(k, "") or db_config.get(k, "")) for k in expected_keys}

        # Validate all required keys present
        missing = [k for k in expected_keys if not merged.get(k, "").strip()]
        if missing:
            return False, f"Missing required config: {', '.join(missing)}"

        # Build target instance from merged config
        try:
            target = factory.target_class(**factory._build_kwargs(merged))
            await target.test_connection()
            await target.close()
            return True, None
        except Exception as exc:
            logger.warning("Target test failed for %s: %s", target_id, exc)
            return False, str(exc)

    @classmethod
    def reset(cls) -> None:
        """Close cached target instances and clear the cache.

        Safe to call from both sync and async contexts: when an event loop is
        running the cleanup is scheduled in the background; otherwise it runs
        on the worker's persistent loop.
        """
        instances = list(cls._instances.values())
        cls._instances.clear()
        cls._processed_fp = None

        async def _close_all() -> None:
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

        async def _update_fingerprint() -> None:
            from src.app.services.valkey import ValkeyService

            fp = await asyncio.to_thread(_config_fingerprint)
            await ValkeyService.check_and_update_fingerprint(fp)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Sync context (e.g., Celery task) — use worker's persistent loop
            loop = _worker_loop()
            future = asyncio.run_coroutine_threadsafe(_close_all(), loop)
            future.result(timeout=30)
            # Update fingerprint on worker loop
            future2 = asyncio.run_coroutine_threadsafe(_update_fingerprint(), loop)
            future2.result(timeout=30)
        else:
            # Async context (e.g., FastAPI) — run directly on current loop
            task = asyncio.create_task(_close_all())
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            asyncio.create_task(_update_fingerprint())

        logger.info("Reset %d target instance(s)", len(instances))
