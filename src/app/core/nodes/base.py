"""Abstract base class for node-graph node handlers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from src.app.core.models import TrackMetadata

NodeConfig = dict[str, Any]
NodeInputs = dict[str, Any]
NodeOutputs = dict[str, Any]


class NodeHandlerBase(ABC):
    """Base class for all node handlers.

    Each concrete handler stores its YAML config at construction time
    and implements :meth:`execute` with only ``track`` and ``inputs``.
    """

    node_type: ClassVar[str]
    """Machine-readable type string, e.g. ``"search"`` or ``"compare"``."""

    # ── Capability contract ──────────────────────────────────────
    # Declared by each handler (or defaulted here) and aggregated by
    # NodeRegistry, which is the single source of truth for the schema
    # tables in match_rules/schema.py (they are synced from the registry
    # when the nodes package finishes autoloading) and for the executor
    # behaviour in core/services/matcher.py.

    config_model: ClassVar[type[Any] | None] = None
    """Pydantic model validating this node type's YAML config, if any."""

    in_handles: ClassVar[frozenset[str]] = frozenset()
    """Accepted incoming edge handles (empty for source nodes)."""

    out_handles: ClassVar[frozenset[str]] = frozenset({"out"})
    """Produced outgoing edge handles (empty for terminal nodes)."""

    emits_match: ClassVar[bool] = False
    """True when ``out`` can carry a matched candidate (emitted as a match)."""

    produces_candidates: ClassVar[bool] = False
    """True when ``out`` can carry candidates with a target ``item_id``."""

    accepts_reference: ClassVar[bool] = False
    """True when a ``reference`` handle can feed this node."""

    def __init__(self, config: NodeConfig) -> None:
        self._config = config

    @abstractmethod
    async def execute(
        self,
        track: TrackMetadata,
        inputs: NodeInputs,
    ) -> NodeOutputs:
        """Run the node logic and return outputs keyed by source handle."""
        ...

    async def __call__(
        self,
        track: TrackMetadata,
        inputs: NodeInputs,
    ) -> NodeOutputs:
        return await self.execute(track, inputs)
