"""The MCP distribution gate checks wheel shape and metadata."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest
from quoin_devtools import client as shared_client

PROJECT_DIR = Path(__file__).resolve().parents[1]
_REQUIRED_ENTRIES = (
    "ampy3_mcp/__init__.py",
    "ampy3_mcp/py.typed",
    "ampy3_mcp/server.py",
)


def _load(name: str):
    path = PROJECT_DIR / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ampy3_mcp_scripts_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_project(
    tmp_path: Path, *, name: str = "ampy3-mcp", version: str = "0.1.0"
) -> tuple[Path, Path]:
    project = tmp_path / "project"
    dist = project / "dist"
    dist.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\nrequires-python = ">=3.14"\n',
        encoding="utf-8",
    )
    return project, dist


def _metadata(
    *,
    name: str = "ampy3-mcp",
    version: str = "0.1.0",
    requires_python: str = ">=3.14",
) -> str:
    return (
        "Metadata-Version: 2.4\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        f"Requires-Python: {requires_python}\n"
    )


def _write_wheel(
    dist: Path,
    *,
    filename: str = "ampy3_mcp-0.1.0-py3-none-any.whl",
    entries: tuple[str, ...] = _REQUIRED_ENTRIES,
    metadata: str | None = None,
) -> Path:
    wheel = dist / filename
    payload = _metadata() if metadata is None else metadata
    with zipfile.ZipFile(wheel, "w") as archive:
        for entry in entries:
            archive.writestr(entry, "")
        archive.writestr("ampy3_mcp-0.1.0.dist-info/METADATA", payload)
    return wheel


def test_clean_wheel_passes_with_exact_cli_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    assert module.check_distributions(project, dist) == []
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    monkeypatch.setattr(module, "DIST_DIR", dist)
    assert module.main() == 0
    captured = capsys.readouterr()
    assert captured.out == "wheel OK: ampy3_mcp-0.1.0-py3-none-any.whl (4 entries)\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("ampy3_mcp-9.9.9-py3-none-any.whl", "unexpected wheel name"),
        ("ampy3_client-0.1.0-py3-none-any.whl", "unexpected wheel name"),
    ],
)
def test_wheel_filename_mismatch_fails(tmp_path: Path, filename: str, expected: str) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist, filename=filename)
    problems = module.check_distributions(project, dist)
    assert any(expected in problem for problem in problems)


def test_wheel_metadata_drift_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(
        dist,
        metadata=_metadata(name="other", version="9.9.9", requires_python=">=3.12"),
    )
    problems = module.check_distributions(project, dist)
    text = "\n".join(problems)
    assert "METADATA Name" in text
    assert "METADATA Version" in text
    assert "Requires-Python" in text
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    monkeypatch.setattr(module, "DIST_DIR", dist)
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "wheel check failed: METADATA Name" in captured.err
    assert "wheel check failed: METADATA Version" in captured.err
    assert "wheel check failed: METADATA Requires-Python" in captured.err


@pytest.mark.parametrize("missing", _REQUIRED_ENTRIES)
def test_missing_required_entry_fails(tmp_path: Path, missing: str) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    entries = tuple(entry for entry in _REQUIRED_ENTRIES if entry != missing)
    _write_wheel(dist, entries=entries)
    problems = module.check_distributions(project, dist)
    assert any("missing wheel entries" in problem and missing in problem for problem in problems)


@pytest.mark.parametrize(
    "forbidden",
    [
        "tests/test_server.py",
        "scripts/check_wheel.py",
        "ampy3_mcp/__pycache__/server.cpython-314.pyc",
        ".env",
        "ampy3_mcp/.env.local",
        "uv.lock",
        ".venv/pyvenv.cfg",
        "pyproject.toml",
    ],
)
def test_forbidden_entry_fails(tmp_path: Path, forbidden: str) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist, entries=(*_REQUIRED_ENTRIES, forbidden))
    problems = module.check_distributions(project, dist)
    assert any(
        "forbidden wheel entries" in problem and forbidden in problem for problem in problems
    )


def test_wheel_only_ignores_sdists(tmp_path: Path) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    (dist / "ampy3_mcp-0.1.0.tar.gz").write_text("not inspected", encoding="utf-8")
    assert module.check_distributions(project, dist) == []
    assert module.build_spec(project).check_sdist is False


def test_wheel_count_failures_match_shared_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    assert module.check_distributions(project, dist) == [
        f"expected exactly one wheel in {dist}, found 0"
    ]
    _write_wheel(dist)
    _write_wheel(dist, filename="ampy3_mcp-0.1.0-extra-py3-none-any.whl")
    assert module.check_distributions(project, dist) == [
        f"expected exactly one wheel in {dist}, found 2"
    ]
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    monkeypatch.setattr(module, "DIST_DIR", dist)
    assert module.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"expected exactly one wheel in {dist}, found 2" in captured.err


def test_script_delegates_distribution_checks_to_shared_package(
    tmp_path: Path,
) -> None:
    module = _load("check_wheel")
    source = (PROJECT_DIR / "scripts" / "check_wheel.py").read_text(encoding="utf-8")
    assert module.shared_check_distributions is shared_client.check_distributions
    assert module.spec_from_pyproject is shared_client.spec_from_pyproject
    project, _dist = _write_project(tmp_path)
    spec = module.build_spec(project)
    assert spec.distribution == "ampy3-mcp"
    assert spec.version == "0.1.0"
    assert spec.package == "ampy3_mcp"
    assert spec.expected_python == ">=3.14"
    assert spec.require_py_typed is True
    assert spec.check_sdist is False
    entries = spec.wheel_entries()
    assert "ampy3_mcp/__init__.py" in entries
    assert "ampy3_mcp/py.typed" in entries
    assert "ampy3_mcp/server.py" in entries
    assert 'PACKAGE = "ampy3_mcp"' in source
    assert "check_sdist=False" in source
    assert "wheel check failed:" in source
    assert "wheel OK:" in source
    for duplicate in (
        "def _metadata",
        "def _check_wheel",
        "_FORBIDDEN",
        "import re",
        "import tomllib",
        ".dist-info/METADATA",
    ):
        assert duplicate not in source, duplicate
