"""The public surface is importable, versioned and free of server imports."""

from __future__ import annotations

import importlib.metadata
import subprocess
import sys
from pathlib import Path

import ampy3_client
from ampy3_client.operations import default_registry
from ampy3_client.resources import typed_operation_ids

PROJECT_DIR = Path(__file__).resolve().parents[1]


def test_version_comes_from_the_installed_metadata() -> None:
    assert ampy3_client.__version__ == importlib.metadata.version("ampy3-client")


def test_every_exported_name_exists() -> None:
    for name in ampy3_client.__all__:
        assert hasattr(ampy3_client, name), name
    assert "models" in ampy3_client.__all__


def test_every_registry_id_is_typed() -> None:
    assert set(typed_operation_ids()) == set(default_registry().ids())


def test_importing_the_client_never_imports_the_server() -> None:
    program = (
        "import sys, ampy3_client; "
        "bad = [m for m in sys.modules if m == 'app' or m.startswith('app.') "
        "or m == 'src' or m.startswith('src.')]; "
        "print(bad); raise SystemExit(bool(bad))"
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=PROJECT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "[]"
