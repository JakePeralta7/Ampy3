"""Optional external-system integrations (Dispatch, ...).

All modules in this package -- including the per-integration subpackages --
are auto-imported so that ``@register_integration`` decorators fire on first
import, exactly like the sync-target and playlist-source domains.
"""

from src.app.core.integrations.base import BaseIntegration, Capability
from src.app.core.integrations.registry import IntegrationRegistry, register_integration
from src.app.core.registry import autoload

autoload(__path__, __name__)

__all__ = [
    "BaseIntegration",
    "Capability",
    "IntegrationRegistry",
    "register_integration",
]
