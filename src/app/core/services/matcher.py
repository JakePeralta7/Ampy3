"""Node-graph-based track matching engine.

Each rule has a canvas (nodes + edges) defining a dataflow program.
The engine executes nodes in dependency order and collects match candidates.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

# Import nodes package to trigger handler registration.
import src.app.core.nodes  # noqa: F401
from src.app.core.errors import RuleConfigError, UpstreamUnavailableError
from src.app.core.models import TrackMetadata
from src.app.core.nodes.base import NodeConfig, NodeInputs, NodeOutputs
from src.app.core.nodes.registry import NodeRegistry, current_target
from src.app.core.search_cache import TargetSearchCache, current_search_cache
from src.app.db import AsyncSessionLocal, SessionLocal
from src.app.match_rules.validator import ValidationError as RuleValidationError
from src.app.models import MatchRule

if TYPE_CHECKING:
    from src.app.core.targets.base import BaseTarget

logger = logging.getLogger(__name__)


# ─── Graph Executor ────────────────────────────────────────────


@dataclass
class _ExecutorPlan:
    """Precompiled per-canvas execution structure.

    Built once per canvas object (see :class:`NodeGraphExecutor`): node
    map, edge indexes, topological order, true-ancestor sets, and one
    handler instance per node. A plan is only reused for the exact canvas
    object it was built from (identity-checked), and canvases are treated
    as read-only after compilation — the rule canvas cache below never
    mutates a canvas once handed out.
    """

    canvas_ref: dict[str, Any]
    node_map: dict[str, dict[str, Any]]
    in_edges: dict[str, list[dict[str, Any]]]
    sorted_ids: list[str]
    sorted_pos: dict[str, int]
    ancestors: dict[str, set[str]]
    handlers: dict[str, Any | None] = field(default_factory=dict)


# Upper bound on executor-instance plan retention: a MatchPhase compiles a
# handful of rules, so anything beyond this is churn protection only.
_PLAN_CACHE_MAX = 32


class NodeGraphExecutor:
    """Executes a single rule's node graph (canvas) for a given track.

    Handles:
    - Topological sort for dependency ordering (compiled once per canvas
      and reused for every track the executor processes)
    - Data propagation through edges
    - Collection of ``match_output`` emissions
    """

    def __init__(self, target: BaseTarget):
        self._target = target
        self._plans: dict[int, _ExecutorPlan] = {}

    def _plan_for(self, canvas: dict[str, Any]) -> _ExecutorPlan:
        """Return the compiled plan for *canvas*, building it on first use."""
        cached = self._plans.get(id(canvas))
        if cached is not None and cached.canvas_ref is canvas:
            return cached
        plan = self._build_plan(canvas)
        if len(self._plans) >= _PLAN_CACHE_MAX:
            self._plans.pop(next(iter(self._plans)))
        self._plans[id(canvas)] = plan
        return plan

    @staticmethod
    def _build_plan(canvas: dict[str, Any]) -> _ExecutorPlan:
        nodes: list[dict[str, Any]] = canvas.get("nodes", [])
        edges: list[dict[str, Any]] = canvas.get("edges", [])

        # Duplicate node ids would silently collapse in the map below and
        # drop a node from execution; reject them up front.
        node_ids = [n["id"] for n in nodes]
        if len(set(node_ids)) != len(node_ids):
            dupes = sorted({nid for nid in node_ids if node_ids.count(nid) > 1})
            raise RuleValidationError([f"Duplicate node id(s): {dupes}"])

        node_map = {n["id"]: n for n in nodes}

        out_edges: dict[str, list[dict[str, Any]]] = {n["id"]: [] for n in nodes}
        in_edges: dict[str, list[dict[str, Any]]] = {n["id"]: [] for n in nodes}
        for edge in edges:
            src = edge["source"]
            tgt = edge["target"]
            if src in out_edges:
                out_edges[src].append(edge)
            if tgt in in_edges:
                in_edges[tgt].append(edge)

        # Two edges feeding the same target handle would overwrite each
        # other's input in the dict below; reject instead of guessing.
        for nid, incoming in in_edges.items():
            handles = [e.get("targetHandle", "in") for e in incoming]
            if len(set(handles)) != len(handles):
                dupes = sorted({h for h in handles if handles.count(h) > 1})
                raise RuleValidationError(
                    [f"Node '{nid}' has duplicate incoming target handle(s): {dupes}"]
                )

        # Topological sort (Kahn's algorithm)
        in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
        for edge in edges:
            if edge["target"] in in_degree:
                in_degree[edge["target"]] += 1

        queue = deque(n["id"] for n in nodes if in_degree[n["id"]] == 0)
        sorted_ids: list[str] = []
        while queue:
            nid = queue.popleft()
            sorted_ids.append(nid)
            for edge in out_edges.get(nid, []):
                tgt = edge["target"]
                if tgt in in_degree:
                    in_degree[tgt] -= 1
                    if in_degree[tgt] == 0:
                        queue.append(tgt)

        if len(sorted_ids) != len(nodes):
            # Kahn's leftover nodes are exactly the cyclic ones.  Executing
            # them in arbitrary order would produce garbage matches, so a
            # cycle is a validation error, never a warning.
            raise RuleValidationError(["Rule graph contains a cycle; match rules must be DAGs."])

        # True ancestors per node (iterative transitive closure over the
        # reversed graph), used for explicit reference propagation below
        # instead of guessing from topological position.
        ancestors: dict[str, set[str]] = {}
        for nid in sorted_ids:
            seen_ancestors: set[str] = set()
            stack = [e["source"] for e in in_edges.get(nid, []) if e["source"] in node_map]
            while stack:
                cur = stack.pop()
                if cur in seen_ancestors:
                    continue
                seen_ancestors.add(cur)
                stack.extend(e["source"] for e in in_edges.get(cur, []) if e["source"] in node_map)
            ancestors[nid] = seen_ancestors

        # One handler instance per node, created at compile time. Unknown
        # node types keep the historical skip-with-warning behaviour, now
        # warned once at compile instead of once per track.
        handlers: dict[str, Any | None] = {}
        for nid in sorted_ids:
            node = node_map[nid]
            try:
                handlers[nid] = NodeRegistry.create(node["type"], node.get("config", {}))
            except KeyError:
                logger.warning("Unknown node type '%s' (id=%s)", node["type"], nid)
                handlers[nid] = None

        return _ExecutorPlan(
            canvas_ref=canvas,
            node_map=node_map,
            in_edges=in_edges,
            sorted_ids=sorted_ids,
            sorted_pos={nid: pos for pos, nid in enumerate(sorted_ids)},
            ancestors=ancestors,
            handlers=handlers,
        )

    async def execute(
        self,
        canvas: dict[str, Any],
        track: TrackMetadata,
        *,
        collect_trace: bool = False,
    ) -> list[dict[str, Any]]:
        if not canvas.get("nodes"):
            return []

        plan = self._plan_for(canvas)
        token = current_target.set(self._target)
        try:
            return await self._execute_impl(
                plan,
                track,
                collect_trace=collect_trace,
            )
        finally:
            current_target.reset(token)

    async def _execute_impl(
        self,
        plan: _ExecutorPlan,
        track: TrackMetadata,
        *,
        collect_trace: bool = False,
    ) -> list[dict[str, Any]]:
        node_map = plan.node_map
        in_edges = plan.in_edges
        sorted_ids = plan.sorted_ids
        ancestors = plan.ancestors

        outputs: dict[str, NodeOutputs] = {}
        trace: list[dict[str, Any]] | None = [] if collect_trace else None
        match_results: list[dict[str, Any]] = []
        emitted_keys: set[str] = set()

        def _emit_match(match_data: Any) -> None:
            if not isinstance(match_data, dict):
                return
            # Deduplicate by item_id if present, otherwise by stable serialization
            item_id = match_data.get("item_id") or match_data.get("id")
            key = str(item_id) if item_id else str(sorted(match_data.items()))
            if key in emitted_keys:
                return
            emitted_keys.add(key)
            match_results.append(match_data)

        for nid in sorted_ids:
            node = node_map[nid]
            handler = plan.handlers.get(nid)
            if handler is None:
                continue

            inputs: NodeInputs = {}
            for edge in in_edges.get(nid, []):
                src_outputs = outputs.get(edge["source"], {})
                src_handle = edge.get("sourceHandle", "out")
                tgt_handle = edge.get("targetHandle", "in")
                inputs[tgt_handle] = src_outputs.get(src_handle)

            # Auto-provide reference data for match nodes from their true
            # ancestors only (explicit ``reference`` edges already landed in
            # ``inputs`` above and win).  The nearest ancestor in execution
            # order that emitted a metadata dict supplies the reference, so
            # transform rewrites upstream of this match node are scored —
            # a sibling branch that merely ran earlier is not.
            match_node_types = ("match_composite", "match_fuzzy", "match_album")
            if node["type"] in match_node_types and "reference" not in inputs:
                node_ancestors = ancestors.get(nid, set())
                for src_nid in reversed(sorted_ids[: plan.sorted_pos[nid]]):
                    if src_nid not in node_ancestors:
                        continue
                    src_output = outputs.get(src_nid, {})
                    for val in src_output.values():
                        if isinstance(val, dict) and "title" in val:
                            inputs.setdefault("reference", val)
                            break
                    if "reference" in inputs:
                        break

            logger.debug("Executing node %s (%s)", nid, node["type"])

            result = await handler(track, inputs)

            outputs[nid] = result

            if collect_trace and trace is not None:
                trace.append(
                    {
                        "node_id": nid,
                        "node_type": node["type"],
                        "config": node.get("config", {}),
                        "inputs": dict(inputs),
                        "outputs": dict(result),
                    }
                )

            emit_node_types = (
                "match_composite",
                "match_fuzzy",
                "match_album",
                "match_output",
            )
            if node["type"] in emit_node_types:
                _emit_match(result.get("out"))

            if node.get("config", {}).get("breakpoint"):
                logger.debug("Breakpoint hit at node %s (%s)", nid, node["type"])

        return match_results if not collect_trace else (trace or [])


# ─── Match Engine ──────────────────────────────────────────────


# ─── Rule canvas cache ─────────────────────────────────────────
#
# Compiling a rule (YAML parse + validate + canvas layout) is pure work
# keyed entirely by the YAML text, yet it used to run for every track of
# every sync. Results are cached by ``(rule_id, sha256(yaml))`` so a
# changed rule body recompiles exactly once and unrelated rules never
# share entries. The returned canvas is shared read-only state: the
# executor only reads it, and the rule-list rendering path serialises it.
_RULE_CANVAS_CACHE_MAX = 64
_rule_canvas_cache: OrderedDict[tuple[int | None, str], tuple[Any, dict[str, Any]]] = OrderedDict()


def clear_rule_canvas_cache() -> None:
    """Drop all cached rule canvases (tests)."""
    _rule_canvas_cache.clear()


def compile_rule_yaml(rule_id: int | None, yaml_content: str) -> tuple[Any, dict[str, Any]]:
    """Validate *yaml_content* and build its canvas, cached by content hash.

    Returns ``(rule_definition, canvas)``. Validation errors propagate and
    are never cached, so a broken rule keeps failing loudly instead of
    poisoning the cache.
    """
    from src.app.match_rules.parser import yaml_to_canvas
    from src.app.match_rules.validator import validate_rule_yaml

    yaml_text = yaml_content or ""
    digest = hashlib.sha256(yaml_text.encode("utf-8")).hexdigest()
    key = (rule_id, digest)
    cached = _rule_canvas_cache.get(key)
    if cached is not None:
        _rule_canvas_cache.move_to_end(key)
        return cached
    rule_def = validate_rule_yaml(yaml_text)
    canvas = yaml_to_canvas(rule_def)
    result = (rule_def, canvas)
    _rule_canvas_cache[key] = result
    while len(_rule_canvas_cache) > _RULE_CANVAS_CACHE_MAX:
        _rule_canvas_cache.popitem(last=False)
    return result


def _rule_canvas(rule: MatchRule) -> dict[str, Any]:
    """Convert a MatchRule's yaml_content to a canvas dict for the executor."""
    return compile_rule_yaml(getattr(rule, "id", None), rule.yaml_content)[1]


class MatchEngine:
    """Runs active rules in priority order until one produces a match.

    Cross-rule policy (first-success short-circuit): rules execute in
    priority order and execution stops at the first rule that yields any
    match.  Later rules would only spend more target searches to produce
    candidates the caller discards in favour of the earliest match anyway
    (``matches[0]``), so running them is pure cost.  A rule that yields
    nothing falls through to the next.
    """

    def __init__(self, target: BaseTarget):
        self._executor = NodeGraphExecutor(target)
        # One search cache per engine instance = one per sync run in the
        # worker (MatchPhase builds a single engine for the whole phase)
        # and one per manual match / rule test elsewhere. Search nodes
        # consult it via the contextvar activated around each execution.
        self._search_cache = TargetSearchCache()

    async def _execute_with_cache(
        self,
        canvas: dict[str, Any],
        track: TrackMetadata,
        *,
        collect_trace: bool = False,
    ) -> list[dict[str, Any]]:
        token = current_search_cache.set(self._search_cache)
        try:
            if collect_trace:
                return await self._executor.execute(canvas, track, collect_trace=True)
            return await self._executor.execute(canvas, track)
        finally:
            current_search_cache.reset(token)

    async def run(
        self,
        track: TrackMetadata,
        rule_ids: list[int] | None = None,
        rules: list[MatchRule] | None = None,
    ) -> list[dict[str, Any]]:
        if rules is None:
            rules = await self._load_rules(rule_ids)
        all_matches: list[dict[str, Any]] = []
        for rule in rules:
            try:
                canvas = _rule_canvas(rule)
                matches = await self._execute_with_cache(canvas, track)
            except RuleValidationError as e:
                # Invalid persisted config (or a cyclic/handles-broken
                # canvas) can never succeed on retry: fail the sync
                # non-retryably, recorded with the rule's identity, rather
                # than silently treating every track as unmatched.
                logger.error(
                    "Rule '%s' (id=%s) has invalid configuration: %s",
                    rule.name,
                    rule.id,
                    e.errors,
                )
                raise RuleConfigError(
                    f"Match rule '{rule.name}' (id={rule.id}) is invalid: {e}",
                    details={"errors": list(e.errors)},
                    rule_id=rule.id,
                    rule_name=rule.name,
                ) from e
            except Exception as e:
                logger.exception("Rule '%s' (id=%d) failed: %s", rule.name, rule.id, e)
                # An unreachable target or database must not be reported as
                # "this track has no match" — that silently loses tracks.
                # Domain upstream errors and raw transport errors alike
                # propagate so the caller can retry/fail visibly.
                if isinstance(
                    e,
                    (httpx.HTTPError, SQLAlchemyError, TimeoutError, UpstreamUnavailableError),
                ):
                    raise
                continue
            for m in matches:
                m["_rule_id"] = rule.id
                m["_rule_name"] = rule.name
                m["_rule_priority"] = rule.priority
            all_matches.extend(matches)
            if matches:
                # First-success short-circuit (see class docstring).
                break
        return all_matches

    async def trace(
        self,
        track: TrackMetadata,
        rule_ids: list[int] | None = None,
        rules: list[MatchRule] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute rules and return full execution trace for debugging."""
        if rules is None:
            rules = await self._load_rules(rule_ids)
        traces: list[dict[str, Any]] = []
        for rule in rules:
            try:
                canvas = _rule_canvas(rule)
                steps = await self._execute_with_cache(canvas, track, collect_trace=True)
                traces.append(
                    {
                        "rule_id": rule.id,
                        "rule_name": rule.name,
                        "rule_priority": rule.priority,
                        "steps": steps,
                        "isinstance": isinstance(steps, list),
                    }
                )
            except Exception as e:
                logger.exception("Rule '%s' (id=%d) trace failed: %s", rule.name, rule.id, e)
                traces.append(
                    {
                        "rule_id": rule.id,
                        "rule_name": rule.name,
                        "rule_priority": rule.priority,
                        "steps": [],
                        "error": str(e),
                    }
                )
        return traces

    async def _load_rules(self, rule_ids: list[int] | None) -> list[MatchRule]:
        async with AsyncSessionLocal() as session:
            stmt = select(MatchRule).where(MatchRule.is_active)
            if rule_ids:
                stmt = stmt.where(MatchRule.id.in_(rule_ids))
            stmt = stmt.order_by(MatchRule.priority)
            result = await session.execute(stmt)
            rules = list(result.scalars().all())
        return rules


async def get_active_rules() -> list[MatchRule]:
    """Load active rules sorted by priority."""
    async with AsyncSessionLocal() as session:
        stmt = select(MatchRule).where(MatchRule.is_active).order_by(MatchRule.priority)
        result = await session.execute(stmt)
        return list(result.scalars().all())


def get_active_rules_sync() -> list[MatchRule]:
    """Load active rules sorted by priority (sync version for Celery workers)."""
    session = SessionLocal()
    try:
        stmt = select(MatchRule).where(MatchRule.is_active).order_by(MatchRule.priority)
        result = session.execute(stmt)
        return list(result.scalars().all())
    finally:
        session.close()
