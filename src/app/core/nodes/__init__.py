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


def _sync_match_rule_schema() -> None:
    """Push the registry's capability contract into match_rules' tables.

    match_rules cannot import core (no import cycle), so this one-way push
    is how NODE_CONFIG_MODELS, CANDIDATE_PRODUCING_TYPES and the handle
    tables stay derived from the registry instead of duplicating it.
    """
    from src.app.match_rules.schema import sync_node_capabilities

    capabilities = NodeRegistry.capability_map()
    sync_node_capabilities(
        config_models={
            node_type: caps.config_model
            for node_type, caps in capabilities.items()
            if caps.config_model is not None
        },
        in_handles={node_type: caps.in_handles for node_type, caps in capabilities.items()},
        out_handles={node_type: caps.out_handles for node_type, caps in capabilities.items()},
        candidate_producing_types=NodeRegistry.types_producing_candidates(),
    )


_sync_match_rule_schema()
