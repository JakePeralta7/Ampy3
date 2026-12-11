"""Explore provider plugin implementations.

Auto-imports all modules so that ``@register_explore_provider``
decorators in sub-modules fire on startup.
"""

from src.app.core.registry import autoload

autoload(__path__, __name__)
