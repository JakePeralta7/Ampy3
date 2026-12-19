"""Node handler registry with OOP registration pattern."""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.app.core.nodes.base import NodeConfig, NodeHandlerBase, NodeInputs, NodeOutputs
from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.models import TrackMetadata
    from src.app.core.targets.base import BaseTarget


@dataclass(frozen=True)
class NodeCapabilities:
    """Aggregated capability contract for one registered node type."""

    config_model: type[Any] | None
    in_handles: frozenset[str]
    out_handles: frozenset[str]
    emits_match: bool
    produces_candidates: bool
    accepts_reference: bool


class NodeRegistry(TypeRegistry[NodeHandlerBase]):
    """Central registry of node handler classes.

    Node types self-register via the `@register_node` decorator. Each
    handler's capability attributes (see ``NodeHandlerBase``) are exposed
    here so schema tables, the match executor and the API metadata all read
    one source instead of keeping their own type lists.
    """

    label = "node type"

    @classmethod
    def create(cls, node_type: str, config: NodeConfig) -> NodeHandlerBase:
        """Create a handler instance for *node_type* with the given config."""
        return cls.get(node_type)(config)

    @classmethod
    def capabilities(cls, node_type: str) -> NodeCapabilities:
        """Return the capability contract declared by *node_type*'s handler."""
        handler = cls.get(node_type)
        return NodeCapabilities(
            config_model=handler.config_model,
            in_handles=frozenset(handler.in_handles),
            out_handles=frozenset(handler.out_handles),
            emits_match=bool(handler.emits_match),
            produces_candidates=bool(handler.produces_candidates),
            accepts_reference=bool(handler.accepts_reference),
        )

    @classmethod
    def capability_map(cls) -> dict[str, NodeCapabilities]:
        """Return capabilities for every registered type, sorted by type."""
        return {node_type: cls.capabilities(node_type) for node_type in cls.ids()}

    @classmethod
    def types_emitting_match(cls) -> frozenset[str]:
        """Node types whose output is collected as a match."""
        return frozenset(t for t, c in cls.capability_map().items() if c.emits_match)

    @classmethod
    def types_producing_candidates(cls) -> frozenset[str]:
        """Node types whose output can carry candidates with an `item_id`."""
        return frozenset(t for t, c in cls.capability_map().items() if c.produces_candidates)

    @classmethod
    def types_accepting_reference(cls) -> frozenset[str]:
        """Node types that expose a `reference` input handle."""
        return frozenset(t for t, c in cls.capability_map().items() if c.accepts_reference)

    @classmethod
    def config_models(cls) -> dict[str, type[Any]]:
        """Node type -> config model for handlers that declare one."""
        return {
            node_type: caps.config_model
            for node_type, caps in cls.capability_map().items()
            if caps.config_model is not None
        }

    @classmethod
    def list_nodes(cls) -> list[dict[str, Any]]:
        """Return metadata for all registered node types, sorted by type.

        Registration order follows ``autoload``'s filesystem traversal, so
        sort here to keep the API response deterministic.
        """
        nodes: list[dict[str, Any]] = []
        for node_type, caps in cls.capability_map().items():
            node_class = cls.get(node_type)
            nodes.append(
                {
                    "type": node_type,
                    "name": node_class.__name__,
                    "in_handles": sorted(caps.in_handles),
                    "out_handles": sorted(caps.out_handles),
                    "emits_match": caps.emits_match,
                    "produces_candidates": caps.produces_candidates,
                    "accepts_reference": caps.accepts_reference,
                    "config_schema": (
                        caps.config_model.model_json_schema()
                        if caps.config_model is not None
                        else None
                    ),
                }
            )
        return nodes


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
        _validate_capabilities(node_class)
        bind_id(node_class, node_type, "node_type")
        NodeRegistry.register(node_type, node_class)
        return node_class

    def decorator(cls: type[NodeHandlerBase]) -> type[NodeHandlerBase]:
        _validate_capabilities(cls)
        bind_id(cls, node_type, "node_type")
        NodeRegistry.register(node_type, cls)
        return cls

    return decorator


def _validate_capabilities(node_class: type[NodeHandlerBase]) -> None:
    """Reject contradictory capability declarations at import time."""
    if node_class.accepts_reference and "reference" not in node_class.in_handles:
        raise ValueError(
            f"{node_class.__name__}.accepts_reference=True but 'reference' is not in in_handles"
        )
    if node_class.config_model is not None and not hasattr(
        node_class.config_model, "model_json_schema"
    ):
        raise ValueError(
            f"{node_class.__name__}.config_model must be a Pydantic model, "
            f"got {node_class.config_model!r}"
        )


def get_registered_types() -> list[str]:
    """Return sorted list of all registered node type strings."""
    return NodeRegistry.ids()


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
