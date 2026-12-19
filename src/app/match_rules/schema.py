"""Pydantic schema for YAML-based match rule definitions.

A rule YAML looks like:

    name: "Quick Start"
    description: "Search-then-match pipeline."
    nodes:
      source:
        type: track_source
      search:
        type: search
        config:
          fields:
            - search_title
            - search_artist
            - search_album
          max_results: 50
      match:
        type: match_composite
        config:
          strategies:
            - type: fuzzy
              title_threshold: 0.75
              title_weight: 0.6
              artist_weight: 0.4
            - type: album
              strategy: exact
          require_all: false
      output:
        type: match_output
    edges:
      - from: source
        to: search
      - from: search
        to: match
        source_handle: out
        target_handle: candidates
      - from: match
        to: output

Node keys are semantic (user-chosen) identifiers. Positions are never
stored in YAML — the auto-layout algorithm generates them at render time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

#: Node type identifier. Deliberately static (plain ``str``): this package
#: must not import the node registry (that would recreate the
#: ``match_rules <-> core`` import cycle). Save-time validation in
#: ``services.match_rules.validate_savable_rule`` checks every type against
#: ``NodeRegistry``, which stays the single source of truth.
NodeType = str


# ─── Per-node-type config schemas ─────────────────────────────────
#
# ``NodeDef.config`` stays a free-form dict at the schema layer (the canvas
# round-trips configs the UI produced), but every known node type has a
# typed config model here.  ``validator.py`` instantiates the model for a
# node's type at save time so out-of-range thresholds, unknown strategy or
# field enums, and unbounded ``max_results`` are rejected before a rule is
# persisted instead of silently mis-scoring (or crashing) at match time.
# Unknown extra keys are allowed: node handlers read ``self._config.get``
# defensively, and forward-compatible configs must not break older rules.


class _ConfigModel(BaseModel):
    model_config = {"extra": "allow"}


class SearchFieldsConfig(_ConfigModel):
    fields: list[Literal["search_title", "search_artist", "search_album"]] | None = None
    max_results: int | None = Field(default=None, ge=1, le=500)


class PlexSearchConfig(_ConfigModel):
    search_type: (
        Literal[
            "title_artist_album",
            "title_artist",
            "artist_album",
            "title_only",
            "artist_only",
            "artist_tracks",
            "album_only",
        ]
        | None
    ) = None
    max_results: int | None = Field(default=None, ge=1, le=500)


class FuzzyMatchConfig(_ConfigModel):
    title_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    title_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    artist_weight: float | None = Field(default=None, ge=0.0, le=1.0)


class AlbumMatchConfig(_ConfigModel):
    strategy: Literal["exact", "contains", "fuzzy"] | None = None
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class CompositeStrategyConfig(_ConfigModel):
    type: Literal["fuzzy", "album"]
    title_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    title_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    artist_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    strategy: Literal["exact", "contains", "fuzzy"] | None = None
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class CompositeMatchConfig(_ConfigModel):
    strategies: list[CompositeStrategyConfig] = Field(min_length=1)
    require_all: bool | None = None
    mode: Literal["sequential", "intersection"] | None = None


class TransformConfig(_ConfigModel):
    field: str | None = None
    target_field: str | None = None
    operation: (
        Literal[
            "lowercase",
            "uppercase",
            "trim",
            "replace",
            "regex_replace",
            "regex_match",
            "regex_extract",
            "contains",
            "split",
            "join",
            "substring",
        ]
        | None
    ) = None
    pattern: str | None = None
    replacement: str | None = None
    find: str | None = None
    substring: str | None = None
    delimiter: str | None = None
    group: int | None = Field(default=None, ge=0)
    start: int | None = Field(default=None, ge=0)
    end: int | None = None
    case_sensitive: bool | None = None


class SimilarityConfig(_ConfigModel):
    algorithm: Literal["exact", "substring", "jaccard", "token_sort"] | None = None


class ThresholdConfig(_ConfigModel):
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class FilterConfig(_ConfigModel):
    field: Literal["title", "artist_name", "album_name"] | None = None
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    substring_score: float | None = Field(default=None, ge=0.0, le=1.0)


class LogicOpConfig(_ConfigModel):
    operation: Literal["and", "or", "not", "if_else"] | None = None


# ─── Registry-derived capability tables ──────────────────────────
# The node registry (core.nodes) is the source of truth for every table
# below.  match_rules must not import core (enforced by
# tests/test_architecture_layers.py), so the registry cannot be read from
# here: instead ``sync_node_capabilities`` is called by the nodes package
# once autoload has registered every handler, replacing the tables in
# place (validator keeps references to these objects).  The literals below
# are the fallback used when only match_rules is imported (pure validator
# tests); tests/test_node_registry_contract.py asserts they equal the
# registry-derived values, so a forgotten entry fails CI instead of
# silently weakening validation.

#: Node type -> config model enforced by ``validator.py`` at save time.
NODE_CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "search": SearchFieldsConfig,
    "plex_search": PlexSearchConfig,
    "match_fuzzy": FuzzyMatchConfig,
    "match_album": AlbumMatchConfig,
    "match_composite": CompositeMatchConfig,
    "transform": TransformConfig,
    "similarity": SimilarityConfig,
    "threshold": ThresholdConfig,
    "filter": FilterConfig,
    "logic_op": LogicOpConfig,
}

#: Node types whose output can carry a candidate ``item_id``.  A
#: ``match_output`` with none of these among its ancestors can never emit a
#: match (``track_source -> match_output`` just echoes the source track).
CANDIDATE_PRODUCING_TYPES: set[str] = {
    "search",
    "plex_search",
    "match_fuzzy",
    "match_album",
    "match_composite",
}

#: Valid incoming edge handles per node type (save-time handle validity).
NODE_IN_HANDLES: dict[str, frozenset[str]] = {
    "track_source": frozenset(),
    "constant": frozenset(),
    "transform": frozenset({"in"}),
    "search": frozenset({"in"}),
    "plex_search": frozenset({"in"}),
    "match_fuzzy": frozenset({"candidates", "in", "reference"}),
    "match_album": frozenset({"candidates", "in", "reference"}),
    "match_composite": frozenset({"candidates", "in", "reference"}),
    "match_output": frozenset({"in"}),
    "similarity": frozenset({"a", "b", "in"}),
    "threshold": frozenset({"in"}),
    "filter": frozenset({"candidates", "in", "reference"}),
    "logic_op": frozenset({"a", "b", "in", "condition", "true", "false"}),
}

#: Valid outgoing edge handles per node type.
NODE_OUT_HANDLES: dict[str, frozenset[str]] = {
    node_type: (
        frozenset({"out", "true", "false"})
        if node_type == "logic_op"
        else frozenset()
        if node_type == "match_output"
        else frozenset({"out"})
    )
    for node_type in NODE_IN_HANDLES
}


def sync_node_capabilities(
    *,
    config_models: Mapping[str, type[BaseModel]],
    in_handles: Mapping[str, frozenset[str]],
    out_handles: Mapping[str, frozenset[str]],
    candidate_producing_types: Iterable[str],
) -> None:
    """Replace the capability tables with the values declared by the registry.

    Called by ``src.app.core.nodes`` after autoload.  The tables are mutated
    in place (never rebound) because ``validator.py` holds references to
    these exact objects.
    """
    NODE_CONFIG_MODELS.clear()
    NODE_CONFIG_MODELS.update(config_models)
    NODE_IN_HANDLES.clear()
    NODE_IN_HANDLES.update(in_handles)
    NODE_OUT_HANDLES.clear()
    NODE_OUT_HANDLES.update(out_handles)
    CANDIDATE_PRODUCING_TYPES.clear()
    CANDIDATE_PRODUCING_TYPES.update(candidate_producing_types)


class NodeDef(BaseModel):
    """A single node inside a rule canvas."""

    type: NodeType
    # Optional canvas display name, set by the rule editor's rename field.
    # Without a declared field Pydantic silently drops ``label`` on parse,
    # so a rename would vanish on the next save/load round-trip.
    label: str | None = Field(default=None, max_length=100)
    config: dict[str, Any] = Field(default_factory=dict)


class EdgeDef(BaseModel):
    """A directed edge connecting two nodes."""

    from_node: str = Field(alias="from", min_length=1)
    to_node: str = Field(alias="to", min_length=1)
    source_handle: str = Field(default="out", min_length=1)
    target_handle: str = Field(default="in", min_length=1)

    model_config = {"populate_by_name": True}


class RuleDefinition(BaseModel):
    """Complete YAML rule definition (no positions)."""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    nodes: dict[str, NodeDef]
    edges: list[EdgeDef]

    @field_validator("nodes")
    @classmethod
    def nodes_not_empty(cls, v: dict[str, NodeDef]) -> dict[str, NodeDef]:
        if not v:
            raise ValueError("A rule must define at least one node.")
        return v

    @model_validator(mode="after")
    def edge_endpoints_exist(self) -> RuleDefinition:
        node_ids = set(self.nodes.keys())
        for edge in self.edges:
            if edge.from_node not in node_ids:
                raise ValueError(
                    f"Edge references unknown source node '{edge.from_node}'. "
                    f"Available nodes: {sorted(node_ids)}"
                )
            if edge.to_node not in node_ids:
                raise ValueError(
                    f"Edge references unknown target node '{edge.to_node}'. "
                    f"Available nodes: {sorted(node_ids)}"
                )
        return self
