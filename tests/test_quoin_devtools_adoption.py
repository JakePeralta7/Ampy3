"""Adoption contract for shared ``quoin-devtools`` dev/CI tooling.

Ampy3 keeps host-owned configuration (its migration exemption registry and
repo-root-anchored paths, verify COMMANDS table, CI-only step exclusions,
PostgreSQL image/credential config and DATABASE_* environment mapping,
OpenAPI bootstrap/catch-all filter and committed target path, version target
map/CLI rules, test-database env names/scratch-database lifecycle, and the
client and ampy3-mcp generator/contract/wheel policies); the generic AST
lint rules, waivers/exemptions, CLI, workflow parsing and parity comparison,
argv step runner and PostgreSQL container/database context, OpenAPI JSON
render/check/export, version target/check/bump/atomic-rollback helpers,
PostgreSQL test-database URL normalization/destructive-name guard/quoting, and
client/MCP codegen/contract/distribution helpers come from the exact-pinned
package.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml
from quoin_devtools import migration_lint as shared_migration_lint
from quoin_devtools import pytest_helpers as shared_pytest_helpers
from quoin_devtools import testing as shared_testing
from quoin_devtools import verify as shared_verify
from quoin_devtools import versioning as shared_versioning

import scripts.migration_lint as ampy3_migration_lint
from tests import postgres as ampy3_postgres
from tools import bump_version as ampy3_bump_version
from tools import verify as ampy3_verify

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_LINT_SCRIPT = ROOT / "scripts" / "migration_lint.py"
CI_PARITY_TEST = ROOT / "tests" / "test_ci_parity.py"
VERIFY_SCRIPT = ROOT / "tools" / "verify.py"
BUMP_VERSION_SCRIPT = ROOT / "tools" / "bump_version.py"
POSTGRES_HELPER = ROOT / "tests" / "postgres.py"
CONFTEST_PATH = ROOT / "tests" / "conftest.py"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PG_TEST_MODULES = (
    "test_backup.py",
    "test_celery_e2e.py",
    "test_migrations.py",
    "test_phase0_bulk_expire_probe.py",
    "test_phase0_deleted_revision_probe.py",
    "test_pipeline_uow.py",
    "test_service_uow.py",
    "test_task7_dispatch.py",
    "test_task8_matching.py",
    "test_task13_performance.py",
)
EXPORT_OPENAPI_SCRIPT = ROOT / "tools" / "export_openapi.py"
CLIENT_DIR = ROOT / "clients" / "python"
GENERATE_MODELS_SCRIPT = CLIENT_DIR / "scripts" / "generate_models.py"
CONTRACT_SCRIPT = CLIENT_DIR / "scripts" / "check_openapi_contract.py"
WHEEL_SCRIPT = CLIENT_DIR / "scripts" / "check_wheel.py"
MCP_DIR = ROOT / "mcp" / "ampy3-mcp"
MCP_WHEEL_SCRIPT = MCP_DIR / "scripts" / "check_wheel.py"
QUOIN_DEVTOOLS_WHEEL_HASH = (
    "sha256:2475df95a42c1e2f793225ce7522ed4ff9b7e78955f7f11a63e53da558aa5e44"
)


def test_quoin_devtools_dev_pin_and_pypi_lock() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dev_dependencies = project["project"]["optional-dependencies"]["dev"]
    quoin = [
        dependency
        for dependency in dev_dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-devtools")
    ]
    assert quoin == ["quoin-devtools==0.1.0"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = [entry for entry in lock["package"] if entry["name"] == "quoin-devtools"]
    assert len(packages) == 1
    package = packages[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    assert package.get("dependencies", []) == []
    artifacts = [package["sdist"], *package["wheels"]]
    assert artifacts
    assert all(
        artifact["url"].startswith("https://files.pythonhosted.org/") for artifact in artifacts
    )
    assert package["wheels"][0]["hash"] == QUOIN_DEVTOOLS_WHEEL_HASH
    dev_requirements = (ROOT / "requirements-dev.lock").read_text(encoding="utf-8")
    runtime_requirements = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    assert "quoin-devtools==0.1.0" in dev_requirements
    assert QUOIN_DEVTOOLS_WHEEL_HASH.removeprefix("sha256:") in dev_requirements
    assert "quoin-devtools==" not in runtime_requirements


def test_migration_lint_script_delegates_to_shared_package() -> None:
    source = MIGRATION_LINT_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.migration_lint import" in source
    assert ampy3_migration_lint.LintIssue is shared_migration_lint.LintIssue
    assert ampy3_migration_lint.lint_directory is shared_migration_lint.lint_directory
    assert ampy3_migration_lint.lint_revision_source is shared_migration_lint.lint_revision_source
    assert ampy3_migration_lint.lint_repository is shared_migration_lint.lint_repository
    assert ampy3_migration_lint.RULES == shared_migration_lint.RULES
    for duplicate in (
        "def lint_revision_source",
        "def lint_directory",
        "def _call_violations",
        "RULES: dict[str, str] = {",
        "import ast",
    ):
        assert duplicate not in source, duplicate


def test_migration_lint_keeps_ampy3_repo_path_config() -> None:
    config = ampy3_migration_lint.AMPY3_CONFIG
    assert config.repo_root == ROOT
    assert config.resolved_versions_dir == ROOT / "alembic" / "versions"
    assert config.resolved_exemptions_path is None
    assert config.exemptions_filename == "migration_lint_exemptions.toml"
    assert (
        config.resolved_versions_dir.parent / config.exemptions_filename
        == ROOT / "alembic" / "migration_lint_exemptions.toml"
    )
    assert (ROOT / "alembic" / "migration_lint_exemptions.toml").is_file()
    assert ampy3_migration_lint.lint_repository(config) == []


def test_migration_lint_cli_keeps_repo_default_and_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert ampy3_migration_lint.main([]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"migration-lint: OK ({ROOT / 'alembic' / 'versions'})\n"
    assert captured.err == ""

    assert ampy3_migration_lint.main([str(tmp_path / "missing")]) == 2
    error = capsys.readouterr()
    assert error.out == ""
    assert "migration-lint: Alembic versions directory not found" in error.err

    # Explicit relative paths resolve against the process cwd and keep the
    # pre-migration relative output form.
    monkeypatch.chdir(ROOT)
    assert ampy3_migration_lint.main(["alembic/versions"]) == 0
    relative = capsys.readouterr()
    assert relative.out == "migration-lint: OK (alembic/versions)\n"
    assert relative.err == ""

    monkeypatch.chdir(tmp_path)
    assert ampy3_migration_lint.main(["alembic/versions"]) == 2
    missing_relative = capsys.readouterr()
    assert missing_relative.out == ""
    assert "migration-lint: Alembic versions directory not found: alembic/versions" in (
        missing_relative.err
    )


def _write_repo(root: Path, body: str = '    op.drop_column("agents", "legacy")\n') -> Path:
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / "0001_test.py").write_text(
        "from __future__ import annotations\n\n"
        "from alembic import op\n\n"
        'revision = "0001"\n'
        "down_revision = None\n\n\n"
        "def upgrade() -> None:\n" + body,
        encoding="utf-8",
    )
    return versions


def test_migration_lint_cli_honors_explicit_repo_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing-repo"
    assert ampy3_migration_lint.main(["--repo-root", str(missing)]) == 2
    error = capsys.readouterr()
    assert error.out == ""
    assert "migration-lint: Alembic versions directory not found" in error.err
    assert str(missing / "alembic" / "versions") in error.err

    assert ampy3_migration_lint.main([f"--repo-root={missing}"]) == 2
    equals_form = capsys.readouterr()
    assert equals_form.out == ""
    assert str(missing / "alembic" / "versions") in equals_form.err

    # Shared argparse accepts unambiguous long-option abbreviations; --repo
    # must not fall through to Ampy3's repo-root default (false green).
    assert ampy3_migration_lint.main(["--repo", str(missing)]) == 2
    abbreviated_missing = capsys.readouterr()
    assert abbreviated_missing.out == ""
    assert str(missing / "alembic" / "versions") in abbreviated_missing.err

    assert ampy3_migration_lint.main([f"--repo={missing}"]) == 2
    abbreviated_equals = capsys.readouterr()
    assert abbreviated_equals.out == ""
    assert str(missing / "alembic" / "versions") in abbreviated_equals.err

    invalid = tmp_path / "invalid-repo"
    (invalid / "alembic").mkdir(parents=True)
    (invalid / "alembic" / "versions").write_text("not a directory\n", encoding="utf-8")
    assert ampy3_migration_lint.main(["--repo-root", str(invalid)]) == 2
    invalid_path = capsys.readouterr()
    assert invalid_path.out == ""
    assert "migration-lint: Alembic versions directory not found" in invalid_path.err

    repo = tmp_path / "repo"
    versions = _write_repo(repo)
    assert ampy3_migration_lint.main(["--repo-root", str(repo)]) == 1
    violation = capsys.readouterr()
    assert "MIG001" in violation.out
    assert "migration-lint: 1 issue(s) found" in violation.err

    assert ampy3_migration_lint.main(["--repo", str(repo)]) == 1
    abbreviated_violation = capsys.readouterr()
    assert "MIG001" in abbreviated_violation.out
    assert "migration-lint: 1 issue(s) found" in abbreviated_violation.err

    assert ampy3_migration_lint.main(["--repo-root", str(repo), "alembic/versions"]) == 1
    relative_versions = capsys.readouterr()
    assert "MIG001" in relative_versions.out
    assert f"{versions / '0001_test.py'}:10:" in relative_versions.out

    # Relative --exemptions resolves against the caller-supplied repo root.
    (repo / "custom_exemptions.toml").write_text(
        "[[exemptions]]\n"
        'file = "0001_test.py"\n'
        'rule = "MIG001"\n'
        'reason = "tmp repo fixture simulating a shipped revision"\n',
        encoding="utf-8",
    )
    assert (
        ampy3_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "custom_exemptions.toml"]
        )
        == 0
    )
    fixed = capsys.readouterr()
    assert fixed.out == f"migration-lint: OK ({versions})\n"
    assert fixed.err == ""

    assert (
        ampy3_migration_lint.main(["--repo", str(repo), "--exemptions", "custom_exemptions.toml"])
        == 0
    )
    abbreviated_fixed = capsys.readouterr()
    assert abbreviated_fixed.out == f"migration-lint: OK ({versions})\n"
    assert abbreviated_fixed.err == ""


def test_migration_lint_relative_exemptions_resolve_against_cwd(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    _write_repo(repo)
    (tmp_path / "cwd_exemptions.toml").write_text(
        "[[exemptions]]\n"
        'file = "0001_test.py"\n'
        'rule = "MIG001"\n'
        'reason = "tmp repo fixture simulating a shipped revision"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    assert (
        ampy3_migration_lint.main(["repo/alembic/versions", "--exemptions", "cwd_exemptions.toml"])
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == "migration-lint: OK (repo/alembic/versions)\n"
    assert captured.err == ""


def test_migration_lint_repo_root_detection_matches_argparse_semantics() -> None:
    assert ampy3_migration_lint._has_repo_root(["--repo-root", "repo"])
    assert ampy3_migration_lint._has_repo_root(["--repo", "repo"])
    assert ampy3_migration_lint._has_repo_root(["--rep", "repo"])
    assert ampy3_migration_lint._has_repo_root(["--r", "repo"])
    assert ampy3_migration_lint._has_repo_root(["--repo=repo"])
    assert not ampy3_migration_lint._has_repo_root(["--", "--repo", "repo"])
    assert not ampy3_migration_lint._has_repo_root(["--repo-rootx", "repo"])
    assert not ampy3_migration_lint._has_repo_root(["--exemptions-filename", "x.toml"])
    assert not ampy3_migration_lint._has_repo_root(["alembic/versions"])


def test_migration_lint_cli_rejects_bad_exemption_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "bad-registry-repo"
    _write_repo(repo, "    pass\n")

    assert (
        ampy3_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "missing_exemptions.toml"]
        )
        == 1
    )
    missing = capsys.readouterr()
    assert "EXEMPTION" in missing.out
    assert "could not read exemption registry" in missing.out
    assert "migration-lint: 1 issue(s) found" in missing.err

    (repo / "malformed_exemptions.toml").write_text("[[exemptions]\n", encoding="utf-8")
    assert (
        ampy3_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "malformed_exemptions.toml"]
        )
        == 1
    )
    malformed = capsys.readouterr()
    assert "EXEMPTION" in malformed.out
    assert "malformed exemption registry TOML" in malformed.out
    assert "migration-lint: 1 issue(s) found" in malformed.err


def test_migration_lint_cli_auto_discovers_exemption_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "auto-exemption-repo"
    versions = _write_repo(repo)
    assert ampy3_migration_lint.main(["--repo-root", str(repo)]) == 1
    assert "MIG001" in capsys.readouterr().out

    (repo / "alembic" / "migration_lint_exemptions.toml").write_text(
        "[[exemptions]]\n"
        'file = "0001_test.py"\n'
        'rule = "MIG001"\n'
        'reason = "tmp repo fixture simulating a shipped revision"\n',
        encoding="utf-8",
    )
    assert ampy3_migration_lint.main(["--repo-root", str(repo)]) == 0
    fixed = capsys.readouterr()
    assert fixed.out == f"migration-lint: OK ({versions})\n"
    assert fixed.err == ""


def test_ci_parity_tests_delegate_generic_parsing_to_package() -> None:
    source = CI_PARITY_TEST.read_text(encoding="utf-8")
    assert "from quoin_devtools.ci_parity import" in source
    for symbol in (
        "assert_ci_parity",
        "check_ci_parity",
        "extract_commands_ast",
        "parse_workflow_commands",
        "parse_workflow_steps",
    ):
        assert symbol in source, symbol
    for duplicate in (
        "def _run_commands",
        "def _verify_commands",
        "def _block_scalar",
        "def _normalize(",
        "def _normalized_set(",
        "_RUN_LINE =",
        "import ast",
        "import yaml",
    ):
        assert duplicate not in source, duplicate


def test_verify_script_delegates_runner_and_postgres_helpers_to_package() -> None:
    source = VERIFY_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.verify import" in source
    assert ampy3_verify.PostgresDatabase is shared_verify.PostgresDatabase
    assert ampy3_verify.docker_available is shared_verify.docker_available
    assert ampy3_verify.parse_steps is shared_verify.parse_steps
    assert ampy3_verify.postgres_database is shared_verify.postgres_database
    assert ampy3_verify.read_postgres_image is shared_verify.read_postgres_image
    assert ampy3_verify.run_step is shared_verify.run_step
    for duplicate in (
        "def _run_step",
        "def _docker_command",
        "def _docker_available",
        "def _mapped_port",
        "def _wait_until_ready",
        "import secrets",
        "import shlex",
        "import shutil",
        "import subprocess",
        "import time",
        "from urllib.parse import unquote, urlparse",
    ):
        assert duplicate not in source, duplicate


def test_verify_script_keeps_ampy3_host_configuration() -> None:
    source = VERIFY_SCRIPT.read_text(encoding="utf-8")
    assert "COMMANDS: list[tuple[str, ...]] = [" in source
    assert "with postgres_database(" in source
    assert "user=_TEST_DB_USER" in source
    assert "database=_TEST_DB_NAME" in source
    assert 'scheme="postgresql+psycopg"' in source
    assert "env_var=TEST_DATABASE_URL_ENV" in source
    assert 'container_prefix="ampy3-test-postgres"' in source
    assert "def _pg_env(database: PostgresDatabase)" in source
    assert "def parse_steps" not in source
    assert "def postgres_database" not in source
    assert "def run_step" not in source
    assert "def read_postgres_image" not in source
    assert "def docker_available" not in source


def test_bump_version_script_delegates_generic_versioning_to_package() -> None:
    source = BUMP_VERSION_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.versioning import" in source
    for symbol in (
        "VersionTarget",
        "bump_version",
        "check_versions",
        "increment_version",
        "init_version_target",
        "package_json_target",
        "pin_target",
        "pyproject_target",
        "read_version",
        "resolve_bump_spec",
    ):
        assert symbol in source, symbol
    assert ampy3_bump_version.VersionTarget is shared_versioning.VersionTarget
    assert ampy3_bump_version.bump_version is shared_versioning.bump_version
    assert ampy3_bump_version.check_versions is shared_versioning.check_versions
    assert ampy3_bump_version.increment_version is shared_versioning.increment_version
    assert ampy3_bump_version.read_version is shared_versioning.read_version
    assert ampy3_bump_version.resolve_bump_spec is shared_versioning.resolve_bump_spec
    assert ampy3_bump_version.pyproject_target is shared_versioning.pyproject_target
    assert ampy3_bump_version.init_version_target is shared_versioning.init_version_target
    assert ampy3_bump_version.package_json_target is shared_versioning.package_json_target
    assert ampy3_bump_version.pin_target is shared_versioning.pin_target
    for duplicate in (
        "def atomic_write",
        "def _replace_version",
        "def _render_version",
        "def _grouped_targets",
        "def increment",
        "def write_version",
        "VERSION_PATTERNS",
        "import tempfile",
        "import os",
        "from contextlib import suppress",
    ):
        assert duplicate not in source, duplicate


def test_bump_version_keeps_ampy3_host_target_map() -> None:
    targets = ampy3_bump_version.VERSION_TARGETS
    assert ampy3_bump_version.REPO_ROOT == ROOT
    assert ampy3_bump_version.CANONICAL_TARGET == "pyproject.toml"
    assert [(target.name, target.path, target.format) for target in targets] == [
        ("pyproject.toml", "pyproject.toml", "pep440"),
        ("__init__.py", "app/__init__.py", "semver"),
        ("package.json", "web/package.json", "semver"),
        ("mcp/ampy3-mcp/pyproject.toml", "mcp/ampy3-mcp/pyproject.toml", "pep440"),
        (
            "mcp/ampy3-mcp/pyproject.toml (ampy3-client pin)",
            "mcp/ampy3-mcp/pyproject.toml",
            "literal",
        ),
        ("clients/python/pyproject.toml", "clients/python/pyproject.toml", "pep440"),
    ]
    by_name = {target.name: target for target in targets}
    assert by_name["pyproject.toml"].section == "project"
    assert by_name["package.json"].root_json_key == "version"
    assert r"ampy3\-client" in by_name["mcp/ampy3-mcp/pyproject.toml (ampy3-client pin)"].pattern
    assert ampy3_bump_version.check_versions(ROOT, targets, canonical="pyproject.toml") == []


def test_client_subproject_dev_pin_and_pypi_lock() -> None:
    project = tomllib.loads((CLIENT_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    dev_dependencies = project["dependency-groups"]["dev"]
    quoin = [
        dependency
        for dependency in dev_dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-devtools")
    ]
    assert quoin == ["quoin-devtools==0.1.0"]
    lock = tomllib.loads((CLIENT_DIR / "uv.lock").read_text(encoding="utf-8"))
    packages = [entry for entry in lock["package"] if entry["name"] == "quoin-devtools"]
    assert len(packages) == 1
    package = packages[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    assert package.get("dependencies", []) == []
    artifacts = [package["sdist"], *package["wheels"]]
    assert artifacts
    assert all(
        artifact["url"].startswith("https://files.pythonhosted.org/") for artifact in artifacts
    )
    assert package["wheels"][0]["hash"] == QUOIN_DEVTOOLS_WHEEL_HASH


def test_mcp_subproject_dev_pin_and_pypi_lock() -> None:
    project = tomllib.loads((MCP_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    dev_dependencies = project["dependency-groups"]["dev"]
    quoin = [
        dependency
        for dependency in dev_dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-devtools")
    ]
    assert quoin == ["quoin-devtools==0.1.0"]
    lock = tomllib.loads((MCP_DIR / "uv.lock").read_text(encoding="utf-8"))
    packages = [entry for entry in lock["package"] if entry["name"] == "quoin-devtools"]
    assert len(packages) == 1
    package = packages[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    assert package.get("dependencies", []) == []
    artifacts = [package["sdist"], *package["wheels"]]
    assert artifacts
    assert all(
        artifact["url"].startswith("https://files.pythonhosted.org/") for artifact in artifacts
    )
    assert package["wheels"][0]["hash"] == QUOIN_DEVTOOLS_WHEEL_HASH


def test_export_openapi_script_delegates_render_and_export_to_package() -> None:
    source = EXPORT_OPENAPI_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.openapi import" in source
    for symbol in ("build_openapi", "export_openapi", "render_json"):
        assert symbol in source, symbol
    for duplicate in (
        "def check_rendered",
        "def write_rendered",
        "def export_openapi",
        "json.dumps",
        "import json",
    ):
        assert duplicate not in source, duplicate
    assert 'TARGET = ROOT / "contracts" / "openapi-v1.json"' in source
    assert "def _drop_spa_catchall() -> None:" in source
    assert "sys.path.insert(0, str(ROOT))" in source
    assert 'os.environ.setdefault("DATABASE_USERNAME", "ampy3-test")' in source
    assert 'os.environ.setdefault("DATABASE_PASSWORD", "ampy3-test-password")' in source
    assert "from app.main import app" in source
    assert 'check="--check" in arguments' in source


def test_generate_models_script_delegates_generic_codegen_to_package() -> None:
    source = GENERATE_MODELS_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    for symbol in (
        "CodegenConfig",
        "build_generator_command",
        "codegen_main",
        "render_generated",
    ):
        assert symbol in source, symbol
    for duplicate in (
        "def _model_names",
        "def _append_all",
        "def _ruff",
        "def build_generator_command",
        "import ast",
        "import subprocess",
        "datamodel_code_generator",
    ):
        assert duplicate not in source, duplicate
    assert "ROOT = Path(__file__).resolve().parents[3]" in source
    assert 'OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"' in source
    assert "GENERATOR_OPTIONS = (" in source
    assert "CODEGEN_CONFIG = CodegenConfig(" in source
    assert 'ruff_target_version="py314"' in source
    assert "ruff_unsafe_fixes=True" in source
    assert "append_all=True" in source


def test_contract_script_delegates_generic_checks_to_package() -> None:
    source = CONTRACT_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    for symbol in (
        "ContractReport",
        "bearer_reachable",
        "check_generated_model",
        "check_operation_path_parameters",
        "request_schema",
        "schema_index",
        "success_schema",
    ):
        assert symbol in source, symbol
    assert "from quoin_devtools.openapi import iter_operations" in source
    for duplicate in (
        "def _bearer_reachable",
        "def _declared_path_parameters",
        "def _resolve_ref",
        "def _request_schema",
        "def _success_schema",
        "def _normalize",
        "def _schema_index",
        "def _check_root_model",
        "HTTP_METHODS =",
        "from pydantic import RootModel",
        "import re",
    ):
        assert duplicate not in source, duplicate
    assert "ROOT = Path(__file__).resolve().parents[3]" in source
    assert 'OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"' in source
    assert "default_registry()" in source
    assert "registry.validate()" in source
    assert "def format_report(report: ContractReport) -> str:" in source
    assert '"--openapi"' in source


def test_check_wheel_script_delegates_distribution_checks_to_package() -> None:
    source = WHEEL_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    for symbol in ("DistributionSpec", "check_distributions", "spec_from_pyproject"):
        assert symbol in source, symbol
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
    assert "PROJECT_DIR = Path(__file__).resolve().parents[1]" in source
    assert 'DIST_DIR = PROJECT_DIR / "dist"' in source
    assert 'PACKAGE = "ampy3_client"' in source
    assert '"ampy3_client/models/_generated.py"' in source
    assert "require_sdist_pax_headers=True" in source
    assert "def main() -> int:" in source
    assert "distribution check failed:" in source
    assert "wheel OK:" in source


def test_mcp_check_wheel_script_delegates_distribution_checks_to_package() -> None:
    source = MCP_WHEEL_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    for symbol in ("DistributionSpec", "check_distributions", "spec_from_pyproject"):
        assert symbol in source, symbol
    for duplicate in (
        "def _metadata",
        "def _check_wheel",
        "_FORBIDDEN",
        "import tomllib",
        "import re",
        ".dist-info/METADATA",
    ):
        assert duplicate not in source, duplicate
    assert "PROJECT_DIR = Path(__file__).resolve().parents[1]" in source
    assert 'DIST_DIR = PROJECT_DIR / "dist"' in source
    assert 'PACKAGE = "ampy3_mcp"' in source
    assert '"ampy3_mcp/server.py"' in source
    assert "check_sdist=False" in source
    assert "def main() -> int:" in source
    assert "wheel check failed:" in source
    assert "wheel OK:" in source


def test_test_database_helpers_delegate_guard_normalization_and_quoting() -> None:
    source = POSTGRES_HELPER.read_text(encoding="utf-8")
    assert "from quoin_devtools.pytest_helpers import require_destructive_database_url" in source
    assert "from quoin_devtools.testing import" in source
    for symbol in (
        "ensure_destructive_database_name(",
        "normalize_postgres_url(",
        "quote_identifier",
        "require_destructive_database_url(",
        "driver=driver",
        "replace_driver=True",
    ):
        assert symbol in source, symbol
    assert ampy3_postgres.quote_identifier is shared_testing.quote_identifier
    assert shared_pytest_helpers.__name__ == "quoin_devtools.pytest_helpers"
    assert shared_testing.__name__ == "quoin_devtools.testing"
    for duplicate in (
        "from urllib.parse import",
        "urlparse(",
        "urlsplit(",
        "def _destructive_database",
        "CREATE DATABASE",
        "DROP DATABASE",
    ):
        assert duplicate not in source, duplicate


def test_test_database_helper_keeps_ampy3_env_names_and_host_lifecycle() -> None:
    source = POSTGRES_HELPER.read_text(encoding="utf-8")
    for host_owned in (
        'TEST_DATABASE_URL_ENV = "AMPY3_TEST_DATABASE_URL"',
        'FALLBACK_TEST_DATABASE_URL_ENV = "TEST_DATABASE_URL"',
        'DESTRUCTIVE_OVERRIDE_ENV = "AMPY3_TEST_ALLOW_DESTRUCTIVE"',
        'DATABASE_NAME_MARKER = "_test"',
        'match="contains"',
        "def is_configured(",
        "def database_url(",
        "def sync_database_url(",
        "def async_database_url(",
        "def require_sync_database_url(",
        "def require_async_database_url(",
        "def guard_database_name(",
    ):
        assert host_owned in source, host_owned

    conftest = CONFTEST_PATH.read_text(encoding="utf-8")
    for host_owned in (
        "tests/postgres.py",
        "AMPY3_TEST_DATABASE_URL",
        "AMPY3_TEST_ALLOW_DESTRUCTIVE",
        "def session(",
        "def session_factory(",
        "def sync_db_factory(",
        'os.environ.setdefault("DATABASE_USERNAME", "ampy3-test")',
        '_settings.secret_key = "ampy3-test-secret-key-for-tests-only"',
    ):
        assert host_owned in conftest, host_owned


def test_test_modules_do_not_read_raw_test_database_env() -> None:
    env_names = (
        ampy3_postgres.TEST_DATABASE_URL_ENV,
        ampy3_postgres.FALLBACK_TEST_DATABASE_URL_ENV,
    )
    offenders: list[str] = []
    self_path = Path(__file__).resolve()
    for path in sorted((ROOT / "tests").glob("*.py")):
        if path.resolve() in {
            POSTGRES_HELPER.resolve(),
            self_path,
            (ROOT / "tests" / "test_postgres.py").resolve(),
        }:
            continue
        source = path.read_text(encoding="utf-8")
        for name in env_names:
            raw_reads = (
                f'os.environ.get("{name}"',
                f'os.environ["{name}"]',
                f'os.getenv("{name}"',
                f'environ.get("{name}"',
                f'environ["{name}"]',
            )
            if any(marker in source for marker in raw_reads):
                offenders.append(str(path.relative_to(ROOT)))
                break
    assert offenders == []


def test_postgres_gated_tests_use_the_shared_helper() -> None:
    for filename in PG_TEST_MODULES:
        source = (ROOT / "tests" / filename).read_text(encoding="utf-8")
        assert "from tests.postgres import" in source, filename
        for local_normalization in (
            'replace("postgresql://"',
            'replace("postgres://"',
            'replace("postgresql+psycopg://"',
            'replace("postgresql+asyncpg://"',
        ):
            assert local_normalization not in source, (filename, local_normalization)
    celery = (ROOT / "tests" / "test_celery_e2e.py").read_text(encoding="utf-8")
    assert "guard_database_name(TEST_DB_NAME)" in celery
    assert "quote_identifier(TEST_DB_NAME)" in celery
    backup = (ROOT / "tests" / "test_backup.py").read_text(encoding="utf-8")
    assert 'src_db = f"ampy3_test_bk_src_{suffix}"' in backup
    assert "guard_database_name(src_db)" in backup
    assert "quote_identifier(src_db)" in backup


def test_ci_and_verify_use_a_disposable_test_database_name() -> None:
    assert ampy3_verify._TEST_DB_NAME == "ampy3_test"
    ci = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    for job_name, step_name in (
        ("test", "Pytest"),
        ("migration-tests", "Migration tests against PostgreSQL"),
    ):
        job = ci["jobs"][job_name]
        assert job["services"]["postgres"]["env"]["POSTGRES_DB"] == "ampy3_test"
        step = next(step for step in job["steps"] if step.get("name") == step_name)
        env = step["env"]
        assert env["DATABASE_NAME"] == "ampy3_test"
        assert env["AMPY3_TEST_DATABASE_URL"].endswith("/ampy3_test")
