"""Run every CI check locally, in CI order, stopping at the first failure.

    python tools/verify.py

Each command below is copied verbatim from the matching run step in
.github/workflows/ci.yml; tests/test_ci_parity.py fails when CI gains a
step that is not mirrored here (and when this list gains one CI does not
have). Commands run as argv lists via subprocess.run with no shell, so
the script behaves identically on Windows and Linux. Multi-line blocks
(including backslash-continued lines) run one logical line at a time,
stopping at the first failure so a failing line cannot be masked by a
later passing one.

The pytest, migration-test and critical-journey E2E steps need PostgreSQL.
When AMPY3_TEST_DATABASE_URL is set it is used as-is (CI passes its service
container). Otherwise this script starts a throwaway postgres container
-- digest-pinned to the same image the CI service container uses -- on a
Docker-assigned loopback port, waits until it accepts connections, runs
those steps against it, and always removes the container afterwards. No
Docker and no URL is a hard failure with instructions, never a silent
test skip. The critical-journey E2E step also needs a loopback Valkey; it
uses AMPY3_E2E_VALKEY_URL when set and otherwise starts a throwaway
digest-pinned valkey container with Docker (fail-closed without either).
Generic argv step running and PostgreSQL container/database
context handling come from the exact-pinned ``quoin-devtools`` package;
Ampy3 keeps its COMMANDS table, CI-only exclusions, CI image and
credential config, and DATABASE_* environment mapping.

CI steps deliberately NOT mirrored (also excluded, by name, in
tests/test_ci_parity.py):

- "Verify pinned toolchain versions": a bash heredoc piping a Python
  program to stdin; not expressible as an argv list cross-platform.
- "Install PostgreSQL client (backup tests)": installs the PGDG
  postgresql-client-19 apt package and PATH on the Ubuntu runner; locally the
  backup test uses the host's matching pg_dump/pg_restore.
- "Scan history for committed secrets": a docker run whose volume uses
  the shell's $PWD expansion.
- "Smoke test ..." (docker-build job): bash loops driving a composed
  postgres/valkey/web/worker stack; the docker-build steps themselves
  are actions, not run commands.

The per-job pip installs CI repeats into each fresh job environment are
mirrored once here (installing into the already-prepared local
environment repeatedly would only churn it).

Entries are (name, command) or (name, cwd, command) where cwd is a path
relative to the repo root (the frontend steps run in web/, matching the
CI job's working-directory). The command string is always the last
element of the tuple, which is what the parity test extracts.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from quoin_devtools.verify import (
    PostgresDatabase,
    docker_available,
    parse_steps,
    postgres_database,
    read_postgres_image,
    run_step,
)

ROOT = Path(__file__).resolve().parents[1]
CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"

# (CI step name, run value verbatim) -- frontend entries add a cwd element
# between the name and the command.
COMMANDS: list[tuple[str, ...]] = [
    (
        "Install ruff (from hashed dev lockfile)",
        "pip install --require-hashes -r requirements-dev.lock",
    ),
    ("Ruff check", "ruff check app/ tests/ scripts/ tools/ migrate.py docker/"),
    (
        "Ruff format check",
        "ruff format --check app/ tests/ scripts/ tools/ migrate.py docker/",
    ),
    ("Verify version files agree", "python tools/bump_version.py check"),
    ("API schema used by the UI is current", "python tools/export_openapi.py --check"),
    ("Install dependencies", "web", "pnpm install --frozen-lockfile"),
    (
        "Generated API types are current",
        "web",
        "pnpm run gen:api\ngit diff --exit-code src/api/schema.d.ts",
    ),
    ("Biome check", "web", "pnpm run lint"),
    ("Token check", "web", "pnpm run check:tokens"),
    ("Contrast check", "web", "pnpm run check:contrast"),
    ("Icon check", "web", "pnpm run check:icons"),
    ("Icon check (canonical)", "web", "pnpm run check:icons:canonical"),
    ("Type check", "web", "pnpm run typecheck"),
    ("App tests (with coverage floor)", "web", "pnpm run test:coverage"),
    ("Build", "web", "pnpm run build"),
    ("Bundle check", "web", "pnpm run check:bundle"),
    (
        "Install Playwright browser",
        "web",
        "pnpm exec playwright install --with-deps chromium",
    ),
    ("Playwright responsive suite (mocked)", "web", "pnpm run test:e2e"),
    (
        "Playwright critical journey (real backend)",
        "web",
        "pnpm run test:e2e:critical",
    ),
    (
        "Install dependencies",
        "pip install --require-hashes -r requirements-dev.lock\npip install --no-deps -e .\n",
    ),
    (
        "Pytest",
        'python -m pytest --tb=short -q -m "not slow" --cov=app --cov-fail-under=76 '
        "--cov-report=json:.suite-health/coverage.json --junitxml=.suite-health/pytest.xml",
    ),
    (
        "Suite-health ratchets",
        "python tools/check_suite_health.py pr-gate "
        "--junit .suite-health/pytest.xml --coverage-json .suite-health/coverage.json",
    ),
    (
        "Migration tests against PostgreSQL",
        "python -m pytest -q --tb=short tests/test_migrations.py "
        "tests/test_phase0_deleted_revision_probe.py tests/test_phase0_bulk_expire_probe.py "
        "tests/test_task7_dispatch.py tests/test_celery_e2e.py",
    ),
    ("Verify uv.lock is current", "uv lock --check"),
    (
        "Verify exported lockfiles are current",
        "uv export --frozen --no-dev --no-emit-project --format requirements-txt \\\n"
        "  --hashes --output-file requirements.lock\n"
        "uv export --frozen --extra dev --no-emit-project --format requirements-txt \\\n"
        "  --hashes --output-file requirements-dev.lock\n"
        "git diff --exit-code -- requirements.lock requirements-dev.lock\n",
    ),
    (
        "ampy3-client lockfile is current",
        "clients/python",
        "uv lock --check",
    ),
    (
        "ampy3-client install (locked)",
        "clients/python",
        "uv sync --frozen --group dev",
    ),
    ("ampy3-client lint", "clients/python", "uv run ruff check ."),
    ("ampy3-client format check", "clients/python", "uv run ruff format --check ."),
    ("ampy3-client type check", "clients/python", "uv run mypy src"),
    ("ampy3-client import layers", "clients/python", "uv run lint-imports"),
    (
        "ampy3-client registry check",
        "clients/python",
        "uv run python -m ampy3_client --check",
    ),
    (
        "ampy3-client OpenAPI contract",
        "clients/python",
        "uv run python scripts/check_openapi_contract.py",
    ),
    (
        "ampy3-client generated models are current",
        "clients/python",
        "uv run python scripts/generate_models.py\n"
        "git diff --exit-code -- src/ampy3_client/models/_generated.py",
    ),
    ("ampy3-client test", "clients/python", "uv run pytest -q"),
    ("ampy3-client build (no sources)", "clients/python", "uv build --no-sources"),
    (
        "ampy3-client wheel contents",
        "clients/python",
        "uv run python scripts/check_wheel.py",
    ),
    ("ampy3-mcp lockfile is current", "mcp/ampy3-mcp", "uv lock --check"),
    ("ampy3-mcp install (locked)", "mcp/ampy3-mcp", "uv sync --frozen --group dev"),
    ("ampy3-mcp lint", "mcp/ampy3-mcp", "uv run ruff check ."),
    ("ampy3-mcp format check", "mcp/ampy3-mcp", "uv run ruff format --check ."),
    ("ampy3-mcp type check", "mcp/ampy3-mcp", "uv run mypy src"),
    ("ampy3-mcp test", "mcp/ampy3-mcp", "uv run pytest -q"),
    ("ampy3-mcp build (no sources)", "mcp/ampy3-mcp", "uv build --no-sources"),
    (
        "ampy3-mcp wheel contents",
        "mcp/ampy3-mcp",
        "uv run --frozen --group dev python scripts/check_wheel.py",
    ),
    (
        "Build docs (strict)",
        "uv sync --frozen --extra docs\nuv run --frozen --extra docs mkdocs build --strict\n",
    ),
    (
        "mypy (strict baseline)",
        "python -m mypy --strict --follow-imports=silent \\\n"
        "  app/core/errors.py \\\n"
        "  app/core/urls.py \\\n"
        "  app/services/__init__.py \\\n"
        "  app/services/schedule_service.py \\\n"
        "  app/services/sync_errors.py \\\n"
        "  app/services/sync_presenters.py \\\n"
        "  app/api/error_handlers.py \\\n"
        "  app/core/http_middleware.py \\\n"
        "  app/metrics.py \\\n"
        "  app/backup.py\n",
    ),
    (
        "Vulnerability scan (uv audit)",
        "uv audit --ignore-until-fixed PYSEC-2026-282",
    ),
    (
        "Audit locked dependencies",
        'pip install "pip-audit==2.10.1"\n'
        "pip-audit -r requirements.lock --strict --progress-spinner off \\\n"
        "  --ignore-vuln PYSEC-2026-282\n",
    ),
]

TEST_DATABASE_URL_ENV = "AMPY3_TEST_DATABASE_URL"
_PG_STEPS = {
    "Pytest",
    "Migration tests against PostgreSQL",
    "Playwright critical journey (real backend)",
}
_READY_TIMEOUT_SECONDS = 90

# The CI service container (ci.yml test/migration-tests jobs): user and
# database names below must stay in step with its env block.
_TEST_DB_USER = "ci_test"
_TEST_DB_NAME = "ampy3_test"

_NO_DATABASE_MESSAGE = (
    f"Cannot run the PostgreSQL test steps: {TEST_DATABASE_URL_ENV} is not set and Docker "
    "is not available.\n\n"
    "Start Docker (verify.py provisions a throwaway postgres container), "
    f"or set {TEST_DATABASE_URL_ENV} to an empty PostgreSQL database, for example:\n"
    f"  postgresql+psycopg://{_TEST_DB_USER}:{_TEST_DB_USER}@127.0.0.1:5432/{_TEST_DB_NAME}"
)


def _echo(message: str) -> None:
    print(message, flush=True)


def _postgres_image() -> str:
    try:
        return read_postgres_image(CI_PATH)
    except ValueError as error:
        raise RuntimeError("ci.yml has no digest-pinned postgres service image to reuse") from error


@contextmanager
def _postgres_database() -> Iterator[PostgresDatabase]:
    """Yield Ampy3's PostgreSQL test database, provisioning a container if needed."""
    with postgres_database(
        _postgres_image(),
        user=_TEST_DB_USER,
        database=_TEST_DB_NAME,
        scheme="postgresql+psycopg",
        env_var=TEST_DATABASE_URL_ENV,
        container_prefix="ampy3-test-postgres",
        ready_timeout=_READY_TIMEOUT_SECONDS,
        purpose="PostgreSQL test steps",
        echo=_echo,
    ) as database:
        yield database


def _pg_env(database: PostgresDatabase) -> dict[str, str]:
    """Environment for the PostgreSQL steps, mirroring the CI job env."""
    return {
        **os.environ,
        TEST_DATABASE_URL_ENV: database.url,
        "PYTHONPATH": ".",
        "DATABASE_USERNAME": database.user or _TEST_DB_USER,
        "DATABASE_PASSWORD": database.password,
        "DATABASE_HOST": database.host or "127.0.0.1",
        "DATABASE_PORT": str(database.port or 5432),
        "DATABASE_NAME": database.database or _TEST_DB_NAME,
    }


def main() -> int:
    if not os.environ.get(TEST_DATABASE_URL_ENV, "").strip() and not docker_available():
        print(_NO_DATABASE_MESSAGE, file=sys.stderr, flush=True)
        return 1

    pg_env: dict[str, str] | None = None
    with ExitStack() as stack:
        for step in parse_steps(COMMANDS):
            if step.name in _PG_STEPS:
                if pg_env is None:
                    try:
                        database = stack.enter_context(_postgres_database())
                    except (RuntimeError, ValueError) as error:
                        print(f"FAILED: {error}", file=sys.stderr, flush=True)
                        return 1
                    pg_env = _pg_env(database)
                result = run_step(step, root=ROOT, env=pg_env, echo=_echo)
            else:
                result = run_step(step, root=ROOT, echo=_echo)
            if not result.ok:
                return result.returncode
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
