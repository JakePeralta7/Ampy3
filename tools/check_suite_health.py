"""ADR 0023 suite-health ratchets for Ampy3.

Subcommands enforce the repo's test-suite budgets and registers:

    python tools/check_suite_health.py registers
    python tools/check_suite_health.py runtime --junit .suite-health/pytest.xml
    python tools/check_suite_health.py diff-coverage --coverage-json .suite-health/coverage.json
    python tools/check_suite_health.py new-test-justification
    python tools/check_suite_health.py mutation
    python tools/check_suite_health.py pr-gate

Configuration lives in ``[tool.ampy3.suite_health]`` in pyproject.toml; the
registers live under ``tests/suite_health/``. ``pr-gate`` is the CI/verify
step: it checks the PR runtime budget, diff coverage on changed ``app/`` lines,
and that every newly added test names the behaviour/failure mode it protects.
The base ref comes from ``AMPY3_DIFF_BASE`` or defaults to
``origin/main``; a missing base ref fails closed. The mutation command consumes
a mutmut run's ``*.meta`` files (nightly/weekly lane) and enforces the
per-module floors.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

SUITE_HEALTH_DIR = Path("tests/suite_health")
QUARANTINE_PATH = SUITE_HEALTH_DIR / "quarantine.json"
INVARIANTS_PATH = SUITE_HEALTH_DIR / "invariants.json"
CONTRACTS_PATH = SUITE_HEALTH_DIR / "contract_surfaces.json"

DEFAULT_JUNIT = Path(".suite-health/pytest.xml")
DEFAULT_COVERAGE = Path(".suite-health/coverage.json")
DEFAULT_MUTANTS_DIR = Path("mutants")

REQUIRED_CONFIG_KEYS = (
    "backend_pr_runtime_budget_seconds",
    "slow_test_threshold_seconds",
    "runtime_slow_test_gate_seconds",
    "diff_coverage_min_percent",
    "soft_test_count_ceiling",
    "mutation_score_modules",
)

REQUIRED_INVARIANT_CATEGORIES = frozenset(
    {
        "authorization",
        "authentication",
        "secret_storage",
        "data_integrity",
        "backup_restore",
        "retention_redaction",
        "idempotency_concurrency",
        "offline_queue_durability",
    }
)

# Mirrors mutmut.stats.status_by_exit_code without importing the optional
# mutation tool into normal test/CI environments.
MUTMUT_STATUS = {
    1: "killed",
    3: "killed",
    0: "survived",
    5: "no_tests",
    2: "interrupted",
    33: "no_tests",
    34: "skipped",
    35: "suspicious",
    36: "timeout",
    -24: "timeout",
    24: "timeout",
    152: "timeout",
    255: "timeout",
    -11: "segfault",
    -9: "segfault",
}


class SuiteHealthError(Exception):
    """A suite-health ratchet or register validation failed."""


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SuiteHealthError(f"missing suite-health file: {path}") from error
    except json.JSONDecodeError as error:
        raise SuiteHealthError(f"invalid JSON in {path}: {error}") from error


def load_config(root: Path = ROOT) -> dict[str, Any]:
    import tomllib

    path = root / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise SuiteHealthError(f"cannot read {path}: {error}") from error
    config = data.get("tool", {}).get("ampy3", {}).get("suite_health")
    if not isinstance(config, dict):
        raise SuiteHealthError("pyproject.toml is missing [tool.ampy3.suite_health]")
    validate_config(config, root)
    return config


def validate_config(config: dict[str, Any], root: Path = ROOT) -> None:
    missing = [key for key in REQUIRED_CONFIG_KEYS if key not in config]
    if missing:
        raise SuiteHealthError(f"suite_health config missing keys: {missing}")
    for key in (
        "backend_pr_runtime_budget_seconds",
        "slow_test_threshold_seconds",
        "runtime_slow_test_gate_seconds",
        "diff_coverage_min_percent",
        "soft_test_count_ceiling",
    ):
        value = config[key]
        if not isinstance(value, (int, float)) or value <= 0:
            raise SuiteHealthError(f"suite_health {key} must be a positive number")
    if config["diff_coverage_min_percent"] > 100:
        raise SuiteHealthError("suite_health diff_coverage_min_percent must be <= 100")
    modules = config["mutation_score_modules"]
    if not isinstance(modules, list) or not modules:
        raise SuiteHealthError("suite_health mutation_score_modules must be a non-empty list")
    for entry in modules:
        if not isinstance(entry, dict):
            raise SuiteHealthError(f"invalid mutation_score_modules entry: {entry!r}")
        module = entry.get("module")
        floor = entry.get("floor")
        if not isinstance(module, str) or not (root / module).is_file():
            raise SuiteHealthError(f"mutation critical module missing on disk: {module!r}")
        if not isinstance(floor, (int, float)) or not 0 <= floor <= 100:
            raise SuiteHealthError(f"mutation floor must be 0..100 for {module!r}")


def _has_quarantine_marker(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr == "quarantine":
            return True
        if isinstance(target, ast.Name) and target.id == "quarantine":
            return True
    return False


def _resolve_python_symbol(module: ast.Module, symbol: str) -> ast.AST | None:
    parts = symbol.split("::")

    def search(nodes: list[ast.stmt], remaining: list[str]) -> ast.AST | None:
        if not remaining:
            return None
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name != remaining[0]:
                    continue
                if len(remaining) == 1:
                    return node
                if isinstance(node, ast.ClassDef):
                    return search(node.body, remaining[1:])
        return None

    return search(module.body, parts)


def _test_node_exists(root: Path, ref: str) -> bool:
    if "::" not in ref:
        return False
    file_part, _, symbol = ref.partition("::")
    if not symbol or Path(file_part).is_absolute():
        return False
    path = (root / file_part).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return False
    if not path.is_file():
        return False
    if path.suffix == ".py":
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except OSError, SyntaxError:
            return False
        return _resolve_python_symbol(tree, symbol) is not None
    return symbol in path.read_text(encoding="utf-8")


def validate_quarantine(root: Path = ROOT, today: date | None = None) -> list[dict[str, Any]]:
    """Return valid quarantine entries; fail closed on missing owner/expiry."""
    today = today or date.today()
    data = _load_json(root / QUARANTINE_PATH)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise SuiteHealthError("quarantine.json must be an object with an 'entries' list")
    errors: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(data["entries"]):
        if not isinstance(entry, dict):
            errors.append(f"quarantine[{index}] must be an object")
            continue
        missing = [key for key in ("test", "owner", "expires", "reason") if not entry.get(key)]
        if missing:
            errors.append(f"quarantine[{index}] missing: {missing}")
            continue
        test = entry["test"]
        owner = str(entry["owner"]).strip()
        reason = str(entry["reason"]).strip()
        if not owner or owner.lower() in {"unknown", "tbd", "todo", "owner"}:
            errors.append(f"quarantine[{index}] needs a named owner, got {owner!r}")
        if len(reason) < 10:
            errors.append(f"quarantine[{index}] reason is too short: {reason!r}")
        if test in seen:
            errors.append(f"quarantine[{index}] duplicates test {test}")
        seen.add(test)
        if not _test_node_exists(root, test):
            errors.append(f"quarantine[{index}] test does not exist: {test}")
        try:
            expires = date.fromisoformat(str(entry["expires"]))
        except ValueError:
            errors.append(f"quarantine[{index}] has invalid ISO expiry: {entry['expires']!r}")
            expires = None
        if expires is not None and expires < today:
            errors.append(
                f"quarantine[{index}] for {test} expired on {expires.isoformat()} "
                f"(owner {owner}); fix or remove it"
            )
        if "::" in test and test.split("::", 1)[0].endswith(".py"):
            path = root / test.split("::", 1)[0]
            tree = ast.parse(path.read_text(encoding="utf-8"))
            symbol = test.split("::", 1)[1]
            node = _resolve_python_symbol(tree, symbol)
            if node is None or not _has_quarantine_marker(node):
                errors.append(f"quarantine[{index}] test lacks @pytest.mark.quarantine: {test}")
    if errors:
        raise SuiteHealthError("\n".join(errors))
    return data["entries"]


def validate_invariants(root: Path = ROOT) -> list[dict[str, Any]]:
    data = _load_json(root / INVARIANTS_PATH)
    invariants = data.get("invariants") if isinstance(data, dict) else None
    if not isinstance(invariants, list) or not invariants:
        raise SuiteHealthError("invariants.json must define a non-empty 'invariants' list")
    errors: list[str] = []
    seen_ids: set[str] = set()
    categories: set[str] = set()
    for index, entry in enumerate(invariants):
        if not isinstance(entry, dict):
            errors.append(f"invariant[{index}] must be an object")
            continue
        ident = entry.get("id")
        category = entry.get("category")
        description = entry.get("description")
        tests = entry.get("tests")
        if not isinstance(ident, str) or not ident:
            errors.append(f"invariant[{index}] missing id")
        elif ident in seen_ids:
            errors.append(f"invariant id duplicated: {ident}")
        else:
            seen_ids.add(ident)
        if not isinstance(category, str) or not category:
            errors.append(f"invariant[{index}] missing category")
        else:
            categories.add(category)
        if not isinstance(description, str) or len(description.strip()) < 20:
            errors.append(f"invariant[{index}] description must name the property clearly")
        if not isinstance(tests, list) or not tests:
            errors.append(f"invariant[{index}] must name at least one proving test")
        else:
            for test in tests:
                if not isinstance(test, str) or not _test_node_exists(root, test):
                    errors.append(f"invariant[{index}] test does not exist: {test!r}")
    missing_categories = REQUIRED_INVARIANT_CATEGORIES - categories
    if missing_categories:
        errors.append(f"invariants register missing categories: {sorted(missing_categories)}")
    if errors:
        raise SuiteHealthError("\n".join(errors))
    return invariants


def _openapi_surface(root: Path) -> set[str]:
    spec = _load_json(root / "contracts" / "openapi-v1.json")
    operations: set[str] = set()
    for path, item in spec.get("paths", {}).items():
        for method in item:
            if method in {"get", "post", "put", "patch", "delete", "head", "options"}:
                operations.add(f"{method.upper()} {path}")
    return operations


def _mcp_tool_surface(root: Path) -> set[str]:
    path = root / "mcp" / "ampy3-mcp" / "src" / "ampy3_mcp" / "operations.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tools: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name == "ToolSpec" and node.args and isinstance(node.args[0], ast.Constant):
            value = node.args[0].value
            if isinstance(value, str):
                tools.add(value)
    return tools


def _client_export_surface(root: Path) -> set[str]:
    path = root / "clients" / "python" / "src" / "ampy3_client" / "__init__.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    exports: set[str] = set()
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            continue
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            for element in value.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    exports.add(element.value)
    return exports


def _event_surface(root: Path) -> set[str]:
    protocol = root / "app" / "services" / "dashboard_protocol.py"
    tree = ast.parse(protocol.read_text(encoding="utf-8"))
    events: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Constant):
            continue
        if not isinstance(node.value.value, str):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id.startswith("DASHBOARD_")
                and target.id.endswith("_TYPE")
            ):
                events.add(node.value.value)
    websocket = root / "app" / "api" / "websocket.py"
    ws_tree = ast.parse(websocket.read_text(encoding="utf-8"))
    for node in ast.walk(ws_tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr == "websocket"
                and decorator.args
                and isinstance(decorator.args[0], ast.Constant)
                and isinstance(decorator.args[0].value, str)
            ):
                events.add(decorator.args[0].value)
    return events


def expected_surfaces(root: Path = ROOT) -> dict[str, set[str]]:
    return {
        "openapi": _openapi_surface(root),
        "mcp_tools": _mcp_tool_surface(root),
        "client_exports": _client_export_surface(root),
        "events": _event_surface(root),
    }


def validate_contract_map(root: Path = ROOT) -> dict[str, dict[str, list[str]]]:
    data = _load_json(root / CONTRACTS_PATH)
    if not isinstance(data, dict):
        raise SuiteHealthError("contract_surfaces.json must be an object")
    expected = expected_surfaces(root)
    errors: list[str] = []
    for section, surface in expected.items():
        mapping = data.get(section)
        if not isinstance(mapping, dict):
            errors.append(f"contract_surfaces.json missing section {section!r}")
            continue
        mapped = set(mapping)
        missing = surface - mapped
        extra = mapped - surface
        if missing:
            errors.append(f"{section} surface has unmapped entries: {sorted(missing)[:10]}")
        if extra:
            errors.append(f"{section} map has entries not in the surface: {sorted(extra)[:10]}")
        for key, refs in mapping.items():
            if not isinstance(refs, list) or not refs:
                errors.append(f"{section}[{key!r}] must list at least one test")
                continue
            for ref in refs:
                if not isinstance(ref, str) or not _test_node_exists(root, ref):
                    errors.append(f"{section}[{key!r}] references missing test: {ref!r}")
    extra_sections = set(data) - set(expected)
    if extra_sections:
        errors.append(f"contract_surfaces.json has unknown sections: {sorted(extra_sections)}")
    if errors:
        raise SuiteHealthError("\n".join(errors))
    return data


@dataclass(frozen=True, slots=True)
class JunitCase:
    name: str
    seconds: float


def _parse_junit(path: Path) -> list[JunitCase]:
    try:
        tree = ET.parse(path)
    except FileNotFoundError as error:
        raise SuiteHealthError(f"missing JUnit report: {path}") from error
    except ET.ParseError as error:
        raise SuiteHealthError(f"invalid JUnit report {path}: {error}") from error
    cases: list[JunitCase] = []
    for node in tree.iter("testcase"):
        classname = node.attrib.get("classname", "")
        name = node.attrib.get("name", "")
        seconds = float(node.attrib.get("time", "0") or 0)
        cases.append(JunitCase(f"{classname}::{name}" if classname else name, seconds))
    return cases


def check_runtime(junit_path: Path, config: dict[str, Any]) -> tuple[float, list[JunitCase]]:
    cases = _parse_junit(junit_path)
    if not cases:
        raise SuiteHealthError(f"JUnit report has no testcases: {junit_path}")
    total = sum(case.seconds for case in cases)
    budget = float(config["backend_pr_runtime_budget_seconds"])
    slow_threshold = float(config["runtime_slow_test_gate_seconds"])
    errors: list[str] = []
    if total > budget:
        errors.append(
            f"PR suite runtime {total:.1f}s exceeds backend_pr_runtime_budget_seconds {budget:.1f}s"
        )
    for case in cases:
        if case.seconds > slow_threshold:
            errors.append(
                f"{case.name} took {case.seconds:.2f}s (slow threshold "
                f"{slow_threshold:.1f}s); mark @pytest.mark.slow or speed it up"
            )
    if len(cases) > int(config["soft_test_count_ceiling"]):
        print(
            f"suite-health: warning: {len(cases)} tests exceeds soft ceiling "
            f"{config['soft_test_count_ceiling']} (observation only)",
            file=sys.stderr,
        )
    if errors:
        raise SuiteHealthError("\n".join(errors))
    print(f"suite-health: runtime OK ({len(cases)} tests, {total:.1f}s <= {budget:.1f}s)")
    return total, cases


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise SuiteHealthError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout


def _base_commit(root: Path, base_ref: str | None) -> str:
    ref = (base_ref or os.environ.get("AMPY3_DIFF_BASE") or "").strip()
    # GitHub sends an all-zero before SHA for new refs/tag pushes; treat it as
    # absent and fall back to origin/main. Genuinely missing refs still fail.
    if not ref or ref == "0" * 40:
        ref = "origin/main"
    _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")
    return _git(root, "merge-base", ref, "HEAD").strip()


def _added_lines(root: Path, base: str, pathspecs: list[str]) -> dict[str, set[int]]:
    diff = _git(
        root,
        "diff",
        "--unified=0",
        "--no-color",
        "--diff-filter=AM",
        base,
        "--",
        *pathspecs,
    )
    changed: dict[str, set[int]] = {}
    current: str | None = None
    hunk = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif line.startswith("@@ ") and current is not None:
            match = hunk.match(line)
            if not match:
                continue
            start = int(match.group(1))
            count = int(match.group(2) or "1")
            if count:
                changed.setdefault(current, set()).update(range(start, start + count))
    return changed


def compute_diff_coverage(
    changed: dict[str, set[int]],
    coverage: dict[str, Any],
    root: Path = ROOT,
) -> tuple[int, int]:
    covered = 0
    executable = 0
    for file, lines in changed.items():
        if not file.startswith("app/") or not file.endswith(".py"):
            continue
        entry = coverage.get(file)
        if entry is None:
            # Fail closed for a changed app file absent from the coverage map.
            executable += len(lines)
            continue
        executed = set(entry.get("executed_lines", []))
        missing = set(entry.get("missing_lines", []))
        changed_executable = lines & (executed | missing)
        executable += len(changed_executable)
        covered += len(changed_executable & executed)
    return covered, executable


def check_diff_coverage(
    root: Path,
    coverage_path: Path,
    config: dict[str, Any],
    base_ref: str | None,
) -> float:
    base = _base_commit(root, base_ref)
    changed = _added_lines(root, base, ["app"])
    coverage = _load_json(coverage_path)
    files = coverage.get("files", {}) if isinstance(coverage, dict) else {}
    covered, executable = compute_diff_coverage(changed, files, root)
    minimum = float(config["diff_coverage_min_percent"])
    if executable == 0:
        print("suite-health: diff coverage OK (no changed executable app lines)")
        return 100.0
    percent = covered / executable * 100
    if percent < minimum:
        raise SuiteHealthError(
            f"diff coverage {percent:.1f}% ({covered}/{executable} changed app lines) "
            f"is below {minimum:.1f}%"
        )
    print(f"suite-health: diff coverage OK ({percent:.1f}% of {executable} changed app lines)")
    return percent


def _has_observable_assertion(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            return True
        if isinstance(child, ast.Call):
            func = child.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name in {
                "raises",
                "warns",
                "assertRaises",
                "assertRaisesRegex",
                "assertWarns",
                "assertLogs",
                "fail",
                "assert_",
            }:
                return True
    return False


def validate_python_new_tests(path: Path, added: set[int]) -> list[str]:
    text = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        return [f"{path}: cannot parse: {error}"]
    errors: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_") or node.lineno not in added:
            continue
        doc = ast.get_docstring(node) or ""
        if not re.search(r"protects:\s*\S", doc, re.IGNORECASE):
            errors.append(
                f"{path}:{node.lineno} {node.name} must state 'Protects: <behaviour/failure mode>' "
                "in its docstring (ADR 0023 new-test justification)"
            )
        if not _has_observable_assertion(node):
            errors.append(
                f"{path}:{node.lineno} {node.name} has no observable assertion "
                "(snapshot-only/mock-call-only tests are rejected)"
            )
    return errors


JS_TEST_CALL = re.compile(r"(?<!//)\b(?:it|test)(?:\.\w+)?\s*\(")
JS_EXPECT = re.compile(r"\bexpect\([^\n]*?\)\.([A-Za-z0-9_]+)")
JS_TAUTOLOGY_MATCHERS = {
    "toMatchSnapshot",
    "toMatchInlineSnapshot",
    "toHaveBeenCalled",
    "toHaveBeenCalledTimes",
    "toHaveBeenCalledWith",
    "toHaveBeenLastCalledWith",
    "toHaveBeenNthCalledWith",
}


def validate_js_new_tests(path: Path, added: set[int]) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    errors: list[str] = []
    for lineno in sorted(added):
        if lineno < 1 or lineno > len(lines):
            continue
        line = lines[lineno - 1]
        if not JS_TEST_CALL.search(line):
            continue
        start = lineno - 3 if lineno >= 3 else 0
        end = lineno
        while end < len(lines):
            if end > lineno and re.match(r"^\s*\}\);?\s*$", lines[end]):
                break
            end += 1
        block = "\n".join(lines[start : end + 1])
        title = line.strip()
        if not re.search(r"protects:\s*\S", block, re.IGNORECASE):
            errors.append(
                f"{path}:{lineno} new test {title!r} needs a nearby "
                "'// Protects: <behaviour/failure mode>' comment "
                "(ADR 0023 new-test justification)"
            )
        matchers = JS_EXPECT.findall(block)
        if not matchers:
            errors.append(
                f"{path}:{lineno} new test {title!r} has no expect() assertion "
                "(snapshot-only/mock-call-only tests are rejected)"
            )
        elif all(matcher in JS_TAUTOLOGY_MATCHERS for matcher in matchers):
            errors.append(
                f"{path}:{lineno} new test {title!r} only asserts snapshot/mock calls "
                "(snapshot-only/mock-call-only tests are rejected)"
            )
    return errors


def check_new_test_justification(root: Path, base_ref: str | None) -> None:
    base = _base_commit(root, base_ref)
    pathspecs = [
        "tests",
        "clients/python/tests",
        "mcp/ampy3-mcp/tests",
        "web/src",
        "web/e2e",
        "web/e2e-critical",
    ]
    changed = _added_lines(root, base, pathspecs)
    errors: list[str] = []
    for file, lines in sorted(changed.items()):
        if not lines:
            continue
        path = root / file
        if not path.is_file():
            continue
        if file.endswith(".py") and ("/tests/" in f"/{file}" or file.startswith("tests/")):
            errors.extend(validate_python_new_tests(path, lines))
        elif file.endswith((".ts", ".tsx")) and (
            ".test." in file or ".spec." in file or "/e2e" in file
        ):
            errors.extend(validate_js_new_tests(path, lines))
    if errors:
        raise SuiteHealthError("\n".join(errors))
    print(f"suite-health: new-test justification OK ({len(changed)} changed test file(s))")


def module_mutation_scores(mutants_dir: Path) -> dict[str, dict[str, Any]]:
    scores: dict[str, dict[str, Any]] = {}
    for meta in sorted(mutants_dir.rglob("*.meta")):
        relative = meta.relative_to(mutants_dir).as_posix()
        if not relative.endswith(".meta"):
            continue
        module = relative[: -len(".meta")]
        data = json.loads(meta.read_text(encoding="utf-8"))
        counts: dict[str, int] = {}
        for exit_code in data.get("exit_code_by_key", {}).values():
            status = MUTMUT_STATUS.get(exit_code, "suspicious")
            counts[status] = counts.get(status, 0) + 1
        total = sum(counts.values())
        skipped = counts.get("skipped", 0)
        tested = total - skipped
        killed = counts.get("killed", 0) + counts.get("timeout", 0)
        score = killed / tested * 100 if tested else 0.0
        scores[module] = {"total": total, "counts": counts, "score": score}
    return scores


def check_mutation_floors(
    root: Path, mutants_dir: Path, config: dict[str, Any]
) -> dict[str, float]:
    scores = module_mutation_scores(mutants_dir)
    errors: list[str] = []
    report: dict[str, float] = {}
    for entry in config["mutation_score_modules"]:
        module = entry["module"]
        floor = float(entry["floor"])
        if module not in scores:
            errors.append(f"no mutmut results for critical module {module} in {mutants_dir}")
            continue
        score = scores[module]["score"]
        report[module] = score
        if score < floor:
            errors.append(f"{module} mutation score {score:.1f}% is below floor {floor:.1f}%")
    if errors:
        raise SuiteHealthError("\n".join(errors))
    for module, score in sorted(report.items()):
        print(f"suite-health: mutation OK {module} {score:.1f}%")
    return report


def _print_registers_ok(root: Path) -> None:
    load_config(root)
    quarantine = validate_quarantine(root)
    invariants = validate_invariants(root)
    contracts = validate_contract_map(root)
    print(
        "suite-health: registers OK "
        f"({len(quarantine)} quarantine, {len(invariants)} invariants, "
        f"{sum(len(section) for section in contracts.values())} contract entries)"
    )


def _resolve_path(root: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("registers", help="validate quarantine/invariants/contract registers")

    runtime = sub.add_parser("runtime", help="enforce PR runtime budget and slow threshold")
    runtime.add_argument("--junit", default=str(DEFAULT_JUNIT))

    diff = sub.add_parser("diff-coverage", help="enforce coverage on changed app lines")
    diff.add_argument("--coverage-json", default=str(DEFAULT_COVERAGE))
    diff.add_argument("--base-ref", default=None)

    new_tests = sub.add_parser("new-test-justification", help="require new-test justification")
    new_tests.add_argument("--base-ref", default=None)

    mutation = sub.add_parser("mutation", help="enforce per-module mutation floors")
    mutation.add_argument("--mutants-dir", default=str(DEFAULT_MUTANTS_DIR))

    pr_gate = sub.add_parser("pr-gate", help="runtime + diff coverage + new-test gate")
    pr_gate.add_argument("--junit", default=str(DEFAULT_JUNIT))
    pr_gate.add_argument("--coverage-json", default=str(DEFAULT_COVERAGE))
    pr_gate.add_argument("--base-ref", default=None)
    return parser


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "registers":
            _print_registers_ok(root)
        elif args.command == "runtime":
            config = load_config(root)
            check_runtime(_resolve_path(root, args.junit), config)
        elif args.command == "diff-coverage":
            config = load_config(root)
            check_diff_coverage(
                root, _resolve_path(root, args.coverage_json), config, args.base_ref
            )
        elif args.command == "new-test-justification":
            check_new_test_justification(root, args.base_ref)
        elif args.command == "mutation":
            config = load_config(root)
            check_mutation_floors(root, _resolve_path(root, args.mutants_dir), config)
        elif args.command == "pr-gate":
            config = load_config(root)
            check_runtime(_resolve_path(root, args.junit), config)
            check_diff_coverage(
                root, _resolve_path(root, args.coverage_json), config, args.base_ref
            )
            check_new_test_justification(root, args.base_ref)
    except SuiteHealthError as error:
        print(f"suite-health: FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
