"""Music platform source adapters.

All modules in this package are auto-imported so that ``@register_source``
decorators fire on startup.
"""

from src.app.core.registry import autoload

autoload(__path__, __name__)
