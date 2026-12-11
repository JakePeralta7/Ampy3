"""Node-graph node handler abstractions.

Importing this package auto-imports all handler submodules so that
every ``@register_node`` decorator runs and populates the registry.
"""

from src.app.core.nodes.base import (  # noqa: F401
    NodeConfig,
    NodeHandlerBase,
    NodeInputs,
    NodeOutputs,
)
from src.app.core.nodes.registry import NodeRegistry  # noqa: F401
from src.app.core.registry import autoload

autoload(__path__, __name__)
