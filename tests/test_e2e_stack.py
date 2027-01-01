"""Contract tests for the real-backend critical-journey E2E stack and CI gate.

The stack helper is only useful if it fails closed on unsafe inputs and if CI
actually runs both Playwright suites against the real backend. These tests pin
the host-owned pieces: scratch database naming guard, loopback-only broker,
digest-pinned Valkey image, setup-token extraction, and the workflow/verify
wiring that keeps the journey required.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from quoin_devtools.testing import DestructiveDatabaseError

from tools import e2e_stack
from tools import verify as verify_tool

ROOT = Path(__file__).resolve().parents[1]
CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"
CRITICAL_SPEC = ROOT / "web" / "e2e-critical" / "critical-journey.spec.ts"
CRITICAL_CONFIG = ROOT / "web" / "playwright.critical.config.ts"


def test_database_config_reads_env_and_test_url_fallback() -> None:
    from_env = e2e_stack.resolve_database_config(
        {
            "DATABASE_USERNAME": "ci_test",
            "DATABASE_PASSWORD": "secret",
            "DATABASE_HOST": "db.example",
            "DATABASE_PORT": "6543",
        }
    )
    assert (from_env.username, from_env.password, from_env.host, from_env.port) == (
        "ci_test",
        "secret",
        "db.example",
        6543,
    )

    from_url = e2e_stack.resolve_database_config(
        {
            "AMPY3_TEST_DATABASE_URL": "postgresql+psycopg://ci_test:pa%40ss@db.example:6543/ampy3_test"
        }
    )
    assert (from_url.username, from_url.password, from_url.host, from_url.port) == (
        "ci_test",
        "pa@ss",
        "db.example",
        6543,
    )


def test_database_config_fails_closed_without_credentials() -> None:
    with pytest.raises(RuntimeError, match="needs PostgreSQL"):
        e2e_stack.resolve_database_config({})


def test_database_name_guard_rejects_non_disposable_names() -> None:
    assert e2e_stack.resolve_database_name({"AMPY3_E2E_DATABASE_NAME": "ampy3_e2e_test"}) == (
        "ampy3_e2e_test"
    )
    with pytest.raises(DestructiveDatabaseError, match="_test"):
        e2e_stack.resolve_database_name({"AMPY3_E2E_DATABASE_NAME": "ampy3"})


def test_valkey_url_must_be_explicit_loopback() -> None:
    assert (
        e2e_stack.validate_loopback_broker_url("redis://127.0.0.1:6379/0")
        == "redis://127.0.0.1:6379/0"
    )
    with pytest.raises(RuntimeError, match="non-loopback"):
        e2e_stack.validate_loopback_broker_url("redis://valkey.prod.example:6379/0")
    with pytest.raises(RuntimeError, match="redis:// or valkey://"):
        e2e_stack.validate_loopback_broker_url("https://127.0.0.1:6379/0")


def test_valkey_image_is_the_digest_pinned_compose_image(tmp_path: Path) -> None:
    image = e2e_stack.read_valkey_image()
    assert re.fullmatch(r"valkey/valkey:[^\s@]+@sha256:[0-9a-f]{64}", image)

    unpinned = tmp_path / "compose.yaml"
    unpinned.write_text(
        "services:\n  valkey:\n    image: valkey/valkey:latest\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="digest-pinned"):
        e2e_stack.read_valkey_image(unpinned)


def test_setup_token_is_parsed_without_logging_the_rest(tmp_path: Path) -> None:
    log = tmp_path / "backend.log"
    log.write_text(
        '{"message": "Ampy3 setup token for this boot: tok_ABC-123 (keep it secret)"}\n',
        encoding="utf-8",
    )
    assert e2e_stack.read_setup_token(log) == "tok_ABC-123"
    assert e2e_stack.read_setup_token(tmp_path / "missing.log") is None


def _ci_job(name: str) -> dict:
    workflow = yaml.safe_load(CI_PATH.read_text(encoding="utf-8"))
    return workflow["jobs"][name]


def test_ci_e2e_job_runs_both_playwright_suites() -> None:
    job = _ci_job("e2e")
    assert "timeout-minutes" in job
    steps = job["steps"]
    runs = {step.get("name"): step.get("run") for step in steps if isinstance(step.get("run"), str)}
    assert runs["Playwright responsive suite (mocked)"] == "pnpm run test:e2e"
    assert runs["Playwright critical journey (real backend)"] == "pnpm run test:e2e:critical"
    assert "playwright install --with-deps chromium" in runs["Install Playwright browser"]

    critical = next(
        step for step in steps if step.get("name") == "Playwright critical journey (real backend)"
    )
    assert critical["working-directory"] == "web"


def test_ci_e2e_services_are_digest_pinned_and_match_compose() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    services = _ci_job("e2e")["services"]
    assert services["postgres"]["image"] == compose["services"]["postgres"]["image"]
    assert services["valkey"]["image"] == compose["services"]["valkey"]["image"]
    assert _ci_job("e2e")["env"]["AMPY3_E2E_VALKEY_URL"] == "redis://127.0.0.1:6379/0"


def test_verify_runs_the_playwright_gates_with_postgres_env() -> None:
    entries = {
        entry[0]: entry for entry in verify_tool.COMMANDS if entry and isinstance(entry[0], str)
    }
    for name, command in (
        ("Install Playwright browser", "pnpm exec playwright install --with-deps chromium"),
        ("Playwright responsive suite (mocked)", "pnpm run test:e2e"),
        ("Playwright critical journey (real backend)", "pnpm run test:e2e:critical"),
    ):
        assert entries[name][-1] == command
        assert entries[name][-2] == "web"
    assert "Playwright critical journey (real backend)" in verify_tool._PG_STEPS


def test_web_package_exposes_the_critical_journey_script() -> None:
    package = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert package["scripts"]["test:e2e:critical"] == (
        "playwright test --config playwright.critical.config.ts"
    )


def test_critical_journey_spec_is_real_backend_visible_and_sleep_free() -> None:
    spec = CRITICAL_SPEC.read_text(encoding="utf-8")
    config = CRITICAL_CONFIG.read_text(encoding="utf-8")
    for forbidden in ("page.route", "routeWebSocket", "waitForTimeout", "setTimeout"):
        assert forbidden not in spec, forbidden
    assert "tools/e2e_stack.py" in config
    assert "port: 44175" in config
    assert "e2e-critical" in config
    for locator in (
        "getByRole(",
        "getByLabel(",
        "getByText(",
        "toBeVisible()",
        "readFileSync(SETUP_TOKEN_FILE",
    ):
        assert locator in spec, locator
