"""CI parity: the commands in tools/verify.py and ci.yml must match.

Workflow/job/step parsing and command comparison come from the exact-pinned
``quoin_devtools.ci_parity`` package. This file keeps Ampy3's host invariants:
the bidirectional parity gate (including working directories and CI-only steps
excluded by name, with each exclusion asserted to still match a real CI step),
and mutation-proof red paths for workflow/verify drift. Adapted from
mcp-gateway's tests/static/test_ci_parity.py for Ampy3's single CI workflow.
Steps that cannot run as local argv lists (bash heredocs/loops, a $PWD docker
invocation -- see tools/verify.py) are excluded by step name.
"""

from __future__ import annotations

from pathlib import Path

from quoin_devtools.ci_parity import (
    WorkflowStep,
    assert_ci_parity,
    check_ci_parity,
    extract_commands_ast,
    parse_workflow_commands,
    parse_workflow_steps,
)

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


def _verify_steps() -> list[WorkflowStep]:
    return extract_commands_ast(VERIFY_PATH.read_text(encoding="utf-8"))


def test_excluded_steps_exist_in_ci() -> None:
    ci_names = {
        step.name
        for step in parse_workflow_steps(CI_PATH.read_text(encoding="utf-8"))
        if step.name is not None
    }
    missing = EXCLUDED_STEP_NAMES - ci_names
    assert not missing, f"exclusions no longer match CI steps (renamed?): {sorted(missing)}"


def test_verify_and_ci_commands_match() -> None:
    ci_commands = parse_workflow_commands(CI_PATH.read_text(encoding="utf-8"))
    verify_steps = _verify_steps()
    assert ci_commands, "parsed no run: commands from ci.yml"
    assert verify_steps, "parsed no commands from tools/verify.py"

    report = assert_ci_parity([CI_PATH], VERIFY_PATH, exclude_names=EXCLUDED_STEP_NAMES)
    assert report.ok
    assert report.missing_in_workflow == ()
    assert report.missing_in_verify == ()


def test_working_directories_are_parsed_and_checked() -> None:
    ci_steps = parse_workflow_steps(CI_PATH.read_text(encoding="utf-8"))
    frontend_cwds = {step.cwd for step in ci_steps if step.job == "frontend-lint"}
    assert frontend_cwds == {"web"}
    assert {step.cwd for step in _verify_steps()} >= {
        "",
        "web",
        "clients/python",
        "mcp/ampy3-mcp",
    }


def test_added_ci_command_is_reported_missing(tmp_path: Path) -> None:
    """Demonstrate the red path without mutating the committed workflow."""
    original = CI_PATH.read_text(encoding="utf-8")
    anchor = (
        "      - name: Verify version files agree\n"
        "        run: python tools/bump_version.py check\n"
    )
    assert anchor in original
    mutated = tmp_path / "ci.yml"
    mutated.write_text(
        original.replace(
            anchor,
            "      - name: Brand new check\n        run: uv run a-brand-new-step\n" + anchor,
            1,
        ),
        encoding="utf-8",
    )
    report = check_ci_parity([mutated], VERIFY_PATH, exclude_names=EXCLUDED_STEP_NAMES)
    assert not report.ok
    assert [step.command for step in report.missing_in_verify] == ["uv run a-brand-new-step"]
    assert report.missing_in_workflow == ()


def test_verify_command_without_ci_step_is_reported_missing(tmp_path: Path) -> None:
    original = VERIFY_PATH.read_text(encoding="utf-8")
    marker = '"uv lock --check"'
    assert marker in original
    occurrences = original.count(marker)
    assert occurrences
    mutated = tmp_path / "verify.py"
    mutated.write_text(
        original.replace(marker, '"uv lock --check --brand-new"'),
        encoding="utf-8",
    )
    # The same command may legitimately appear for several subprojects (the
    # app, clients/python and ampy3-mcp each lock independently); every
    # occurrence is reported in both directions.
    report = check_ci_parity([CI_PATH], mutated, exclude_names=EXCLUDED_STEP_NAMES)
    assert not report.ok
    assert [step.command for step in report.missing_in_workflow] == [
        "uv lock --check --brand-new"
    ] * occurrences
    assert [step.command for step in report.missing_in_verify] == ["uv lock --check"] * occurrences


def test_working_directory_drift_is_reported_missing(tmp_path: Path) -> None:
    original = CI_PATH.read_text(encoding="utf-8")
    assert "        working-directory: web\n" in original
    mutated = tmp_path / "ci.yml"
    mutated.write_text(
        original.replace(
            "        working-directory: web\n",
            "        working-directory: apps/web\n",
            1,
        ),
        encoding="utf-8",
    )
    report = check_ci_parity([mutated], VERIFY_PATH, exclude_names=EXCLUDED_STEP_NAMES)
    assert not report.ok
    assert "web" in {step.cwd for step in report.missing_in_workflow}
    assert "apps/web" in {step.cwd for step in report.missing_in_verify}
