"""Task 8 rule tests: semantic validation, degenerate graphs, handle
validity, executor ancestors/cycle/duplicate-handle handling,
first-success cross-rule policy, title normalisation tiers, Deezer
error degradation, Plex duration-aware pre-selection."""

import unicodedata
from types import SimpleNamespace

import pytest
import yaml

from src.app.core.clients.deezer import DeezerAPIError
from src.app.core.matching.legacy import _best_match, _match_titles
from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import MatchEngine, NodeGraphExecutor
from src.app.core.sources.deezer import DeezerSource
from src.app.match_rules import ValidationError, validate_rule_yaml

GOOD_MATCH = {
    "type": "match_fuzzy",
    "config": {"title_threshold": 0.75, "title_weight": 0.6, "artist_weight": 0.4},
}

GOOD_SEARCH = {
    "type": "search",
    "config": {"fields": ["search_title", "search_artist"], "max_results": 25},
}


def _yaml(nodes: dict, edges: list) -> str:
    return yaml.safe_dump({"name": "T", "nodes": nodes, "edges": edges}, sort_keys=False)


def _errors(yaml_text: str) -> list[str]:
    with pytest.raises(ValidationError) as exc:
        validate_rule_yaml(yaml_text)
    return exc.value.errors


def _pipeline_yaml(node_key: str, node_def: dict) -> str:
    """source -> NODE -> search -> match -> output (NODE may be any type)."""
    nodes = {
        "source": {"type": "track_source"},
        node_key: node_def,
        "search": GOOD_SEARCH,
        "match": GOOD_MATCH,
        "output": {"type": "match_output"},
    }
    edges = [
        {"from": "source", "to": node_key},
        {"from": node_key, "to": "search"},
        {"from": "search", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output"},
    ]
    return _yaml(nodes, edges)


def _match_yaml(match_def: dict) -> str:
    """source -> search -> NODE -> output."""
    nodes = {
        "source": {"type": "track_source"},
        "search": GOOD_SEARCH,
        "match": match_def,
        "output": {"type": "match_output"},
    }
    edges = [
        {"from": "source", "to": "search"},
        {"from": "search", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output"},
    ]
    return _yaml(nodes, edges)


# ── Semantic config rejections ────────────────────────────────────


@pytest.mark.parametrize(
    ("node_key", "node_def", "fragment"),
    [
        (
            "fuzzy",
            {"type": "match_fuzzy", "config": {"title_threshold": 1.5}},
            "title_threshold",
        ),
        (
            "fuzzy",
            {"type": "match_fuzzy", "config": {"title_weight": -0.1}},
            "title_weight",
        ),
        (
            "album",
            {"type": "match_album", "config": {"strategy": "bogus"}},
            "strategy",
        ),
        (
            "album",
            {"type": "match_album", "config": {"threshold": 2.0}},
            "threshold",
        ),
        (
            "thr",
            {"type": "threshold", "config": {"threshold": -1}},
            "threshold",
        ),
        (
            "flt",
            {"type": "filter", "config": {"field": "bogus_field"}},
            "field",
        ),
        (
            "flt",
            {"type": "filter", "config": {"threshold": 1.2}},
            "threshold",
        ),
        (
            "sim",
            {"type": "similarity", "config": {"algorithm": "bogus"}},
            "algorithm",
        ),
        (
            "logic",
            {"type": "logic_op", "config": {"operation": "xor"}},
            "operation",
        ),
        (
            "tr",
            {
                "type": "transform",
                "config": {"field": "title", "operation": "regex_replace", "pattern": "["},
            },
            "pattern",
        ),
        (
            "tr",
            {"type": "transform", "config": {"field": "title", "operation": "bogus_op"}},
            "operation",
        ),
    ],
)
def test_semantic_config_rejections(node_key, node_def, fragment):
    errors = _errors(_pipeline_yaml(node_key, node_def))
    assert any(fragment in e for e in errors), errors


@pytest.mark.parametrize(
    ("search_def", "fragment"),
    [
        ({"type": "search", "config": {"fields": ["search_everything"]}}, "fields"),
        (
            {
                "type": "search",
                "config": {"fields": ["search_title"], "max_results": 0},
            },
            "max_results",
        ),
        (
            {"type": "search", "config": {"fields": ["search_title"], "max_results": 9999}},
            "max_results",
        ),
        (
            {"type": "plex_search", "config": {"search_type": "bogus"}},
            "search_type",
        ),
    ],
)
def test_search_config_rejections(search_def, fragment):
    nodes = {
        "source": {"type": "track_source"},
        "search": search_def,
        "match": GOOD_MATCH,
        "output": {"type": "match_output"},
    }
    edges = [
        {"from": "source", "to": "search"},
        {"from": "search", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output"},
    ]
    errors = _errors(_yaml(nodes, edges))
    assert any(fragment in e for e in errors), errors


@pytest.mark.parametrize(
    ("match_def", "fragment"),
    [
        (
            {"type": "match_composite", "config": {"strategies": [{"type": "bogus"}]}},
            "strategies",
        ),
        (
            {
                "type": "match_composite",
                "config": {
                    "strategies": [{"type": "fuzzy", "title_threshold": 9}],
                },
            },
            "title_threshold",
        ),
        (
            {
                "type": "match_composite",
                "config": {
                    "strategies": [{"type": "album", "strategy": "bogus"}],
                },
            },
            "strategy",
        ),
        (
            {
                "type": "match_composite",
                "config": {
                    "strategies": [{"type": "fuzzy"}],
                    "mode": "bogus",
                },
            },
            "mode",
        ),
        ({"type": "match_composite", "config": {"strategies": []}}, "strategies"),
    ],
)
def test_composite_config_rejections(match_def, fragment):
    errors = _errors(_match_yaml(match_def))
    assert any(fragment in e for e in errors), errors


def test_valid_pipelines_still_validate():
    transform = {
        "type": "transform",
        "config": {"field": "title", "operation": "trim"},
    }
    validate_rule_yaml(_pipeline_yaml("tr", transform))
    validate_rule_yaml(_match_yaml(GOOD_MATCH))


# ── Degenerate graphs, handles, duplicates ────────────────────────


def test_direct_track_source_to_output_is_degenerate():
    yaml_text = _yaml(
        {
            "source": {"type": "track_source"},
            "output": {"type": "match_output"},
        },
        [{"from": "source", "to": "output"}],
    )
    errors = _errors(yaml_text)
    assert any("item_id" in e for e in errors)


def test_transform_only_output_is_degenerate():
    yaml_text = _pipeline_yaml(
        "tr", {"type": "transform", "config": {"field": "title", "operation": "trim"}}
    )
    # This pipeline DOES have search+match downstream, so it is valid; the
    # degenerate variant is transform straight into output.
    validate_rule_yaml(yaml_text)
    degenerate = _yaml(
        {
            "source": {"type": "track_source"},
            "tr": {"type": "transform", "config": {"field": "title", "operation": "trim"}},
            "output": {"type": "match_output"},
        },
        [{"from": "source", "to": "tr"}, {"from": "tr", "to": "output"}],
    )
    errors = _errors(degenerate)
    assert any("item_id" in e for e in errors)


def test_invalid_handles_rejected():
    nodes = {
        "source": {"type": "track_source"},
        "search": GOOD_SEARCH,
        "match": GOOD_MATCH,
        "output": {"type": "match_output"},
    }
    edges = [
        {"from": "source", "to": "search", "source_handle": "bogus_out"},
        {"from": "search", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output", "target_handle": "bogus_in"},
    ]
    errors = _errors(_yaml(nodes, edges))
    assert any("bogus_out" in e for e in errors)
    assert any("bogus_in" in e for e in errors)


def test_duplicate_target_handle_rejected_at_save_time():
    nodes = {
        "source": {"type": "track_source"},
        "s1": GOOD_SEARCH,
        "s2": GOOD_SEARCH,
        "match": GOOD_MATCH,
        "output": {"type": "match_output"},
    }
    edges = [
        {"from": "source", "to": "s1"},
        {"from": "source", "to": "s2"},
        {"from": "s1", "to": "match", "target_handle": "candidates"},
        {"from": "s2", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output"},
    ]
    errors = _errors(_yaml(nodes, edges))
    assert any("duplicate" in e.lower() for e in errors)


def test_cycle_rejected_without_recursion():
    yaml_text = _yaml(
        {
            "source": {"type": "track_source"},
            "output": {"type": "match_output"},
        },
        [{"from": "source", "to": "output"}, {"from": "output", "to": "source"}],
    )
    errors = _errors(yaml_text)
    assert any("cycle" in e.lower() for e in errors)


def test_deep_chain_validates_iteratively():
    # 1500 chained transforms: a recursive cycle check would RecursionError.
    nodes: dict = {"source": {"type": "track_source"}}
    edges: list = []
    prev = "source"
    transform = {"type": "transform", "config": {"field": "title", "operation": "trim"}}
    for i in range(1500):
        key = f"t{i}"
        nodes[key] = transform
        edges.append({"from": prev, "to": key})
        prev = key
    nodes["search"] = GOOD_SEARCH
    nodes["match"] = GOOD_MATCH
    nodes["output"] = {"type": "match_output"}
    edges += [
        {"from": prev, "to": "search"},
        {"from": "search", "to": "match", "target_handle": "candidates"},
        {"from": "match", "to": "output"},
    ]
    rule = validate_rule_yaml(_yaml(nodes, edges))
    assert rule.nodes["output"].type == "match_output"


# ── Executor: cycle, duplicate handles, true ancestors ────────────


async def test_executor_cycle_raises_validation_error():
    canvas = {
        "nodes": [
            {"id": "source", "type": "track_source", "config": {}},
            {"id": "output", "type": "match_output", "config": {}},
        ],
        "edges": [
            {"source": "source", "target": "output"},
            {"source": "output", "target": "source"},
        ],
    }
    with pytest.raises(ValidationError):
        await NodeGraphExecutor(SimpleNamespace()).execute(canvas, TrackMetadata(title="Song"))


async def test_executor_duplicate_target_handle_raises_validation_error():
    canvas = {
        "nodes": [
            {"id": "source", "type": "track_source", "config": {}},
            {"id": "s1", "type": "search", "config": {}},
            {"id": "s2", "type": "search", "config": {}},
            {"id": "match", "type": "match_fuzzy", "config": {}},
            {"id": "output", "type": "match_output", "config": {}},
        ],
        "edges": [
            {"source": "source", "target": "s1"},
            {"source": "source", "target": "s2"},
            {"source": "s1", "target": "match", "targetHandle": "candidates"},
            {"source": "s2", "target": "match", "targetHandle": "candidates"},
            {"source": "match", "target": "output"},
        ],
    }
    with pytest.raises(ValidationError):
        await NodeGraphExecutor(SimpleNamespace()).execute(canvas, TrackMetadata(title="Song"))


async def test_executor_reference_comes_from_true_ancestors_only():
    class _Target:
        async def search_library(self, **kwargs):  # noqa: ANN003
            return [
                {
                    "item_id": "1",
                    "title": "Song",
                    "artist_name": "Artist",
                    "album_name": "",
                    "duration_ms": 1000,
                }
            ]

        async def search_title_only(self, title: str):
            return await self.search_library(title=title)

        async def search_artist_tracks(self, artist: str, genre: str = ""):
            return await self.search_library(artist=artist)

    canvas = {
        "nodes": [
            {"id": "source", "type": "track_source", "config": {}},
            {
                "id": "noisy",
                "type": "transform",
                "config": {"field": "title", "operation": "trim"},
            },
            {
                "id": "other",
                "type": "transform",
                "config": {
                    "field": "title",
                    "operation": "replace",
                    "find": "Song",
                    "replacement": "Other",
                },
            },
            {"id": "search", "type": "search", "config": {"fields": ["search_title"]}},
            {"id": "match", "type": "match_fuzzy", "config": {}},
            {"id": "output", "type": "match_output", "config": {}},
        ],
        "edges": [
            {"source": "source", "target": "noisy"},
            {"source": "source", "target": "other"},
            {"source": "noisy", "target": "search"},
            {"source": "search", "target": "match", "targetHandle": "candidates"},
            {"source": "match", "target": "output"},
        ],
    }
    results = await NodeGraphExecutor(_Target()).execute(
        canvas, TrackMetadata(title="Song", artist_name="Artist")
    )
    # The reference must be the ancestor branch ("Song"), not the sibling
    # branch ("Other") that merely ran earlier in topological order.
    assert [r["item_id"] for r in results] == ["1"]


# ── Cross-rule first-success ──────────────────────────────────────

_VALID_RULE_YAML = _match_yaml(GOOD_MATCH)


async def test_engine_short_circuits_after_first_successful_rule():
    calls: list[int] = []

    class _Executor:
        async def execute(self, canvas, track):  # noqa: ANN001
            calls.append(1)
            return [{"item_id": "x"}]

    rules = [
        SimpleNamespace(id=1, name="First", priority=0, yaml_content=_VALID_RULE_YAML),
        SimpleNamespace(id=2, name="Second", priority=1, yaml_content=_VALID_RULE_YAML),
    ]
    engine = MatchEngine(SimpleNamespace())
    engine._executor = _Executor()

    matches = await engine.run(TrackMetadata(title="Song"), rules=rules)

    assert [m["item_id"] for m in matches] == ["x"]
    assert len(calls) == 1


async def test_engine_falls_through_when_first_rule_has_no_match():
    calls = {"n": 0}

    class _Executor:
        async def execute(self, canvas, track):  # noqa: ANN001
            calls["n"] += 1
            return [] if calls["n"] == 1 else [{"item_id": "y"}]

    rules = [
        SimpleNamespace(id=1, name="First", priority=0, yaml_content=_VALID_RULE_YAML),
        SimpleNamespace(id=2, name="Second", priority=1, yaml_content=_VALID_RULE_YAML),
    ]
    engine = MatchEngine(SimpleNamespace())
    engine._executor = _Executor()

    matches = await engine.run(TrackMetadata(title="Song"), rules=rules)

    assert calls["n"] == 2
    assert matches[0]["_rule_id"] == 2


# ── Title normalisation tiers ─────────────────────────────────────


def test_title_nfkc_tier_composed_equals_decomposed():
    composed = "Café del Mar"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    assert _match_titles(composed, decomposed) == 1.0


def test_title_diacritic_fold_is_second_tier():
    assert _match_titles("Café", "Cafe") == pytest.approx(0.98)
    assert _match_titles("Beyoncé", "Beyonce") == pytest.approx(0.98)


def test_title_fold_containment_below_strict_containment():
    # Contained "(Live)" marker discounts containment (Task 12): 0.85 * 0.75.
    assert _match_titles("Café", "Café (Live)") == pytest.approx(0.85 * 0.75)
    # Diacritic-folded containment (0.83) discounted the same way.
    assert _match_titles("Cafe", "Café (Live)") == pytest.approx(0.83 * 0.75)


def test_best_match_with_accented_title_variant():
    candidate = {
        "item_id": "1",
        "title": "Beyonce",
        "artist_name": "Beyoncé",
        "duration_ms": 200_000,
    }
    match = _best_match("Beyoncé", [candidate], search_artist="Beyoncé", search_duration_ms=200_000)
    assert match is not None
    assert match["item_id"] == "1"


# ── Deezer degradation / wrapping ─────────────────────────────────


class _FailingDeezerClient:
    async def get_trending_playlists(self, force: bool = False):
        raise DeezerAPIError("chart/0/playlists", "upstream boom")

    async def get_moods(self, force: bool = False):
        raise DeezerAPIError("editorial", "upstream boom")

    async def get_editorial_playlists(self, genre_id: str, force: bool = False):
        raise DeezerAPIError(f"editorial/{genre_id}/charts", "upstream boom")

    async def search_playlists(self, query: str, force: bool = False):
        raise DeezerAPIError("search/playlist", "upstream boom")

    async def get_playlist(self, playlist_id: str):
        raise DeezerAPIError(f"playlist/{playlist_id}", "upstream boom")


def _deezer_provider(monkeypatch):  # noqa: ANN001
    from src.app.core.explore.providers.deezer import DeezerExploreProvider

    monkeypatch.setattr(
        "src.app.core.explore.providers.deezer.get_deezer_client",
        lambda: _FailingDeezerClient(),
    )
    return DeezerExploreProvider()


async def test_deezer_explore_degrades_on_api_error(monkeypatch):
    provider = _deezer_provider(monkeypatch)
    assert (await provider.get_home()).sections == []
    assert await provider.get_moods() == []
    assert await provider.get_mood_playlists("132") == []
    assert await provider.search_playlists("mix") == []


async def test_deezer_source_wraps_api_error(monkeypatch):
    monkeypatch.setattr(
        "src.app.core.sources.deezer.get_deezer_client",
        lambda: _FailingDeezerClient(),
    )
    with pytest.raises(RuntimeError) as exc:
        await DeezerSource()._fetch_playlist("https://www.deezer.com/playlist/123")
    assert type(exc.value) is RuntimeError
    assert "Deezer API request failed" in str(exc.value)


# ── Plex duration-aware pre-selection ─────────────────────────────

_LEAVES_XML = (
    '<MediaContainer size="2">'
    '<Track key="/library/metadata/10" title="Song" grandparentTitle="Artist" '
    'parentTitle="Album" duration="400000" index="1"/>'
    '<Track key="/library/metadata/11" title="Song" grandparentTitle="Artist" '
    'parentTitle="Album" duration="200000" index="1"/>'
    "</MediaContainer>"
)

_SEARCH_XML = (
    '<MediaContainer size="1">'
    '<Directory type="artist" title="Artist" key="/library/artists/1/children"/>'
    "</MediaContainer>"
)


class _DurationHttp:
    async def get(self, url: str, params=None):  # noqa: ANN001
        class _Resp:
            def __init__(self, text: str) -> None:
                self.text = text

            def raise_for_status(self) -> None:
                return None

        return _Resp(_SEARCH_XML if url == "/search" else _LEAVES_XML)


class _DurationClient:
    def __init__(self) -> None:
        self.client = _DurationHttp()

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_plex_pre_selection_uses_duration():
    from src.app.core.targets.plex.search import PlexSearchManager

    manager = PlexSearchManager(_DurationClient())
    # Containment title (not exact, so the duration bypass for exact
    # title+artist does not apply): the 400s variant conflicts with the
    # 200s source duration and is penalised despite coming first.
    results = await manager._search_by_title_artist_album(
        title="Song Live", artist="Artist", duration_ms=200_000
    )
    assert [r["item_id"] for r in results] == ["/library/metadata/11"]
    assert results[0]["duration_ms"] == 200_000
