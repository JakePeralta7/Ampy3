"""Comparison and best-match selection node handlers using MatchStrategy."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from src.app.core.matching.candidate import TrackCandidate
from src.app.core.matching.strategies import (
    AlbumMatch,
    CompositeMatch,
    FuzzyTitleArtistMatch,
)
from src.app.core.models import TrackMetadata
from src.app.core.nodes.base import NodeHandlerBase, NodeInputs, NodeOutputs
from src.app.core.nodes.registry import register_node
from src.app.match_rules.schema import AlbumMatchConfig, CompositeMatchConfig, FuzzyMatchConfig


def _parse_candidates(candidates_raw: list[dict]) -> list[TrackCandidate]:
    """Parse raw candidate dicts into TrackCandidate objects, filtering None."""
    return [c for c in [TrackCandidate.from_dict(c) for c in candidates_raw] if c is not None]


def _with_reference(track: TrackMetadata, inputs: NodeInputs) -> TrackMetadata:
    """Score the track the rule built, not the raw source metadata.

    Transform nodes rewrite the data dict that reaches ``search``; without
    this, cleaning a title only changed the query and the match still compared
    the untouched source fields, so normalisation could never improve the
    score. ``reference`` is provided by the executor from the closest upstream
    node that emits a metadata dict.
    """
    reference = inputs.get("reference")
    if not isinstance(reference, dict):
        return track

    overrides: dict[str, Any] = {}
    for field_name in ("title", "artist_name", "album_name"):
        value = reference.get(field_name)
        if isinstance(value, str) and value.strip():
            overrides[field_name] = value
    duration = reference.get("duration_ms")
    if isinstance(duration, int) and duration > 0:
        overrides["duration_ms"] = duration
    # Exact-recording identifiers ride along with the reference so the
    # matcher's exact-ID fast path sees the same ids the rule built on.
    isrc = reference.get("isrc")
    if isinstance(isrc, str) and isrc.strip():
        overrides["isrc"] = isrc
    provider_ids = reference.get("provider_ids")
    if isinstance(provider_ids, dict) and provider_ids:
        overrides["provider_ids"] = {
            str(k): str(v) for k, v in provider_ids.items() if v not in (None, "")
        }

    return replace(track, **overrides) if overrides else track


logger = logging.getLogger(__name__)


@register_node("match_fuzzy")
class FuzzyMatchNode(NodeHandlerBase):
    """Fuzzy title + artist matching node using FuzzyTitleArtistMatch strategy.

    Config:
    - title_threshold: minimum combined score to accept a match. Default: 0.75
    - title_weight: weight for title score when combining. Default: 0.6
    - artist_weight: weight for artist score when combining. Default: 0.4
    """

    config_model = FuzzyMatchConfig
    in_handles = frozenset({"candidates", "in", "reference"})
    out_handles = frozenset({"out"})
    emits_match = True
    produces_candidates = True
    accepts_reference = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        candidates_raw = inputs.get("candidates", inputs.get("in", []))
        if not isinstance(candidates_raw, list) or not candidates_raw:
            return {"out": None}

        strategy = FuzzyTitleArtistMatch(
            title_threshold=self._config.get("title_threshold", 0.75),
            title_weight=self._config.get("title_weight", 0.6),
            artist_weight=self._config.get("artist_weight", 0.4),
        )

        candidates = _parse_candidates(candidates_raw)
        match = await strategy.match(_with_reference(track, inputs), candidates)

        return {"out": match.to_dict() if match else None}


@register_node("match_album")
class AlbumMatchNode(NodeHandlerBase):
    """Album name matching node using AlbumMatch strategy.

    Config:
    - strategy: album matching strategy - "exact" | "contains" | "fuzzy". Default: exact
    - threshold: minimum score to accept a match. Default: 0.70
    """

    config_model = AlbumMatchConfig
    in_handles = frozenset({"candidates", "in", "reference"})
    out_handles = frozenset({"out"})
    emits_match = True
    produces_candidates = True
    accepts_reference = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        candidates_raw = inputs.get("candidates") or []
        if not isinstance(candidates_raw, list) or not candidates_raw:
            return {"out": None}

        strategy = AlbumMatch(
            strategy=self._config.get("strategy", "exact"),
            threshold=self._config.get("threshold", 0.70),
        )

        candidates = _parse_candidates(candidates_raw)
        match = await strategy.match(_with_reference(track, inputs), candidates)

        return {"out": match.to_dict() if match else None}


@register_node("match_composite")
class CompositeMatchNode(NodeHandlerBase):
    """Composite match node using CompositeMatch strategy.

    Combines multiple match strategies with configurable logic (AND/OR).

    Config:
    - strategies: list of strategy configs, each with:
      - type: "fuzzy" | "album"
      - title_threshold, title_weight, artist_weight (for fuzzy)
      - strategy (for album): "exact" | "contains" | "fuzzy". Default: exact
      - threshold (for album): minimum score. Default: 0.70
    - require_all: if true, all strategies must match (AND). Default: false (OR)
    - mode: "sequential" | "intersection". Default: "sequential"
    """

    config_model = CompositeMatchConfig
    in_handles = frozenset({"candidates", "in", "reference"})
    out_handles = frozenset({"out"})
    emits_match = True
    produces_candidates = True
    accepts_reference = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        candidates_raw = inputs.get("candidates", inputs.get("in", []))
        if not isinstance(candidates_raw, list) or not candidates_raw:
            return {"out": None}

        strategies = []
        for s in self._config.get("strategies", []):
            stype = s.get("type")
            if stype == "fuzzy":
                strategies.append(
                    FuzzyTitleArtistMatch(
                        title_threshold=s.get("title_threshold", 0.75),
                        title_weight=s.get("title_weight", 0.6),
                        artist_weight=s.get("artist_weight", 0.4),
                    )
                )
            elif stype == "album":
                strategies.append(
                    AlbumMatch(
                        strategy=s.get("strategy", "exact"),
                        threshold=s.get("threshold", 0.70),
                    )
                )
            else:
                logger.warning(f"Unknown match strategy type: {stype}")

        if not strategies:
            return {"out": None}

        composite = CompositeMatch(
            strategies=tuple(strategies),
            require_all=self._config.get("require_all", False),
            mode=self._config.get("mode", "sequential"),
        )

        candidates = _parse_candidates(candidates_raw)
        match = await composite.match(_with_reference(track, inputs), candidates)

        return {"out": match.to_dict() if match else None}


@register_node("match_output")
class MatchOutputNode(NodeHandlerBase):
    """Pass-through node to emit a match result.

    Used as the final node in a match chain to emit the matched candidate.
    """

    in_handles = frozenset({"in"})
    out_handles = frozenset()
    emits_match = True

    async def execute(self, track: TrackMetadata, inputs: NodeInputs) -> NodeOutputs:
        return {"out": inputs.get("in")}
