"""Integration registry: id-keyed adapter classes with import-time registration."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.integrations.base import BaseIntegration


class IntegrationRegistry(TypeRegistry["BaseIntegration"]):
    """Central registry of external-system integration adapters.

    Adapters self-register via the ``@register_integration`` decorator; the
    package ``__init__`` auto-loads every module so registration happens on
    first import.
    """

    label = "integration"


def register_integration(
    integration_id: str,
) -> Callable[[type[BaseIntegration]], type[BaseIntegration]]:
    """Decorator registering an integration adapter under *integration_id*.

    Usage::

        @register_integration("dispatch")
        class DispatchIntegration(BaseIntegration):
            display_name = "Dispatch"
            ...
    """

    def decorator(cls: type[BaseIntegration]) -> type[BaseIntegration]:
        bind_id(cls, integration_id, "integration_id")
        IntegrationRegistry.register(integration_id, cls)
        return cls

    return decorator
