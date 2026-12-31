"""Application service container with dependency injection.

Manages singleton instances of external services (Celery, Valkey).
Provides factory functions for creating and retrieving service instances.
"""

import logging
from typing import TYPE_CHECKING, Any

from app.services.celery import CeleryService
from app.services.dashboard_realtime import (
    get_dashboard_subscriber,
    reset_dashboard_subscriber,
    start_dashboard_subscriber,
    stop_dashboard_subscriber,
)
from app.services.target import TargetService
from app.services.valkey import ValkeyService
from app.services.websocket_manager import get_websocket_manager, reset_websocket_manager

if TYPE_CHECKING:
    from app.services.match_rules import MatchRuleService
    from app.services.settings_service import SettingsService
    from app.services.sync_service import SyncService

logger = logging.getLogger(__name__)


def reset_services() -> None:
    """Reset all service instances (useful for testing)."""
    from app.core.clients import reset_clients
    from app.services.match_rules import reset_match_rule_service
    from app.services.settings_service import reset_settings_service
    from app.services.sync_service import reset_sync_service

    TargetService.reset()
    CeleryService.reset()
    ValkeyService.reset()
    reset_websocket_manager()
    reset_dashboard_subscriber()
    reset_clients()
    reset_settings_service()
    reset_match_rule_service()
    reset_sync_service()
    logger.info("All services reset")


def get_valkey_client() -> Any:
    """Dependency injection: Get Valkey client instance (lazy singleton)."""
    return ValkeyService.get_instance()


def get_ytmusic_client() -> Any:
    """Dependency injection: Get shared YouTube Music client (lazy singleton)."""
    from app.core.clients import get_ytmusic_client as _get

    return _get()


def get_deezer_client() -> Any:
    """Dependency injection: Get shared Deezer client (lazy singleton)."""
    from app.core.clients import get_deezer_client as _get

    return _get()


async def get_sync_target(target_id: str = "Plex") -> Any:
    """Get a sync target instance by ID.

    Returns a :class:`BaseTarget` implementation (e.g. ``PlexTarget``).
    Uses the target registry's registered factory to construct the target.
    Defaults to ``"Plex"`` for backward compatibility.

    Raises :class:`UnknownTargetError` (HTTP 422) for an unregistered id,
    instead of leaking the registry's ``KeyError`` as a 500.
    """
    from app.core.errors import UnknownTargetError

    try:
        return await TargetService.get_target_async(target_id)
    except KeyError as e:
        available = ", ".join(sorted(t["id"] for t in await list_sync_targets()))
        raise UnknownTargetError(
            f"Unknown target '{target_id}'. Available targets: {available or '(none)'}"
        ) from e


async def list_sync_targets() -> list[dict[str, Any]]:
    """Return all registered sync targets."""
    import app.core.targets  # noqa: F401
    from app.core.targets.registry import TargetRegistry

    return TargetRegistry.list_targets()


async def get_configured_targets() -> list[str]:
    """Return list of target IDs that have all required config in DB."""
    return await TargetService.get_configured_targets()


async def test_target_connection(target_id: str, config: dict[str, str]) -> tuple[bool, str | None]:
    """Test connectivity to a target with merged config (provided + DB fallback)."""
    return await TargetService.test_target_connection(target_id, config)


def get_settings_service() -> SettingsService:
    """Dependency injection: Get SettingsService instance (lazy singleton)."""
    from app.services.settings_service import get_settings_service as _get

    return _get()


def get_match_rule_service() -> MatchRuleService:
    """Dependency injection: Get MatchRuleService instance (lazy singleton)."""
    from app.services.match_rules import get_match_rule_service as _get

    return _get()


def get_sync_service() -> SyncService:
    """Dependency injection: Get SyncService instance (lazy singleton)."""
    from app.services.sync_service import get_sync_service as _get

    return _get()


__all__ = [
    "reset_services",
    "get_valkey_client",
    "get_ytmusic_client",
    "get_deezer_client",
    "get_sync_target",
    "list_sync_targets",
    "get_configured_targets",
    "test_target_connection",
    "get_settings_service",
    "get_match_rule_service",
    "get_sync_service",
    "get_websocket_manager",
    "get_dashboard_subscriber",
    "start_dashboard_subscriber",
    "stop_dashboard_subscriber",
    "reset_dashboard_subscriber",
    "reset_websocket_manager",
]
