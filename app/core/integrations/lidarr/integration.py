"""Lidarr integration adapter: global connection metadata and draft test."""

from __future__ import annotations

from typing import Any

from app.core.integrations.base import BaseIntegration, Capability
from app.core.integrations.lidarr.config import LidarrConnectionConfig, LidarrProbeConfig
from app.core.integrations.lidarr.gateway import LidarrGateway, LidarrGatewayError
from app.core.integrations.registry import register_integration


def _failure(code: str, message: str) -> dict[str, Any]:
    """Secret-free failure result (additive fields left at schema defaults)."""
    return {
        "ok": False,
        "project_id": None,
        "project_name": None,
        "resolve_status": None,
        "statuses": [],
        "error_code": code,
        "error_message": message,
        "server_version": None,
        "instance_name": None,
        "root_folders": [],
        "quality_profiles": [],
        "metadata_profiles": [],
    }


@register_integration("lidarr")
class LidarrIntegration(BaseIntegration):
    """Lidarr global-server integration (the ``ampy3 -> lidarr`` edge)."""

    display_name = "Lidarr"
    scope = "global"
    config_model = LidarrConnectionConfig
    sensitive_keys = frozenset({"api_key"})
    capabilities = frozenset(
        {
            Capability.TEST_CONNECTION,
            Capability.MANUAL_PUSH,
            Capability.PREVIEW_PUSH,
        }
    )
    test_event = "connection_tested"

    @classmethod
    def validate_test_draft(cls, merged: dict[str, Any]) -> LidarrProbeConfig:
        """Draft tests only need URL/key/network flags (folders come from the test)."""
        return LidarrProbeConfig.model_validate(merged)

    @classmethod
    async def test_connection(cls, draft: LidarrProbeConfig) -> dict[str, Any]:
        """Probe system status, root folders and profiles; persist nothing."""
        api_key = draft.api_key.get_secret_value().strip() if draft.api_key else ""
        if not api_key:
            return _failure("config_error", "A Lidarr API key is required.")
        try:
            async with LidarrGateway(draft, api_key) as gateway:
                metadata = await gateway.probe()
        except LidarrGatewayError as exc:
            return _failure(exc.code, exc.message)
        except Exception:  # noqa: BLE001 - report a safe summary, never raise or echo input
            return _failure("transient_error", "The Lidarr connection test failed.")
        return {
            "ok": True,
            "project_id": None,
            "project_name": None,
            "resolve_status": None,
            "statuses": [],
            "error_code": None,
            "error_message": None,
            **metadata,
        }
