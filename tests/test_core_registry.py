"""Tests for the generic adapter registry and its four domain instances.

Two layers are covered:

* :class:`TypeRegistry` / :func:`bind_id` behaviour, on throwaway subclasses so
  no real registry is mutated.
* Wire-up: every domain registry must be populated after importing its package.
  Registration is an import-time side effect and the registries are
  process-global, so that check runs in a subprocess where no other test module
  can have imported (and populated) them first.
"""

import logging
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from src.app.core.registry import TypeRegistry, bind_id

REPO_ROOT = Path(__file__).resolve().parents[1]

_CHECK = """
import src.app.core.explore
import src.app.core.nodes
import src.app.core.sources
import src.app.core.targets
from src.app.core.explore.registry import ExploreRegistry
from src.app.core.nodes.registry import NodeRegistry
from src.app.core.sources.registry import SourceRegistry
from src.app.core.targets.registry import TargetRegistry

registries = (TargetRegistry, SourceRegistry, ExploreRegistry, NodeRegistry)
for registry in registries:
    print(f"{registry.__name__}={'|'.join(registry.ids())}")

print(f"distinct={len({id(registry._items) for registry in registries})}")
"""


@lru_cache(maxsize=1)
def _registry_ids() -> dict[str, list[str]]:
    # Importing a domain package pulls in settings (through the adapters), and
    # DATABASE_USERNAME/PASSWORD are mandatory deployment env vars — the test
    # job sets the same pair in CI.
    env = {
        **os.environ,
        "PYTHONPATH": "src",
        "DATABASE_USERNAME": os.environ.get("DATABASE_USERNAME", "test"),
        "DATABASE_PASSWORD": os.environ.get("DATABASE_PASSWORD", "test"),
    }
    result = subprocess.run(
        [sys.executable, "-c", _CHECK],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    ids: dict[str, list[str]] = {}
    for line in result.stdout.strip().splitlines():
        name, _, joined = line.partition("=")
        ids[name] = joined.split("|") if joined else []
    return ids


def test_every_registry_is_populated():
    ids = _registry_ids()

    assert ids["TargetRegistry"] == ["Jellyfin", "Plex"]
    assert ids["SourceRegistry"] == ["deezer", "youtube_music"]
    assert ids["ExploreRegistry"] == ["deezer", "youtube_music"]
    assert ids["NodeRegistry"], "node registry is empty — autoload skipped its modules"
    assert "match_fuzzy" in ids["NodeRegistry"]
    assert "search" in ids["NodeRegistry"]


def test_registries_do_not_share_storage():
    assert _registry_ids()["distinct"] == ["4"]


def test_registry_ids_match_platform_constants():
    from src.app.constants import (
        SOURCE_DEEZER,
        SOURCE_YOUTUBE_MUSIC,
        TARGET_JELLYFIN,
        TARGET_PLEX,
    )

    ids = _registry_ids()

    assert set(ids["TargetRegistry"]) == {TARGET_PLEX, TARGET_JELLYFIN}
    assert set(ids["SourceRegistry"]) == {SOURCE_YOUTUBE_MUSIC, SOURCE_DEEZER}


class _Adapter:
    pass


class _OtherAdapter:
    pass


def _registry(label: str = "thing") -> type[TypeRegistry[object]]:
    """Build a throwaway registry so tests never touch a real one."""

    class _Reg(TypeRegistry[object]):
        pass

    _Reg.label = label
    return _Reg


def test_subclasses_get_isolated_storage():
    first = _registry("first")
    second = _registry("second")

    first.register("x", _Adapter)

    assert first.ids() == ["x"]
    assert second.ids() == []


def test_get_unknown_lists_available_ids():
    registry = _registry("target")
    registry.register("Plex", _Adapter)

    with pytest.raises(KeyError, match="Unknown target 'Nope'. Available: Plex"):
        registry.get("Nope")


def test_get_on_empty_registry_says_none():
    registry = _registry("source")

    with pytest.raises(KeyError, match=r"Unknown source 'x'. Available: \(none\)"):
        registry.get("x")


def test_registering_same_class_twice_is_silent(caplog):
    registry = _registry()

    with caplog.at_level(logging.WARNING, logger="src.app.core.registry"):
        registry.register("a", _Adapter)
        registry.register("a", _Adapter)

    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_registering_a_different_class_warns(caplog):
    registry = _registry("target")

    with caplog.at_level(logging.WARNING, logger="src.app.core.registry"):
        registry.register("a", _Adapter)
        registry.register("a", _OtherAdapter)

    assert "Overwriting target 'a': _Adapter -> _OtherAdapter" in caplog.text


def test_bind_id_sets_missing_attribute():
    class _Bare:
        pass

    bind_id(_Bare, "widget", "widget_id")

    assert _Bare.widget_id == "widget"


def test_bind_id_rejects_contradicting_class_body():
    class _Declared:
        widget_id = "declared"

    with pytest.raises(ValueError, match="widget_id='declared' does not match"):
        bind_id(_Declared, "registered", "widget_id")


def test_clear_empties_the_registry():
    registry = _registry()
    registry.register("a", _Adapter)

    registry.clear()

    assert registry.ids() == []
    assert registry.classes() == []


def test_target_registry_clear_also_clears_factories():
    from src.app.core.targets.registry import TargetRegistry

    class _Reg(TargetRegistry):
        _factories = {}
        _factory_classes = {}

    _Reg.register("x", _Adapter, factory=lambda: None, factory_class=_OtherAdapter)  # type: ignore[arg-type]

    _Reg.clear()

    assert _Reg.ids() == []
    assert _Reg.factory_ids() == []
    assert _Reg.get_factory_class("x") is None
