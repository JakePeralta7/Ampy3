"""Tmp-path tests for bump_version.py: shared versions, check/increment and write atomicity.

The module-level ``REPO_ROOT`` is pointed at a throwaway tree so the real
version files are never touched. The atomic/rollback guarantees come from the
exact-pinned ``quoin-devtools`` shared versioning helper; these tests verify
Ampy3's target map, CLI/output/exit codes and the integration still roll back
on a write failure, including the single mcp file that carries both its project
version and the exact ``ampy3-client`` pin.
"""

import importlib.util
from pathlib import Path

import pytest
from quoin_devtools import versioning as shared_versioning

REPO_ROOT = Path(__file__).resolve().parents[1]

MCP_PYPROJECT = "mcp/ampy3-mcp/pyproject.toml"
MCP_PIN = "mcp/ampy3-mcp/pyproject.toml (ampy3-client pin)"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "bump_version_under_test", REPO_ROOT / "tools" / "bump_version.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bump_version = _load_module()


@pytest.fixture
def version_tree(tmp_path, monkeypatch):
    """A minimal shared version tree at version 1.2.3 (5 files + mcp pin)."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "ampy3"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    (tmp_path / "app").mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text('__version__ = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        '{\n  "name": "ampy3-web",\n  "version": "1.2.3"\n}\n', encoding="utf-8"
    )
    (tmp_path / "clients" / "python").mkdir(parents=True)
    (tmp_path / "clients" / "python" / "pyproject.toml").write_text(
        '[project]\nname = "ampy3-client"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    mcp_dir = tmp_path / "mcp" / "ampy3-mcp"
    mcp_dir.mkdir(parents=True)
    mcp_pyproject = mcp_dir / "pyproject.toml"
    mcp_pyproject.write_text(
        '[project]\nname = "ampy3-mcp"\nversion = "1.2.3"\ndependencies = [\n'
        "    # First-party client pinned exactly; resolved from PyPI.\n"
        '    "ampy3-client==1.2.3",\n    "mcp>=2.3,<3",\n]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(bump_version, "REPO_ROOT", tmp_path)
    return tmp_path


def _versions(tree: Path) -> dict[str, str | None]:
    return {
        target.name: bump_version.read_current(target.name)
        for target in bump_version.VERSION_TARGETS
    }


def test_target_map_preserves_ampy3_sources():
    targets = {target.name: target for target in bump_version.VERSION_TARGETS}
    assert list(targets) == [
        "pyproject.toml",
        "__init__.py",
        "package.json",
        MCP_PYPROJECT,
        MCP_PIN,
        "clients/python/pyproject.toml",
    ]
    assert targets["pyproject.toml"].path == "pyproject.toml"
    assert targets["pyproject.toml"].section == "project"
    assert targets["__init__.py"].path == "app/__init__.py"
    assert targets["__init__.py"].format == "semver"
    assert targets["package.json"].path == "web/package.json"
    assert targets["package.json"].root_json_key == "version"
    assert targets["package.json"].format == "semver"
    assert targets[MCP_PYPROJECT].path == MCP_PYPROJECT
    assert targets[MCP_PYPROJECT].section == "project"
    assert targets[MCP_PIN].path == MCP_PYPROJECT
    assert targets[MCP_PIN].format == "literal"
    assert targets["clients/python/pyproject.toml"].path == "clients/python/pyproject.toml"
    assert bump_version.REPO_ROOT == REPO_ROOT
    assert bump_version.CANONICAL_TARGET == "pyproject.toml"


def test_check_passes_when_all_locations_agree(version_tree, capsys):
    bump_version.check()  # no SystemExit
    out = capsys.readouterr().out
    assert "Canonical version: 1.2.3" in out
    assert out.count(" OK") == 6
    assert set(_versions(version_tree).values()) == {"1.2.3"}


@pytest.mark.parametrize(
    "target",
    [
        "pyproject.toml",
        "__init__.py",
        "package.json",
        "clients/python/pyproject.toml",
        MCP_PYPROJECT,
        MCP_PIN,
    ],
)
def test_check_fails_when_any_shared_location_is_tampered(version_tree, target):
    target_path = next(t.path for t in bump_version.VERSION_TARGETS if t.name == target)
    path = version_tree / target_path
    text = path.read_text(encoding="utf-8")
    if target == MCP_PIN:
        text = text.replace("ampy3-client==1.2.3", "ampy3-client==9.9.9")
    elif target == MCP_PYPROJECT:
        text = text.replace('version = "1.2.3"', 'version = "9.9.9"')
    else:
        text = text.replace("1.2.3", "9.9.9")
    path.write_text(text, encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        bump_version.check()
    assert excinfo.value.code == 1


def test_check_passes_on_the_real_repository(capsys):
    bump_version.check()
    out = capsys.readouterr().out
    assert "Canonical version: " in out
    assert out.count(" OK") == 6
    assert "MISMATCH" not in out


@pytest.mark.parametrize(
    ("argument", "expected"),
    [("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0"), ("4.5.6", "4.5.6")],
)
def test_bump_updates_every_location(version_tree, argument, expected, capsys):
    bump_version.bump(argument)

    assert set(_versions(version_tree).values()) == {expected}
    assert bump_version.read_current("pyproject.toml") == expected
    mcp_text = (version_tree / MCP_PYPROJECT).read_text(encoding="utf-8")
    assert f'version = "{expected}"' in mcp_text
    assert f'"ampy3-client=={expected}"' in mcp_text
    assert "1.2.3" not in mcp_text
    out = capsys.readouterr().out
    assert f"Bumping version 1.2.3 -> {expected}" in out
    assert "Verifying..." in out
    assert "Done." in out
    assert "Next: run `uv lock`" in out


def test_bump_writes_five_files_and_never_splits_mcp(version_tree, monkeypatch):
    real_write = shared_versioning._write_text_atomic
    written: list[Path] = []

    def spy_write(path, text):
        written.append(Path(path))
        return real_write(path, text)

    monkeypatch.setattr(shared_versioning, "_write_text_atomic", spy_write)
    bump_version.bump("2.0.0")

    mcp_path = version_tree / MCP_PYPROJECT
    assert len(written) == 5
    assert written.count(mcp_path) == 1
    assert len(set(written)) == 5


def test_bump_keeps_mcp_dockerfile_test_pin_expectation_dynamic(version_tree, monkeypatch):
    """The real mcp Dockerfile test must pass after a shared version bump."""
    test_path = REPO_ROOT / "mcp" / "ampy3-mcp" / "tests" / "test_dockerfile.py"
    spec = importlib.util.spec_from_file_location("mcp_test_dockerfile", test_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    bump_version.bump("2.0.0")
    dockerfile = version_tree / "mcp" / "ampy3-mcp" / "Dockerfile"
    dockerfile.write_text(
        "# uv export --frozen --no-dev --no-emit-project\n"
        "# uv pip install --target=/install -r requirements.txt\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "DOCKERFILE", dockerfile)
    monkeypatch.setattr(module, "PYPROJECT", version_tree / MCP_PYPROJECT)

    module.test_dependencies_come_from_the_locked_pypi_export()


def test_bump_to_current_version_is_a_noop(version_tree, capsys):
    bump_version.bump("1.2.3")
    assert set(_versions(version_tree).values()) == {"1.2.3"}
    assert "Version is already 1.2.3; nothing to change." in capsys.readouterr().out


@pytest.mark.parametrize("raw", ["1.2", "0.2.0-alpha.1", "v1.2.3", "nope"])
def test_bump_rejects_invalid_version(version_tree, raw, capsys):
    with pytest.raises(SystemExit) as excinfo:
        bump_version.bump(raw)
    assert excinfo.value.code == 1
    assert f"Invalid version {raw!r}" in capsys.readouterr().out
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_bump_dry_run_reports_changes_and_writes_nothing(version_tree, capsys):
    bump_version.bump("2.0.0", dry_run=True)
    out = capsys.readouterr().out
    assert "Bumping version 1.2.3 -> 2.0.0" in out
    assert "(dry run: nothing written)" in out
    assert "Verifying..." not in out
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_bump_only_updates_root_package_json_and_exact_client_pin(version_tree):
    package = version_tree / "web" / "package.json"
    package.write_text(
        '{\n  "name": "ampy3-web",\n  "version": "1.2.3",\n'
        '  "dependencies": {"nested": {"version": "9.9.9"}}\n}\n',
        encoding="utf-8",
    )
    mcp = version_tree / MCP_PYPROJECT
    mcp.write_text(
        mcp.read_text(encoding="utf-8").replace(
            '    "mcp>=2.3,<3",\n',
            '    "mcp>=2.3,<3",\n    "not-ampy3-client==9.9.9",\n',
        ),
        encoding="utf-8",
    )

    bump_version.bump("2.0.0")

    package_text = package.read_text(encoding="utf-8")
    assert '  "version": "2.0.0"' in package_text
    assert '"nested": {"version": "9.9.9"}' in package_text
    mcp_text = mcp.read_text(encoding="utf-8")
    assert '"ampy3-client==2.0.0"' in mcp_text
    assert '"not-ampy3-client==9.9.9"' in mcp_text


def test_main_preserves_cli_output_and_exit_codes(version_tree, capsys):
    assert bump_version.main(["check"]) == 0
    assert "Canonical version: 1.2.3" in capsys.readouterr().out

    assert bump_version.main([]) == 1
    assert capsys.readouterr().out.startswith("Usage: python tools/bump_version.py")

    assert bump_version.main(["not-a-version"]) == 1
    assert "Invalid version 'not-a-version'" in capsys.readouterr().out

    assert bump_version.main(["patch"]) == 0
    captured = capsys.readouterr()
    assert "Bumping version 1.2.3 -> 1.2.4" in captured.out
    assert "Done." in captured.out

    (version_tree / "web" / "package.json").write_text(
        '{"name": "ampy3-web", "version": "9.9.9"}\n', encoding="utf-8"
    )
    assert bump_version.main(["check"]) == 1
    assert "9.9.9" in capsys.readouterr().out


def test_failed_write_rolls_back_everything(version_tree, monkeypatch):
    """Partial-write safety: a failure at any write leaves no split versions."""
    real_write = shared_versioning._write_text_atomic

    def flaky_writer(fail_at):
        """Build a write stub that fails on the ``fail_at``-th call."""
        calls = {"count": 0}

        def flaky_write(path, text):
            calls["count"] += 1
            if calls["count"] == fail_at:
                raise OSError("simulated disk failure")
            return real_write(path, text)

        return flaky_write

    # Five unique files are written; fail at each write position. One of these
    # happens after the multi-target mcp file was written, so its rollback
    # must restore both the version and the ampy3-client pin together.
    for fail_at in range(1, 6):
        monkeypatch.setattr(shared_versioning, "_write_text_atomic", flaky_writer(fail_at))

        with pytest.raises(OSError, match="simulated disk failure"):
            bump_version.bump("2.0.0")

        # Any already-written file was rolled back; nothing moved.
        assert set(_versions(version_tree).values()) == {"1.2.3"}, fail_at
        mcp_text = (version_tree / MCP_PYPROJECT).read_text(encoding="utf-8")
        assert 'version = "1.2.3"' in mcp_text, fail_at
        assert '"ampy3-client==1.2.3"' in mcp_text, fail_at
        assert bump_version.read_current("pyproject.toml") == "1.2.3"
        # No temp-file residue from the atomic writes.
        assert not list(version_tree.rglob("*.tmp"))
