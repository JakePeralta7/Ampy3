"""Node handler registry with OOP registration pattern."""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from typing import TYPE_CHECKING

from src.app.core.nodes.base import NodeConfig, NodeHandlerBase, NodeInputs, NodeOutputs
from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.models import TrackMetadata
    from src.app.core.targets.base import BaseTarget


class NodeRegistry(TypeRegistry[NodeHandlerBase]):
    """Central registry of node handler classes.

    Node types self-register via the ``@register_node`` decorator.
    """

    label = "node type"

    @classmethod
    def create(cls, node_type: str, config: NodeConfig) -> NodeHandlerBase:
        """Create a handler instance for *node_type* with the given config."""
        return cls.get(node_type)(config)

    @classmethod
    def list_nodes(cls) -> list[dict[str, str]]:
        """Return metadata for all registered node types, sorted by type.

        Registration order follows ``autoload``'s filesystem traversal, so
        sort here to keep the API response deterministic.
        """
        return [
            {"type": node_type, "name": node_class.__name__}
            for node_type, node_class in sorted(cls.items())
        ]


def register_node(
    node_type: str,
    node_class: type[NodeHandlerBase] | None = None,
) -> type[NodeHandlerBase] | Callable[[type[NodeHandlerBase]], type[NodeHandlerBase]]:
    """Decorator or direct call to register a node handler class.

    Usage as decorator::

        @register_node("search")
        class SearchNode(NodeHandlerBase):
            ...

    Usage as direct call::

        register_node("search", SearchNode)
    """
    if node_class is not None:
        bind_id(node_class, node_type, "node_type")
        NodeRegistry.register(node_type, node_class)
        return node_class

    def decorator(cls: type[NodeHandlerBase]) -> type[NodeHandlerBase]:
        bind_id(cls, node_type, "node_type")
        NodeRegistry.register(node_type, cls)
        return cls

    return decorator


def get_registered_types() -> list[str]:
    """Return sorted list of all registered node type strings."""
    return NodeRegistry.ids()


def build_node_type_literal() -> type:
    """Build a ``Literal`` type from all registered node types.

    Must be called **after** all handler submodules have been imported.
    Returns a ``Literal["type_a", "type_b", ...]`` union.
    """
    from typing import Literal

    types = get_registered_types()
    if not types:
        return str  # type: ignore[return-value]
    return Literal[tuple(types)]  # type: ignore[misc]


# ─── Target Context ───────────────────────────────────────────

current_target: contextvars.ContextVar[BaseTarget | None] = contextvars.ContextVar(
    "current_target",
    default=None,
)


def get_current_target() -> BaseTarget:
    """Get the sync target for the current execution context.

    Node handlers call this instead of importing a specific target client.
    Raises ``RuntimeError`` if no target is set.
    """
    target = current_target.get()
    if target is None:
        raise RuntimeError(
            "No sync target available. Ensure NodeGraphExecutor receives a BaseTarget."
        )
    return target
