"""Sync target adapters for media servers (Plex, Jellyfin, Navidrome, etc.).

All modules in this package are auto-imported so that ``@register_target``
decorators fire on startup.
"""

from src.app.core.registry import autoload
from src.app.core.targets.base import BaseTarget  # noqa: F401
from src.app.core.targets.registry import TargetRegistry, register_target  # noqa: F401

# Import every module *and* subpackage: targets are often packages (``plex/``,
# ``jellyfin/``), and skipping them leaves the registry empty.
autoload(__path__, __name__)
