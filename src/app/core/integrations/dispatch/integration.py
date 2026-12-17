"""Dispatch integration adapter: metadata, connection test and worker hooks."""

from __future__ import annotations

import logging
from typing import Any

from dispatch_client import DispatchClientError

from src.app.core.integrations.base import BaseIntegration, Capability
from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
from src.app.core.integrations.registry import register_integration

logger = logging.getLogger(__name__)


def _failure(code: str, message: str) -> dict[str, Any]:
    """Secret-free failure result shared by every error path."""
    return {
        "ok": False,
        "project_id": None,
        "project_name": None,
        "resolve_status": None,
        "statuses": [],
        "error_code": code,
        "error_message": message,
    }


def _project_name(data: Any) -> str | None:
    if data is None:
        return None
    if isinstance(data, dict):
        return data.get("name")
    return getattr(data, "name", None)


def _status_options(data: Any) -> list[dict[str, Any]]:
    items = getattr(data, "items", None)
    if items is None and isinstance(data, dict):
        items = data.get("items") or []
    options: list[dict[str, Any]] = []
    for item in items or []:
        category = getattr(item, "category", None)
        if category is None and isinstance(item, dict):
            category = item.get("category")
        options.append(
            {
                "id": getattr(item, "id", None) if not isinstance(item, dict) else item.get("id"),
                "name": getattr(item, "name", None)
                if not isinstance(item, dict)
                else item.get("name"),
                "category": str(category) if category is not None else "",
                "is_default": bool(
                    getattr(item, "is_default", False)
                    if not isinstance(item, dict)
                    else item.get("is_default", False)
                ),
            }
        )
    return options


@register_integration("dispatch")
class DispatchIntegration(BaseIntegration):
    """Dispatch task-board integration (the ``ampy3 -> dispatch`` edge)."""

    display_name = "Dispatch"
    config_model = DispatchConnectionConfig
    sensitive_keys = frozenset({"token"})
    capabilities = frozenset(
        {
            Capability.TEST_CONNECTION,
            Capability.RECONCILE_AFTER_SYNC,
            Capability.MANUAL_PUSH,
            Capability.TRACK_TASKS,
        }
    )

    @classmethod
    async def test_connection(cls, draft: DispatchConnectionConfig) -> dict[str, Any]:
        """Probe ``auth.me``, the project and its statuses; persist nothing."""
        from src.app.core.integrations.dispatch.client_factory import build_draft_client

        try:
            client = build_draft_client(draft, async_=True)
        except (ValueError, DispatchClientError) as exc:
            return _failure("configuration_error", str(exc))

        try:
            await client.execute("auth.me")
            project = await client.execute(
                "projects.get", path_params={"project_id": draft.project_id}
            )
            statuses = await client.execute(
                "statuses.list", path_params={"project_id": draft.project_id}
            )
        except DispatchClientError as exc:
            return _failure(exc.code or "dispatch_error", exc.message)
        except Exception as exc:  # noqa: BLE001 - report a safe summary, never raise
            return _failure("connection_failed", f"{type(exc).__name__}: {exc}")
        finally:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 - closing must not mask the result
                logger.debug("Failed to close Dispatch test client", exc_info=True)

        options = _status_options(statuses.data)
        resolve_status = next(
            (option for option in options if option["id"] == draft.resolve_status_id), None
        )
        return {
            "ok": True,
            "project_id": draft.project_id,
            "project_name": _project_name(project.data),
            "resolve_status": resolve_status,
            "statuses": options,
            "error_code": None,
            "error_message": None,
        }
