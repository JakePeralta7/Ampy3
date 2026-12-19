"""The backend registry is the single source of truth for node types.

The frontend keeps its own UI metadata, so without a contract test the two
drift apart: the canvas offered a ``compare`` node that the validator rejects,
which made every "Add rule" fail with a 422.
"""

import json
from pathlib import Path

import pytest

import src.app.core.nodes  # noqa: F401  (populates the registry)
from src.app.core.nodes.registry import get_registered_types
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

    assert sorted(snapshot["types"]) == sorted(get_registered_types()), (
        "The node registry changed. Regenerate "
        "web/src/features/rules/nodeTypes.snapshot.json from get_registered_types() "
        "and add UI metadata for any new type."
    )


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
