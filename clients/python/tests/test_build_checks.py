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
        f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8"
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
            f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n",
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
        payload = b"Name: ampy3-client\nVersion: 0.1.0\n"
        info = tarfile.TarInfo("ampy3_client-0.1.0/PKG-INFO")
        info.size = len(payload)
        if fmt == tarfile.PAX_FORMAT:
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
    assert problems == [f"sdist filename is {filename!r}, expected 'ampy3_client-0.1.0.tar.gz'"]
