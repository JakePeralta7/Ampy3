"""The backend registry is the single source of truth for node types.

The frontend keeps its own UI metadata, so without a contract test the two
drift apart: the canvas offered a ``compare`` node that the validator rejects,
which made every "Add rule" fail with a 422.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

import src.app.core.nodes  # noqa: F401  (populates the registry)
from scripts.export_node_capabilities import build_snapshot
from src.app.core.nodes.registry import NodeRegistry, get_registered_types
from src.app.match_rules import ValidationError, validate_rule_yaml
from src.app.services.match_rules import (
    build_starter_rule_yaml,
    list_node_types,
    validate_savable_rule,
)

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "web" / "src" / "features" / "rules" / "nodeTypes.snapshot.json"
DEFAULTS = ROOT / "src" / "app" / "match_rules" / "defaults"


def test_frontend_snapshot_matches_the_backend_registry():
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert snapshot == build_snapshot(), (
        "The node registry changed. Regenerate "
        "web/src/features/rules/nodeTypes.snapshot.json with "
        "`python -m scripts.export_node_capabilities` and add UI metadata for any new type."
    )


def test_schema_tables_are_derived_from_the_registry():
    from src.app.match_rules import schema

    capabilities = NodeRegistry.capability_map()

    assert {
        node_type: caps.config_model
        for node_type, caps in capabilities.items()
        if caps.config_model is not None
    } == schema.NODE_CONFIG_MODELS
    assert dict(schema.NODE_IN_HANDLES) == {
        node_type: caps.in_handles for node_type, caps in capabilities.items()
    }
    assert dict(schema.NODE_OUT_HANDLES) == {
        node_type: caps.out_handles for node_type, caps in capabilities.items()
    }
    assert set(schema.CANDIDATE_PRODUCING_TYPES) == {
        node_type for node_type, caps in capabilities.items() if caps.produces_candidates
    }


def test_match_rules_fallback_tables_match_the_registry():
    """The tables used before core.nodes loads must not drift from the registry."""
    code = (
        "import json; from src.app.match_rules import schema; "
        "print(json.dumps({"
        "'config_models': sorted(schema.NODE_CONFIG_MODELS), "
        "'in_handles': {k: sorted(v) for k, v in schema.NODE_IN_HANDLES.items()}, "
        "'out_handles': {k: sorted(v) for k, v in schema.NODE_OUT_HANDLES.items()}, "
        "'candidates': sorted(schema.CANDIDATE_PRODUCING_TYPES)}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=SNAPSHOT.parents[4],
        capture_output=True,
        text=True,
        check=True,
    )
    fallback = json.loads(result.stdout)

    capabilities = NodeRegistry.capability_map()
    assert fallback == {
        "config_models": sorted(
            node_type for node_type, caps in capabilities.items() if caps.config_model is not None
        ),
        "in_handles": {
            node_type: sorted(caps.in_handles) for node_type, caps in capabilities.items()
        },
        "out_handles": {
            node_type: sorted(caps.out_handles) for node_type, caps in capabilities.items()
        },
        "candidates": sorted(
            node_type for node_type, caps in capabilities.items() if caps.produces_candidates
        ),
    }


@pytest.mark.parametrize("path", sorted(DEFAULTS.glob("*.yaml")), ids=lambda p: p.name)
def test_shipped_default_rules_use_registered_node_types(path):
    rule = validate_rule_yaml(path.read_text(encoding="utf-8"))
    registered = set(get_registered_types())

    unknown = {node.type for node in rule.nodes.values()} - registered

    assert not unknown, f"{path.name} references unregistered node types: {sorted(unknown)}"


REMOVED_NODE_TYPES = {"match_mbid", "search_musicbrainz"}
REMOVED_STRATEGY_TYPES = {"mbid"}


def _assert_no_removed_types(rule) -> None:  # noqa: ANN001
    assert not ({node.type for node in rule.nodes.values()} & REMOVED_NODE_TYPES)
    used_strategies = {
        strategy.get("type")
        for node in rule.nodes.values()
        for strategy in node.config.get("strategies", [])
    }
    assert not (used_strategies & REMOVED_STRATEGY_TYPES)


@pytest.mark.parametrize("path", sorted(DEFAULTS.glob("*.yaml")), ids=lambda p: p.name)
def test_shipped_default_rules_do_not_reference_musicbrainz(path):
    # Matching is string-only: a shipped rule that still asks for MBID
    # matching would log "unknown strategy" on every track.
    _assert_no_removed_types(validate_rule_yaml(path.read_text(encoding="utf-8")))


def test_starter_rule_does_not_reference_musicbrainz():
    _assert_no_removed_types(validate_rule_yaml(build_starter_rule_yaml()))


def test_generated_starter_rule_validates():
    # The template endpoint is what "Add rule" now uses; it must always parse.
    rule = validate_rule_yaml(build_starter_rule_yaml())

    assert rule.nodes["match"].type == "match_composite"
    assert rule.name == "New Rule"


def test_template_name_can_be_overridden():
    rule = validate_rule_yaml(build_starter_rule_yaml("My Rule"))

    assert rule.name == "My Rule"


def test_save_time_validation_rejects_unregistered_node_type():
    # NodeType is static in the schema layer (no core import), so the
    # registry check must happen on save: an unknown type is a 422, never a
    # persisted rule the executor cannot instantiate.
    yaml_text = build_starter_rule_yaml().replace("match_composite", "not_a_node_type")

    with pytest.raises(ValidationError, match="Unknown node type"):
        validate_savable_rule(yaml_text)


def test_save_time_validation_accepts_registered_types():
    rule = validate_savable_rule(build_starter_rule_yaml())

    assert {node.type for node in rule.nodes.values()} <= set(get_registered_types())


def test_list_node_types_returns_the_registry():
    types = {entry["type"] for entry in list_node_types()}

    assert types == set(get_registered_types())
    assert all(entry["name"] for entry in list_node_types())
    # Registration order follows autoload traversal; the listing is sorted.
    assert [entry["type"] for entry in list_node_types()] == get_registered_types()


def test_list_node_types_exposes_capabilities_and_config_schema():
    entries = {entry["type"]: entry for entry in list_node_types()}
    capabilities = NodeRegistry.capability_map()

    for node_type, entry in entries.items():
        caps = capabilities[node_type]
        assert entry["in_handles"] == sorted(caps.in_handles)
        assert entry["out_handles"] == sorted(caps.out_handles)
        assert entry["emits_match"] is caps.emits_match
        assert entry["produces_candidates"] is caps.produces_candidates
        assert entry["accepts_reference"] is caps.accepts_reference
        assert (entry["config_schema"] is not None) is (caps.config_model is not None)

    search_schema = entries["search"]["config_schema"]
    assert search_schema is not None
    assert set(search_schema["properties"]) == {"fields", "max_results"}
    assert entries["match_output"]["out_handles"] == []
    assert entries["match_fuzzy"]["emits_match"] is True
