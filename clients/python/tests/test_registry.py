"""The declarative operation registry and its validation rules."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from ampy3_client.errors import ConfigurationError
from ampy3_client.operations import default_registry
from ampy3_client.registry import OperationRegistry, PaginationKind, Scope
from ampy3_client.registry import main as registry_main

PROJECT_DIR = Path(__file__).resolve().parents[1]


def _base():
    return default_registry().get("system.version")


def test_default_registry_is_valid_and_has_44_operations() -> None:
    registry = default_registry()
    registry.validate()
    assert len(registry) == 44
    assert len(set(registry.ids())) == 44
    routes = {(op.method, op.path) for op in registry}
    assert len(routes) == 44


def test_default_registry_keeps_trailing_slash_paths() -> None:
    paths = {op.path for op in default_registry()}
    assert "/api/v1/playlists/" in paths
    assert "/api/v1/schedules/" in paths
    assert "/api/v1/sources/" in paths
    assert "/api/v1/targets/" in paths


@pytest.mark.parametrize(
    ("operations", "expected"),
    [
        ([_base(), replace(_base(), path="/api/v1/other")], "duplicate operation id"),
        ([_base(), replace(_base(), id="other")], "duplicate route"),
        (
            [
                replace(
                    _base(),
                    path="/api/v1/syncs/{sync_id}/tracks",
                    path_params=(),
                )
            ],
            "not declared in path_params",
        ),
        (
            [replace(_base(), method="POST", required_scope=Scope.READ)],
            "read scope on unsafe method",
        ),
        ([replace(_base(), required_scope=Scope.WRITE)], "write scope on safe method"),
        ([replace(_base(), api_version="v2")], "unknown api_version"),
        (
            [
                replace(
                    _base(),
                    method="POST",
                    required_scope=Scope.WRITE,
                    retry_safe=True,
                    retry_reason="",
                )
            ],
            "needs a retry_reason",
        ),
        (
            [
                replace(
                    _base(),
                    method="POST",
                    required_scope=Scope.WRITE,
                    pagination=PaginationKind.LIMIT_OFFSET,
                )
            ],
            "pagination on non-GET",
        ),
        ([replace(_base(), path="/v1/system/version")], "must include the /api prefix"),
        ([replace(_base(), method="FETCH")], "unsupported HTTP method"),
        (
            [replace(_base(), path="/api/v1/x/{a}/{a}", path_params=("a", "a"))],
            "path_params contains duplicates",
        ),
        (
            [replace(_base(), path="/api/v1/x", path_params=("a",))],
            "does not appear in the path",
        ),
        (
            [replace(_base(), pagination=PaginationKind.LIMIT_OFFSET, page_size_cap=0)],
            "page_size_cap must be >= 1",
        ),
        ([replace(_base(), page_size_cap=10)], "page_size_cap on a non-paginated operation"),
    ],
)
def test_incoherent_registries_are_rejected(operations, expected) -> None:
    with pytest.raises(ConfigurationError, match=expected):
        OperationRegistry(operations).validate()


def test_registry_cli_check_passes(capsys) -> None:
    assert registry_main(["--check"]) == 0
    captured = capsys.readouterr()
    assert "registry OK: 44 operations" in captured.out
    assert "system.version" in captured.out


def test_the_module_cli_runs_without_a_runpy_warning() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "ampy3_client", "--check"],
        cwd=PROJECT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "registry OK: 44 operations" in result.stdout
    assert "RuntimeWarning" not in result.stderr


def test_registry_cli_check_fails_for_an_invalid_table(monkeypatch, capsys) -> None:
    import ampy3_client.operations as operations_module

    invalid = OperationRegistry([replace(_base(), required_scope=Scope.WRITE)])
    monkeypatch.setattr(operations_module, "default_registry", lambda: invalid)
    assert registry_main(["--check"]) == 1
    assert "registry check failed" in capsys.readouterr().err
