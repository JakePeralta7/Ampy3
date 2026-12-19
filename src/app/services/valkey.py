"""Valkey/Redis cache service."""

import logging
from typing import Any

import valkey as valkey_sync
import valkey.asyncio as valkey_async

from src.app.services.base import ServiceBase
from src.app.settings_context import current_settings

logger = logging.getLogger(__name__)

# NOTE (Task 13): the ``config:fingerprint`` Valkey key and its Lua
# check-and-set script were removed. Nothing read that key: the worker
# compares DB-derived fingerprints against its own in-process record
# (services/target.py, worker/tasks.py), and the web process only ever
# wrote it. Keeping the write would also have masked DB changes from any
# future reader comparing against Valkey.

# Lua script for an atomic fixed-window rate limit.
# INCR and EXPIRE must happen in the same round trip: if the process died
# between them the counter would keep its value forever and the client would
# stay blocked for good. The window is only (re)armed when the counter is
# created, so it does not slide on every hit.
RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


class ValkeyService(ServiceBase):
    """Service for managing Valkey/Redis client instances.

    Provides two singleton clients:
    * ``get_instance()`` — async ``valkey.asyncio.Valkey`` (for FastAPI)
    * ``get_sync_instance()`` — sync ``valkey.Valkey`` (for Celery workers)

    The sync client is not bound to any event loop, so it works correctly
    when used inside ``asyncio.run()`` calls that create temporary loops.
    """

    _instance: Any = None
    _sync_instance: Any = None

    @classmethod
    def create(cls) -> valkey_async.Valkey:
        url = current_settings().celery_broker_url.replace("redis://", "valkey://")
        instance = valkey_async.from_url(url, decode_responses=True)
        logger.debug("Valkey async client initialized")
        return instance

    @classmethod
    def get_sync_instance(cls) -> valkey_sync.Valkey:
        if cls._sync_instance is None:
            url = current_settings().celery_broker_url.replace("redis://", "valkey://")
            cls._sync_instance = valkey_sync.from_url(url, decode_responses=True)
            logger.debug("Valkey sync client initialized")
        return cls._sync_instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None
        cls._sync_instance = None
        logger.info("Reset ValkeyService")
