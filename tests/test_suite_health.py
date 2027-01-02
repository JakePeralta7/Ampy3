"""ADR 0023 suite-health ratchet and register guards.

These tests pin the committed policy manifests and exercise the red paths of
``tools/check_suite_health.py`` so a missing route/tool/export, an expired
quarantine, a slow unmarked test, an unjustified new test or a below-floor
mutation score fails closed.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from tools import check_suite_health as health

ROOT = Path(__file__).resolve().parents[1]


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _junit(path: Path, cases: list[tuple[str, float]]) -> None:
    body = "\n".join(
        f'  <testcase classname="tests.test_x" name="{name}" time="{seconds}"/>'
        for name, seconds in cases
    )
    path.write_text(f"<testsuite>\n{body}\n</testsuite>\n", encoding="utf-8")


def test_suite_health_registers_pass_for_current_repository() -> None:
    """Protects: quarantine/invariant/contract registers stay valid; fails on register drift."""
    assert health.main(["registers"], root=ROOT) == 0
    config = health.load_config(ROOT)
    assert config["diff_coverage_min_percent"] == 80
    assert config["backend_pr_runtime_budget_seconds"] == 180.0


def test_config_validation_rejects_missing_keys() -> None:
    """Protects: every suite-health budget key is validated; fails if a threshold is removed."""
    config = dict(health.load_config(ROOT))
    del config["diff_coverage_min_percent"]
    with pytest.raises(health.SuiteHealthError, match="missing keys"):
        health.validate_config(config, ROOT)


def test_quarantine_requires_owner_expiry_reason_and_marker(tmp_path: Path) -> None:
    """Protects: quarantine entries need owner, expiry, reason and marker; fails on bad entries."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    _write_json(
        tmp_path / "tests" / "suite_health" / "quarantine.json",
        {
            "entries": [
                {
                    "test": "tests/test_sample.py::test_ok",
                    "owner": "unknown",
                    "expires": "2020-01-01",
                    "reason": "short",
                }
            ]
        },
    )
    with pytest.raises(health.SuiteHealthError) as error:
        health.validate_quarantine(tmp_path, today=date(2027, 1, 2))
    message = str(error.value)
    assert "named owner" in message
    assert "expired" in message
    assert "reason is too short" in message
    assert "lacks @pytest.mark.quarantine" in message

    (tmp_path / "tests" / "test_sample.py").write_text(
        "import pytest\n\n@pytest.mark.quarantine\ndef test_ok():\n    assert True\n",
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "tests" / "suite_health" / "quarantine.json",
        {
            "entries": [
                {
                    "test": "tests/test_sample.py::test_ok",
                    "owner": "maintainer",
                    "expires": "2027-03-01",
                    "reason": "tracked flake in upstream browser",
                }
            ]
        },
    )
    entries = health.validate_quarantine(tmp_path, today=date(2027, 1, 2))
    assert [entry["owner"] for entry in entries] == ["maintainer"]


def test_quarantine_marker_requires_decorator_not_docstring_or_name(tmp_path: Path) -> None:
    """Protects: quarantine marker must be a decorator; fails on docstring/name-only matches."""
    (tmp_path / "tests").mkdir()
    test_file = tmp_path / "tests" / "test_quarantine_word.py"
    test_file.write_text(
        "def test_quarantine_docstring_only():\n"
        '    """mentions quarantine in a docstring"""\n'
        "    assert True\n",
        encoding="utf-8",
    )
    entry = {
        "test": "tests/test_quarantine_word.py::test_quarantine_docstring_only",
        "owner": "maintainer",
        "expires": "2027-03-01",
        "reason": "tracked flake in upstream browser",
    }
    _write_json(
        tmp_path / "tests" / "suite_health" / "quarantine.json",
        {"entries": [entry]},
    )
    with pytest.raises(health.SuiteHealthError, match="lacks @pytest.mark.quarantine"):
        health.validate_quarantine(tmp_path, today=date(2027, 1, 2))

    test_file.write_text(
        "import pytest\n\n"
        '@pytest.mark.quarantine(reason="flake")\n'
        "def test_quarantine_docstring_only():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    entries = health.validate_quarantine(tmp_path, today=date(2027, 1, 2))
    assert entries == [entry]


def test_base_commit_treats_zero_sha_as_absent_and_falls_back_to_origin_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Protects: zero before SHA falls back to origin/main; fails if 40 zeros is a ref."""
    calls: list[tuple[str, ...]] = []

    def fake_git(root: Path, *args: str) -> str:
        calls.append(args)
        if args[:2] == ("rev-parse", "--verify"):
            assert args[2] == "origin/main^{commit}"
            return "origin-main-head\n"
        if args[:1] == ("merge-base",):
            assert args[1] == "origin/main"
            return "merge-base-sha\n"
        raise AssertionError(args)

    monkeypatch.setattr(health, "_git", fake_git)
    monkeypatch.setenv("AMPY3_DIFF_BASE", "0" * 40)
    assert health._base_commit(Path("/tmp"), None) == "merge-base-sha"
    assert health._base_commit(Path("/tmp"), "0" * 40) == "merge-base-sha"
    assert len(calls) == 4


def test_base_commit_fails_closed_for_missing_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """Protects: missing base refs still fail closed; fails if zero-SHA fallback hides them."""

    def fake_git(root: Path, *args: str) -> str:
        raise health.SuiteHealthError("git rev-parse --verify failed: unknown revision")

    monkeypatch.setattr(health, "_git", fake_git)
    monkeypatch.delenv("AMPY3_DIFF_BASE", raising=False)
    with pytest.raises(health.SuiteHealthError, match="unknown revision"):
        health._base_commit(Path("/tmp"), "refs/heads/does-not-exist")


def test_invariants_register_covers_required_categories_and_tests() -> None:
    """Protects: each invariant category names a real test; fails on missing categories or refs."""
    invariants = health.validate_invariants(ROOT)
    categories = {entry["category"] for entry in invariants}
    assert categories >= health.REQUIRED_INVARIANT_CATEGORIES
    assert all(entry["tests"] for entry in invariants)


def test_contract_surface_map_matches_public_surfaces_exactly(tmp_path: Path) -> None:
    """Protects: new routes/tools/exports/events need mapped tests; fails on unmapped entries."""
    contracts = health.validate_contract_map(ROOT)
    expected = health.expected_surfaces(ROOT)
    for section, surface in expected.items():
        assert set(contracts[section]) == surface

    (tmp_path / "contracts").mkdir(parents=True)
    _write_json(
        tmp_path / "contracts" / "openapi-v1.json",
        {"paths": {"/api/v1/ping": {"get": {"operationId": "ping"}}}},
    )
    (tmp_path / "mcp" / "ampy3-mcp" / "src" / "ampy3_mcp").mkdir(parents=True)
    (tmp_path / "mcp" / "ampy3-mcp" / "src" / "ampy3_mcp" / "operations.py").write_text(
        'def f():\n    ToolSpec("ping_tool", "x", "READ_ONLY")\n', encoding="utf-8"
    )
    (tmp_path / "clients" / "python" / "src" / "ampy3_client").mkdir(parents=True)
    (tmp_path / "clients" / "python" / "src" / "ampy3_client" / "__init__.py").write_text(
        '__all__ = ["Ping"]\n', encoding="utf-8"
    )
    (tmp_path / "app" / "services").mkdir(parents=True)
    (tmp_path / "app" / "services" / "dashboard_protocol.py").write_text(
        'DASHBOARD_SNAPSHOT_TYPE = "dashboard.snapshot"\n', encoding="utf-8"
    )
    (tmp_path / "app" / "api").mkdir(parents=True)
    (tmp_path / "app" / "api" / "websocket.py").write_text(
        '@router.websocket("/ws/ping")\ndef ws():\n    pass\n', encoding="utf-8"
    )
    (tmp_path / "tests" / "suite_health").mkdir(parents=True)
    (tmp_path / "tests" / "test_ping.py").write_text(
        "def test_ping():\n    assert True\n", encoding="utf-8"
    )
    ref = ["tests/test_ping.py::test_ping"]
    valid = {
        "openapi": {"GET /api/v1/ping": ref},
        "mcp_tools": {"ping_tool": ref},
        "client_exports": {"Ping": ref},
        "events": {"dashboard.snapshot": ref, "/ws/ping": ref},
    }
    _write_json(tmp_path / "tests" / "suite_health" / "contract_surfaces.json", valid)
    health.validate_contract_map(tmp_path)

    _write_json(
        tmp_path / "contracts" / "openapi-v1.json",
        {
            "paths": {
                "/api/v1/ping": {"get": {"operationId": "ping"}},
                "/api/v1/new": {"post": {"operationId": "new"}},
            }
        },
    )
    with pytest.raises(health.SuiteHealthError, match="unmapped entries"):
        health.validate_contract_map(tmp_path)


def test_runtime_budget_and_slow_threshold_fail_closed(tmp_path: Path) -> None:
    """Protects: PR runtime budget and slow tests fail CI; fails on bad reports."""
    config = health.load_config(ROOT)
    ok_report = tmp_path / "ok.xml"
    _junit(ok_report, [("test_a", 0.5), ("test_b", 0.75)])
    total, cases = health.check_runtime(ok_report, config)
    assert total == 1.25
    assert len(cases) == 2

    missing = tmp_path / "missing.xml"
    with pytest.raises(health.SuiteHealthError, match="missing JUnit report"):
        health.check_runtime(missing, config)

    empty = tmp_path / "empty.xml"
    empty.write_text("<testsuite/>", encoding="utf-8")
    with pytest.raises(health.SuiteHealthError, match="no testcases"):
        health.check_runtime(empty, config)

    slow = tmp_path / "slow.xml"
    _junit(slow, [("test_slow", config["runtime_slow_test_gate_seconds"] + 0.5)])
    with pytest.raises(health.SuiteHealthError, match="mark @pytest.mark.slow"):
        health.check_runtime(slow, config)

    over_budget = tmp_path / "over.xml"
    _junit(over_budget, [("test_huge", config["backend_pr_runtime_budget_seconds"] + 1)])
    with pytest.raises(health.SuiteHealthError, match="exceeds backend_pr_runtime_budget_seconds"):
        health.check_runtime(over_budget, config)


def test_diff_coverage_counts_only_changed_executable_app_lines() -> None:
    """Protects: diff coverage counts changed app lines; fails closed on uncovered files."""
    changed = {
        "app/a.py": {1, 2, 3, 9},
        "app/new.py": {1},
        "web/src/a.ts": {1},
        "tests/test_a.py": {1},
    }
    coverage = {"app/a.py": {"executed_lines": [1, 3], "missing_lines": [2]}}
    covered, executable = health.compute_diff_coverage(changed, coverage, ROOT)
    assert covered == 2
    assert executable == 4


def test_diff_coverage_gate_rejects_below_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Protects: diff coverage below the floor fails the gate; fails if 50% changed-line passes."""
    config = dict(health.load_config(ROOT))
    config["diff_coverage_min_percent"] = 80
    coverage_path = tmp_path / "coverage.json"
    _write_json(
        coverage_path,
        {"files": {"app/a.py": {"executed_lines": [1], "missing_lines": [2]}}},
    )
    monkeypatch.setattr(health, "_base_commit", lambda root, base_ref: "base")
    monkeypatch.setattr(health, "_added_lines", lambda root, base, pathspecs: {"app/a.py": {1, 2}})
    with pytest.raises(health.SuiteHealthError, match="diff coverage 50.0%"):
        health.check_diff_coverage(tmp_path, coverage_path, config, None)


def test_python_new_test_gate_requires_protects_docstring_and_assertion(tmp_path: Path) -> None:
    """Protects: new Python tests name behaviour and assert; fails on mock-call-only tests."""
    path = tmp_path / "test_new.py"
    path.write_text(
        "async def test_no_doc():\n"
        "    mock.assert_called_once()\n\n"
        "async def test_mock_only():\n"
        '    """Protects: x; fails if y."""\n'
        "    mock.assert_called_once()\n\n"
        "async def test_good():\n"
        '    """Protects: behaviour; fails if broken."""\n'
        "    assert 1 == 1\n",
        encoding="utf-8",
    )
    added = set(range(1, len(path.read_text(encoding="utf-8").splitlines()) + 1))
    errors = health.validate_python_new_tests(path, added)
    assert any("test_no_doc" in error and "Protects:" in error for error in errors)
    assert any("test_mock_only" in error and "observable assertion" in error for error in errors)
    assert not any("test_good" in error for error in errors)


def test_js_new_test_gate_requires_protects_and_non_tautology(tmp_path: Path) -> None:
    """Protects: new TS tests need Protects and real expects; fails on snapshots only."""
    path = tmp_path / "sample.test.ts"
    path.write_text(
        "it('no comment', () => {\n"
        "  expect(1).toBe(1);\n"
        "});\n"
        "// Protects: snapshot; fails if markup changes\n"
        "it('snapshot only', () => {\n"
        "  expect(x).toMatchSnapshot();\n"
        "});\n"
        "// Protects: real behaviour; fails if wrong\n"
        "it('good', () => {\n"
        "  expect(1).toBe(1);\n"
        "});\n",
        encoding="utf-8",
    )
    added = set(range(1, 12))
    errors = health.validate_js_new_tests(path, added)
    assert any("no comment" in error and "Protects:" in error for error in errors)
    assert any("snapshot only" in error and "snapshot/mock calls" in error for error in errors)
    assert not any("good" in error for error in errors)


def test_mutation_floors_pass_and_reject_below_floor_or_missing_module(tmp_path: Path) -> None:
    """Protects: per-module mutation floors fail closed; fails on below-floor or missing results."""
    config = health.load_config(ROOT)
    mutants = tmp_path / "mutants"
    for entry in config["mutation_score_modules"]:
        meta = mutants / f"{entry['module']}.meta"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(
            json.dumps({"exit_code_by_key": {f"k{n}": 1 for n in range(10)}}),
            encoding="utf-8",
        )
    report = health.check_mutation_floors(ROOT, mutants, config)
    assert all(score == 100.0 for score in report.values())

    crypto = "app/services/crypto.py"
    (mutants / f"{crypto}.meta").write_text(
        json.dumps({"exit_code_by_key": {"k0": 1, **{f"s{n}": 0 for n in range(9)}}}),
        encoding="utf-8",
    )
    with pytest.raises(health.SuiteHealthError, match="below floor"):
        health.check_mutation_floors(ROOT, mutants, config)

    (mutants / "app/auth/csrf.py.meta").unlink()
    (mutants / f"{crypto}.meta").write_text(
        json.dumps({"exit_code_by_key": {f"k{n}": 1 for n in range(10)}}),
        encoding="utf-8",
    )
    with pytest.raises(health.SuiteHealthError, match="no mutmut results"):
        health.check_mutation_floors(ROOT, mutants, config)


def test_global_coverage_floors_and_ci_wiring_are_preserved() -> None:
    """Protects: global coverage floors and CI PR gate/slow lane stay wired; fails if weakened."""
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci = yaml.safe_load(ci_text)
    test_steps = ci["jobs"]["test"]["steps"]
    names = [step.get("name") for step in test_steps]
    pytest_step = test_steps[names.index("Pytest")]
    assert "--cov-fail-under=76" in pytest_step["run"]
    assert '-m "not slow"' in pytest_step["run"]
    assert "--junitxml=.suite-health/pytest.xml" in pytest_step["run"]
    ratchet_step = test_steps[names.index("Suite-health ratchets")]
    assert "check_suite_health.py pr-gate" in ratchet_step["run"]
    assert names.index("Pytest") < names.index("Suite-health ratchets")
    base_expr = ci["jobs"]["test"]["env"]["AMPY3_DIFF_BASE"]
    assert "0000000000000000000000000000000000000000" in base_expr
    assert any(step.get("with", {}).get("fetch-depth") == 0 for step in test_steps)

    vitest = (ROOT / "web" / "vitest.config.ts").read_text(encoding="utf-8")
    for threshold in ("statements: 37", "branches: 30", "functions: 30", "lines: 38"):
        assert threshold in vitest

    nightly = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "nightly.yml").read_text(encoding="utf-8")
    )
    slow_names = [step.get("name") for step in nightly["jobs"]["slow-lane"]["steps"]]
    slow_step = nightly["jobs"]["slow-lane"]["steps"][slow_names.index("Slow tests")]
    assert "-m slow" in slow_step["run"]
    assert nightly["jobs"]["mutation"]["name"] == "Mutation floors (critical modules)"
