"""The distribution check gates wheel shape and pax sdist headers."""

from __future__ import annotations

import gzip
import importlib.util
import io
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from quoin_devtools import client as shared_client

PROJECT_DIR = Path(__file__).resolve().parents[1]


def _load(name: str):
    path = PROJECT_DIR / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ampy3_client_scripts_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_project(
    tmp_path: Path, *, name: str = "ampy3-client", version: str = "0.1.0"
) -> tuple[Path, Path]:
    project = tmp_path / "project"
    dist = project / "dist"
    dist.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\nrequires-python = ">=3.14"\n',
        encoding="utf-8",
    )
    return project, dist


def _write_wheel(
    dist: Path,
    *,
    name: str = "ampy3-client",
    version: str = "0.1.0",
    filename: str = "ampy3_client-0.1.0-py3-none-any.whl",
) -> Path:
    wheel = dist / filename
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("ampy3_client/__init__.py", "")
        archive.writestr("ampy3_client/py.typed", "")
        archive.writestr("ampy3_client/models/_generated.py", "")
        archive.writestr(
            "ampy3_client-0.1.0.dist-info/METADATA",
            f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\nRequires-Python: >=3.14\n",
        )
    return wheel


def _write_sdist(
    dist: Path,
    *,
    filename: str = "ampy3_client-0.1.0.tar.gz",
    fmt: int = tarfile.PAX_FORMAT,
) -> Path:
    sdist = dist / filename
    with tarfile.open(sdist, "w:gz", format=fmt) as archive:
        payloads = {
            "PKG-INFO": b"Name: ampy3-client\nVersion: 0.1.0\n",
            "pyproject.toml": b"[project]\n",
        }
        for index, (relative, payload) in enumerate(payloads.items()):
            info = tarfile.TarInfo(f"ampy3_client-0.1.0/{relative}")
            info.size = len(payload)
            if index == 0 and fmt == tarfile.PAX_FORMAT:
                info.pax_headers = {"comment": "pax"}
            archive.addfile(info, io.BytesIO(payload))
    return sdist


def _header(sdist: Path) -> bytes:
    with gzip.open(sdist, "rb") as archive:
        return archive.read(512)


def test_pax_sdist_passes(tmp_path: Path) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    sdist = _write_sdist(dist)
    header = _header(sdist)
    assert header[156:157] == b"x"
    assert header[257:265] == b"ustar\x0000"
    assert module.check_distributions(project, dist) == []


def test_main_accepts_pax_sdist_and_wheel(tmp_path: Path, monkeypatch, capsys) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    _write_sdist(dist)
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    monkeypatch.setattr(module, "DIST_DIR", dist)
    assert module.main() == 0
    assert "sdist OK" in capsys.readouterr().out


def test_gnu_sdist_fails(tmp_path: Path, monkeypatch, capsys) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    sdist = _write_sdist(dist, fmt=tarfile.GNU_FORMAT)
    assert _header(sdist)[257:265] == b"ustar  \x00"
    problems = module.check_distributions(project, dist)
    assert any("GNU tar headers" in problem for problem in problems)
    monkeypatch.setattr(module, "PROJECT_DIR", project)
    monkeypatch.setattr(module, "DIST_DIR", dist)
    assert module.main() == 1
    assert "GNU tar headers" in capsys.readouterr().err


def test_missing_sdist_fails(tmp_path: Path) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    problems = module.check_distributions(project, dist)
    assert problems == [f"expected exactly one sdist in {dist}, found 0"]


def test_extra_sdist_fails(tmp_path: Path) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    _write_sdist(dist)
    _write_sdist(dist, filename="ampy3_client-0.1.0-extra.tar.gz")
    problems = module.check_distributions(project, dist)
    assert problems == [f"expected exactly one sdist in {dist}, found 2"]


@pytest.mark.parametrize(
    "filename",
    [
        "ampy3_client-9.9.9.tar.gz",
        "ampy3_mcp-0.1.0.tar.gz",
    ],
)
def test_sdist_name_or_version_mismatch_fails(tmp_path: Path, filename: str) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    _write_wheel(dist)
    _write_sdist(dist, filename=filename)
    problems = module.check_distributions(project, dist)
    assert problems == [f"unexpected sdist name {filename!r} (want 'ampy3_client-0.1.0.tar.gz')"]


def test_missing_generated_models_fails(tmp_path: Path) -> None:
    module = _load("check_wheel")
    project, dist = _write_project(tmp_path)
    wheel = dist / "ampy3_client-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("ampy3_client/__init__.py", "")
        archive.writestr("ampy3_client/py.typed", "")
        archive.writestr(
            "ampy3_client-0.1.0.dist-info/METADATA",
            "Metadata-Version: 2.4\nName: ampy3-client\nVersion: 0.1.0\nRequires-Python: >=3.14\n",
        )
    _write_sdist(dist)
    problems = module.check_distributions(project, dist)
    assert any("ampy3_client/models/_generated.py" in problem for problem in problems)


def test_script_delegates_distribution_checks_to_shared_package(tmp_path: Path) -> None:
    module = _load("check_wheel")
    source = (PROJECT_DIR / "scripts" / "check_wheel.py").read_text(encoding="utf-8")
    assert module.shared_check_distributions is shared_client.check_distributions
    assert module.spec_from_pyproject is shared_client.spec_from_pyproject
    project, _dist = _write_project(tmp_path)
    spec = module.build_spec(project)
    assert spec.distribution == "ampy3-client"
    assert spec.version == "0.1.0"
    assert spec.package == "ampy3_client"
    assert spec.expected_python == ">=3.14"
    assert spec.require_sdist_pax_headers is True
    entries = spec.wheel_entries()
    assert "ampy3_client/__init__.py" in entries
    assert "ampy3_client/py.typed" in entries
    assert "ampy3_client/models/_generated.py" in entries
    for duplicate in (
        "def _check_wheel",
        "def _check_sdist_headers",
        "def _metadata",
        "def _sdist_filename",
        "_GNU_TAR_MAGIC",
        "import gzip",
        "import tarfile",
        "import tomllib",
        "import zipfile",
        "import zlib",
    ):
        assert duplicate not in source, duplicate
