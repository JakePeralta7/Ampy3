"""Validation for YAML match rule definitions.

Checks performed (in order):
  1. YAML is parseable and matches the RuleDefinition schema.
  2. Exactly one ``track_source`` node exists.
  3. At least one ``match_output`` node exists.
  4. Edge endpoints reference existing nodes (enforced by schema).
  5. Per-node-type config semantics (threshold/weight ranges, strategy and
     field enums, ``max_results`` bounds, compilable regexes).
  6. Edge handle validity and no duplicate incoming target handles.
  7. No cycles (graph must be a DAG) — iterative Kahn detection.
  8. No orphaned nodes — every node is reachable from a ``track_source``
     AND every node can reach a ``match_output``.
  9. No degenerate outputs — every ``match_output`` must have a
     candidate-producing ancestor (search/match node), so a bare
     ``track_source -> match_output`` graph (whose output has no
     ``item_id``) is rejected.

Rules that fail any check are rejected at the API boundary; they are never
persisted to the database.
"""

from __future__ import annotations

import re
from collections import deque

import yaml
from pydantic import ValidationError as _PydanticValidationError

from src.app.match_rules.schema import (
    CANDIDATE_PRODUCING_TYPES,
    NODE_CONFIG_MODELS,
    NODE_IN_HANDLES,
    NODE_OUT_HANDLES,
    RuleDefinition,
)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys.

    ``yaml.safe_load`` silently keeps the *last* value for a duplicated key,
    which can mask config mistakes (e.g. two ``nodes`` blocks). Duplicate keys
    raise a :class:`yaml.constructor.ConstructorError` instead.
    """


def _construct_unique_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


class ValidationError(Exception):
    """Raised when a rule YAML fails validation.

    ``errors`` is a list of human-readable problem descriptions.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def validate_rule_yaml(yaml_content: str) -> RuleDefinition:
    """Parse, schema-validate, and graph-validate a rule YAML string.

    Returns the parsed :class:`RuleDefinition` on success.
    Raises :class:`ValidationError` with a list of errors on failure.
    """
    errors: list[str] = []

    # ── 1. Parse YAML ──────────────────────────────────────────────────────
    try:
        raw = yaml.load(yaml_content, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValidationError([f"YAML parse error: {exc}"]) from exc

    if not isinstance(raw, dict):
        raise ValidationError(["YAML must be a mapping (dict) at the top level."])

    # ── 2. Schema validation ────────────────────────────────────────────────
    try:
        rule = RuleDefinition.model_validate(raw)
    except Exception as exc:
        raise ValidationError([f"Schema error: {exc}"]) from exc

    # ── 2b. Post-parse duplicate detection ──────────────────────────────
    # Duplicate node IDs
    node_ids = list(rule.nodes.keys())
    seen_ids: set[str] = set()
    dupes = [nid for nid in node_ids if nid in seen_ids or seen_ids.add(nid)]
    if dupes:
        errors.append(f"Duplicate node ID(s): {dupes}")

    # Duplicate edge from/to combinations
    edge_keys = [(e.from_node, e.to_node) for e in rule.edges]
    seen_edges: set[tuple[str, str]] = set()
    dupes = [k for k in edge_keys if k in seen_edges or seen_edges.add(k)]  # type: ignore[func-returns-value]
    if dupes:
        errors.append(f"Duplicate edge(s): {dupes}")

    if errors:
        raise ValidationError(errors)

    node_types = {nid: ndef.type for nid, ndef in rule.nodes.items()}

    # ── 3. Structural checks ───────────────────────────────────────────────
    sources = [n for n, t in node_types.items() if t == "track_source"]
    outputs = [n for n, t in node_types.items() if t == "match_output"]

    if len(sources) != 1:
        errors.append(
            f"A rule must have exactly one 'track_source' node "
            f"(found {len(sources)}: {sources or 'none'})."
        )
    if not outputs:
        errors.append("A rule must have at least one 'match_output' node.")

    # ── 3b. Per-node config semantics ─────────────────────────────────────
    for nid, ndef in rule.nodes.items():
        model = NODE_CONFIG_MODELS.get(str(ndef.type))
        if model is not None:
            try:
                model.model_validate(ndef.config or {})
            except _PydanticValidationError as exc:
                for err in exc.errors():
                    loc = ".".join(str(p) for p in err["loc"])
                    errors.append(
                        f"Node '{nid}' ({ndef.type}) invalid config"
                        + (f" '{loc}'" if loc else "")
                        + f": {err['msg']}"
                    )
        if str(ndef.type) == "transform":
            operation = (ndef.config or {}).get("operation")
            if operation in ("regex_replace", "regex_match", "regex_extract"):
                pattern = (ndef.config or {}).get("pattern")
                if not pattern:
                    errors.append(
                        f"Node '{nid}' (transform) operation '{operation}' requires a pattern."
                    )
                else:
                    try:
                        re.compile(str(pattern))
                    except re.error as exc:
                        errors.append(f"Node '{nid}' (transform) pattern does not compile: {exc}")

    # ── 3c. Handle validity + duplicate incoming target handles ──────────
    incoming_handles: dict[str, list[str]] = {n: [] for n in node_ids}
    for edge in rule.edges:
        src_type = str(node_types[edge.from_node])
        dst_type = str(node_types[edge.to_node])
        valid_out = NODE_OUT_HANDLES.get(src_type)
        if valid_out is not None and edge.source_handle not in valid_out:
            errors.append(
                f"Edge '{edge.from_node}' -> '{edge.to_node}' uses invalid source "
                f"handle '{edge.source_handle}' for node type '{src_type}' "
                f"(valid: {sorted(valid_out)})."
            )
        valid_in = NODE_IN_HANDLES.get(dst_type)
        if valid_in is not None and edge.target_handle not in valid_in:
            errors.append(
                f"Edge '{edge.from_node}' -> '{edge.to_node}' uses invalid target "
                f"handle '{edge.target_handle}' for node type '{dst_type}' "
                f"(valid: {sorted(valid_in)})."
            )
        incoming_handles[edge.to_node].append(edge.target_handle)
    for nid, handles in incoming_handles.items():
        seen: set[str] = set()
        dupes = [h for h in handles if h in seen or seen.add(h)]
        if dupes:
            errors.append(
                f"Node '{nid}' has duplicate incoming target handle(s): {sorted(set(dupes))}."
            )

    # ── 4. Build adjacency for graph checks ───────────────────────────────
    children: dict[str, list[str]] = {n: [] for n in node_ids}
    parents: dict[str, list[str]] = {n: [] for n in node_ids}

    for edge in rule.edges:
        children[edge.from_node].append(edge.to_node)
        parents[edge.to_node].append(edge.from_node)

    # ── 5. Cycle detection (iterative Kahn) ───────────────────────────────
    # Iterative on purpose: a recursive DFS raises RecursionError on deep
    # legitimate graphs instead of validating them.
    in_degree = {n: len(parents.get(n, [])) for n in node_ids}
    queue = deque(n for n in node_ids if in_degree[n] == 0)
    visited_count = 0
    while queue:
        cur = queue.popleft()
        visited_count += 1
        for child in children.get(cur, []):
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)
    if visited_count != len(node_ids):
        errors.append("Rule contains a cycle. Match rules must be directed acyclic graphs (DAGs).")

    # ── 6. Orphan detection ────────────────────────────────────────────────
    # Forward reachability: nodes reachable from any track_source
    forward_reachable: set[str] = set()
    q: deque[str] = deque(sources)
    while q:
        cur = q.popleft()
        if cur in forward_reachable:
            continue
        forward_reachable.add(cur)
        for child in children.get(cur, []):
            q.append(child)

    # Backward reachability: nodes that can reach any match_output
    backward_reachable: set[str] = set()
    q = deque(outputs)
    while q:
        cur = q.popleft()
        if cur in backward_reachable:
            continue
        backward_reachable.add(cur)
        for parent in parents.get(cur, []):
            q.append(parent)

    orphaned = [n for n in node_ids if n not in forward_reachable or n not in backward_reachable]
    if orphaned:
        errors.append(
            f"Orphaned node(s) detected (not connected to both a source and an output): "
            f"{orphaned}. Remove them or wire them into the graph."
        )

    # ── 7. Degenerate outputs: an output needs a candidate ancestor ───────
    # ``track_source -> match_output`` echoes the source track, which has no
    # target ``item_id``; such a graph can never produce a match.
    for output_id in outputs:
        ancestors: set[str] = set()
        stack = list(parents.get(output_id, []))
        while stack:
            cur = stack.pop()
            if cur in ancestors:
                continue
            ancestors.add(cur)
            stack.extend(parents.get(cur, []))
        if not any(str(node_types[a]) in CANDIDATE_PRODUCING_TYPES for a in ancestors):
            errors.append(
                f"Output node '{output_id}' cannot produce a candidate with an item_id: "
                "wire a search or match node before it "
                "(a direct track_source -> match_output edge only echoes the source track)."
            )

    if errors:
        raise ValidationError(errors)

    return rule
