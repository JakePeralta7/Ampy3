"""CI parity: the commands in tools/verify.py and ci.yml must match.

The check is mechanical and bidirectional: parse the run steps out of
.github/workflows/ci.yml, extract the command strings from the COMMANDS
table in tools/verify.py, and require the normalized sets to be equal.
Adding a step to either side without mirroring it in the other therefore
fails this test. Adapted from mcp-gateway's tests/static/test_ci_parity.py
for Ampy3's single CI workflow; steps that cannot run as local argv lists
(bash heredocs/loops, a $PWD docker invocation -- see tools/verify.py)
are excluded by step name, and this test asserts each exclusion still
matches a real CI step so the list cannot silently rot.
"""

import ast
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"
VERIFY_PATH = ROOT / "tools" / "verify.py"

# CI-only steps with no local argv equivalent (rationale in tools/verify.py).
EXCLUDED_STEP_NAMES = {
    "Verify pinned toolchain versions",
    "Install PostgreSQL client (backup tests)",
    "Scan history for committed secrets",
    "Smoke test — built stack reports ready and worker starts",
    "Smoke test cleanup",
}


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _normalized_set(commands: list[str]) -> set[str]:
    return {_normalize(command) for command in commands if _normalize(command)}


def _missing(commands: list[str], available: set[str]) -> list[str]:
    return [command for command in commands if _normalize(command) not in available]


def _ci_steps() -> list[tuple[str, str]]:
    workflow = yaml.safe_load(CI_PATH.read_text(encoding="utf-8"))
    steps: list[tuple[str, str]] = []
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if "run" in step:
                steps.append((step.get("name", ""), step["run"]))
    return steps


def _ci_commands() -> list[str]:
    return [command for name, command in _ci_steps() if name not in EXCLUDED_STEP_NAMES]


def _verify_commands(verify_text: str) -> list[str]:
    """Pull the command string (last element) out of each COMMANDS tuple."""
    tree = ast.parse(verify_text)
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign | ast.Assign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "COMMANDS" for t in targets):
            continue
        value = node.value
        if not isinstance(value, ast.List):
            continue
        commands: list[str] = []
        for entry in value.elts:
            if isinstance(entry, ast.Tuple) and entry.elts:
                last = entry.elts[-1]
                if isinstance(last, ast.Constant) and isinstance(last.value, str):
                    commands.append(last.value)
        return commands
    raise AssertionError("no COMMANDS table found in tools/verify.py")


def test_excluded_steps_exist_in_ci():
    ci_names = {name for name, _command in _ci_steps()}
    missing = EXCLUDED_STEP_NAMES - ci_names
    assert not missing, f"exclusions no longer match CI steps (renamed?): {sorted(missing)}"


def test_verify_and_ci_commands_match() -> None:
    ci_commands = _ci_commands()
    verify_commands = _verify_commands(VERIFY_PATH.read_text(encoding="utf-8"))
    assert ci_commands, "parsed no run: commands from ci.yml"
    assert verify_commands, "parsed no commands from tools/verify.py"

    ci_set = _normalized_set(ci_commands)
    verify_set = _normalized_set(verify_commands)
    problems: list[str] = []
    for label, commands, available in (
        (
            "in tools/verify.py but missing from .github/workflows/ci.yml",
            verify_commands,
            ci_set,
        ),
        (
            "in .github/workflows/ci.yml but missing from tools/verify.py",
            ci_commands,
            verify_set,
        ),
    ):
        missing = _missing(commands, available)
        if missing:
            problems.append(label + ":\n" + "\n".join(missing))
    assert not problems, "CI/verify command drift:\n" + "\n".join(problems)


def test_added_ci_command_is_reported_missing() -> None:
    """Demonstrate the red path without mutating the committed workflow."""
    ci_commands = _ci_commands() + ["uv run a-brand-new-step"]
    verify_set = _normalized_set(_verify_commands(VERIFY_PATH.read_text(encoding="utf-8")))
    assert _missing(ci_commands, verify_set) == ["uv run a-brand-new-step"]


def test_verify_command_without_ci_step_is_reported_missing() -> None:
    original = VERIFY_PATH.read_text(encoding="utf-8")
    marker = '"uv lock --check"'
    verify_text = original.replace(marker, '"uv lock --check --brand-new"')
    ci_set = _normalized_set(_ci_commands())
    # The same command may legitimately appear for several subprojects (the
    # app and clients/python both lock independently); every occurrence is
    # reported.
    expected = ["uv lock --check --brand-new"] * original.count(marker)
    assert expected
    assert _missing(_verify_commands(verify_text), ci_set) == expected
