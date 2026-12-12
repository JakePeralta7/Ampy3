"""Regression coverage for match-rule validation, parsing and execution."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from src.app.api import match_rules as match_rules_api
from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import NodeGraphExecutor
from src.app.match_rules import ValidationError, canvas_to_yaml, validate_rule_yaml, yaml_to_canvas
from src.app.schemas.match_rules import MatchRuleCreate, MatchRuleUpdate
from src.app.services.match_rules import MatchRuleService

VALID_YAML = """\
name: Test Rule
nodes:
  source:
    type: track_source
  search:
    type: search
    config:
      fields:
        - search_title
      max_results: 10
  output:
    type: match_output
edges:
  - from: source
    to: search
  - from: search
    to: output
    target_handle: in
"""


def test_validate_rule_yaml_accepts_a_minimal_graph():
    rule = validate_rule_yaml(VALID_YAML)

    assert rule.name == "Test Rule"
    canvas = yaml_to_canvas(rule)
    assert [node["type"] for node in canvas["nodes"]] == [
        "track_source",
        "search",
        "match_output",
    ]
    assert canvas["edges"][0]["source"] == "source"
    assert canvas["edges"][-1]["target"] == "output"


def test_canvas_to_yaml_round_trips_without_positions():
    canvas = yaml_to_canvas(validate_rule_yaml(VALID_YAML))

    serialized = canvas_to_yaml(canvas, name="Round Trip", description="No positions")
    reparsed = validate_rule_yaml(serialized)

    assert reparsed.name == "Round Trip"
    assert reparsed.description == "No positions"
    assert set(reparsed.nodes) == {"source", "search", "output"}
    assert "position:" not in serialized


def test_node_label_round_trips_through_yaml_and_canvas():
    """A canvas rename must survive validate -> canvas -> YAML -> validate."""
    labeled = VALID_YAML.replace(
        "  search:\n    type: search\n",
        "  search:\n    type: search\n    label: Find candidates\n",
    )

    rule = validate_rule_yaml(labeled)
    assert rule.nodes["search"].label == "Find candidates"

    canvas = yaml_to_canvas(rule)
    search_node = next(node for node in canvas["nodes"] if node["id"] == "search")
    assert search_node["label"] == "Find candidates"

    serialized = canvas_to_yaml(canvas, name="Labeled")
    reparsed = validate_rule_yaml(serialized)
    assert reparsed.nodes["search"].label == "Find candidates"


def test_validate_rule_yaml_rejects_missing_output():
    invalid = """\
name: No Output
nodes:
  source:
    type: track_source
edges: []
"""

    with pytest.raises(ValidationError) as exc:
        validate_rule_yaml(invalid)

    assert any("match_output" in error for error in exc.value.errors)


def test_validate_rule_yaml_rejects_cycles():
    invalid = """\
name: Cyclic Rule
nodes:
  source:
    type: track_source
  output:
    type: match_output
edges:
  - from: source
    to: output
  - from: output
    to: source
"""

    with pytest.raises(ValidationError) as exc:
        validate_rule_yaml(invalid)

    assert any("cycle" in error.lower() for error in exc.value.errors)


async def test_node_graph_executor_emits_track_source_metadata():
    canvas = {
        "nodes": [
            {"id": "source", "type": "track_source", "config": {}},
            {"id": "output", "type": "match_output", "config": {}},
        ],
        "edges": [{"source": "source", "target": "output"}],
    }
    track = TrackMetadata(title="Song", artist_name="Artist")

    results = await NodeGraphExecutor(SimpleNamespace()).execute(canvas, track)

    assert len(results) == 1
    assert results[0]["title"] == "Song"
    assert results[0]["artist_name"] == "Artist"


async def test_match_engine_reraises_infrastructure_errors():
    from src.app.core.services import matcher

    class _Executor:
        async def execute(self, canvas, track):
            raise httpx.ConnectError("target down")

    rule = SimpleNamespace(id=1, name="R", priority=0, yaml_content=VALID_YAML)
    engine = matcher.MatchEngine(SimpleNamespace())
    engine._executor = _Executor()

    with pytest.raises(httpx.ConnectError):
        await engine.run(TrackMetadata(title="Song"), rules=[rule])


async def test_match_engine_raises_config_error_for_broken_rule():
    """Invalid persisted config is a non-retryable failure with rule identity."""
    from src.app.core.errors import RuleConfigError
    from src.app.core.services import matcher

    class _Executor:
        async def execute(self, canvas, track):
            return [{"item_id": "x"}]

    broken = SimpleNamespace(id=1, name="Broken", priority=0, yaml_content="nodes: {}")
    good = SimpleNamespace(id=2, name="Good", priority=1, yaml_content=VALID_YAML)
    engine = matcher.MatchEngine(SimpleNamespace())
    engine._executor = _Executor()

    with pytest.raises(RuleConfigError) as exc:
        await engine.run(TrackMetadata(title="Song"), rules=[broken, good])

    assert exc.value.rule_id == 1
    assert exc.value.rule_name == "Broken"
    assert "1" in str(exc.value)

    # The good rule on its own still executes normally.
    matches = await engine.run(TrackMetadata(title="Song"), rules=[good])
    assert [m["item_id"] for m in matches] == ["x"]
    assert matches[0]["_rule_id"] == 2


def test_static_rule_routes_are_registered_before_the_id_route():
    """FastAPI matches in declaration order: /nodes must not hit /{rule_id}."""
    from src.app.api import match_rules as api

    paths = [route.path for route in api.router.routes]

    assert paths.index("/api/v1/match-rules/nodes") < paths.index("/api/v1/match-rules/{rule_id}")
    assert paths.index("/api/v1/match-rules/template") < paths.index(
        "/api/v1/match-rules/{rule_id}"
    )


class _FakeResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def scalars(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> bool:
        return False

    async def execute(self, _stmt):
        return _FakeResult(self._rows)


async def test_create_rule_rejects_invalid_yaml_before_touching_db(monkeypatch):
    """Invalid YAML must be rejected before opening a database session."""
    from src.app.core.errors import ValidationFailedError

    service = MatchRuleService()

    def fail_if_db_used():
        pytest.fail("Invalid YAML must be rejected before opening a database session")

    monkeypatch.setattr("src.app.services.match_rules.AsyncSessionLocal", fail_if_db_used)

    with pytest.raises(ValidationFailedError) as exc:
        await service.create_rule("Broken", "nodes: {}")

    assert exc.value.status_code == 422
    assert exc.value.details
    assert any("nodes" in error for error in exc.value.details)


async def test_update_default_rule_rejects_yaml_change(monkeypatch):
    """Default rules are immutable — only is_active can be toggled."""
    from src.app.core.errors import ConflictError

    service = MatchRuleService()
    rule = SimpleNamespace(id=1, name="Default", is_default=True, is_active=True)

    def fake_session():
        return _FakeSession([rule])

    monkeypatch.setattr("src.app.services.match_rules.AsyncSessionLocal", fake_session)

    with pytest.raises(ConflictError) as exc:
        await service.update_rule(1, yaml_content=VALID_YAML)

    assert "immutable" in str(exc.value)


async def test_clone_generated_name_truncates_to_fit_column(session, monkeypatch):
    """A 100-char source name clones to a ≤100-char generated name (String(100))."""
    from unittest.mock import AsyncMock

    from src.app.models import MatchRule

    monkeypatch.setattr("src.app.services.match_rules.log_event", AsyncMock())

    source = MatchRule(name="x" * 100, priority=0, yaml_content=VALID_YAML)
    session.add(source)
    await session.commit()
    await session.refresh(source)

    service = MatchRuleService()
    clone = await service.clone_rule(source.id, session=session)
    assert len(clone["name"]) == 100
    assert clone["name"].endswith(" (copy)")

    # Collision path: the numbered suffix is longer, so the base truncates
    # further to keep the total at exactly 100.
    clone2 = await service.clone_rule(source.id, session=session)
    assert len(clone2["name"]) == 100
    assert clone2["name"].endswith(" (copy 2)")
