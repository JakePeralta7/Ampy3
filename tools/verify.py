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

The pytest and migration-test steps need PostgreSQL. When
AMPY3_TEST_DATABASE_URL is set it is used as-is (CI passes its service
container). Otherwise this script starts a throwaway postgres container
-- digest-pinned to the same image the CI service container uses -- on a
Docker-assigned loopback port, waits until it accepts connections, runs
those steps against it, and always removes the container afterwards. No
Docker and no URL is a hard failure with instructions, never a silent
test skip.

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
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]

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
        "Install dependencies",
        "pip install --require-hashes -r requirements-dev.lock\npip install --no-deps -e .\n",
    ),
    ("Pytest", "python -m pytest --tb=short -q --cov=app --cov-fail-under=76"),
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
    ("ampy3-mcp wheel contents", "mcp/ampy3-mcp", "uv run python scripts/check_wheel.py"),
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
_PG_STEPS = {"Pytest", "Migration tests against PostgreSQL"}
_READY_TIMEOUT_SECONDS = 90

# The CI service container (ci.yml test/migration-tests jobs): user and
# database names below must stay in step with its env block.
_POSTGRES_IMAGE = re.compile(r"image:\s*(postgres:[\w.-]+@sha256:[0-9a-f]{64})")
_TEST_DB_USER = "ci_test"
_TEST_DB_NAME = "ampy3"

_NO_DATABASE_MESSAGE = (
    f"Cannot run the PostgreSQL test steps: {TEST_DATABASE_URL_ENV} is not set and Docker "
    "is not available.\n\n"
    "Start Docker (verify.py provisions a throwaway postgres container), "
    f"or set {TEST_DATABASE_URL_ENV} to an empty PostgreSQL database, for example:\n"
    f"  postgresql+psycopg://{_TEST_DB_USER}:{_TEST_DB_USER}@127.0.0.1:5432/{_TEST_DB_NAME}"
)


def _docker_command() -> str | None:
    return shutil.which("docker")


def _docker_available() -> bool:
    docker = _docker_command()
    if docker is None:
        return False
    result = subprocess.run([docker, "info"], capture_output=True)
    return result.returncode == 0


def _postgres_image() -> str:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    match = _POSTGRES_IMAGE.search(ci)
    if match is None:
        raise RuntimeError("ci.yml has no digest-pinned postgres service image to reuse")
    return match.group(1)


def _mapped_port(docker: str, container: str) -> int:
    for _ in range(20):
        result = subprocess.run(
            [docker, "port", container, "5432/tcp"], capture_output=True, text=True
        )
        mapping = result.stdout.strip().splitlines()
        if result.returncode == 0 and mapping:
            return int(mapping[-1].rsplit(":", 1)[1])
        time.sleep(0.25)
    raise RuntimeError(f"could not determine the host port of container {container}")


def _wait_until_ready(docker: str, container: str) -> None:
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        ready = subprocess.run(
            [docker, "exec", container, "pg_isready", "-U", _TEST_DB_USER, "-d", _TEST_DB_NAME],
            capture_output=True,
            text=True,
        )
        if ready.returncode == 0:
            return
        state = subprocess.run(
            [docker, "inspect", "--format", "{{.State.Running}}", container],
            capture_output=True,
            text=True,
        )
        if state.stdout.strip() != "true":
            logs = subprocess.run(
                [docker, "logs", "--tail", "30", container], capture_output=True, text=True
            )
            raise RuntimeError(
                "the test database container exited before it was ready:\n"
                f"{logs.stdout}{logs.stderr}".strip()
            )
        time.sleep(0.5)
    raise RuntimeError(f"the test database did not become ready within {_READY_TIMEOUT_SECONDS}s")


@contextmanager
def _postgres_database() -> Iterator[str]:
    """Yield a Postgres URL, provisioning a throwaway container if needed."""
    configured = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if configured:
        print(f"==> Test database: using {TEST_DATABASE_URL_ENV} from the environment", flush=True)
        yield configured
        return

    docker = _docker_command()
    if docker is None or not _docker_available():
        raise RuntimeError(_NO_DATABASE_MESSAGE)

    image = _postgres_image()
    container = f"ampy3-test-postgres-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(18)
    print(f"==> Test database: starting a throwaway {image}", flush=True)
    started = subprocess.run(
        [
            docker,
            "run",
            "--detach",
            "--rm",
            "--name",
            container,
            "--env",
            f"POSTGRES_USER={_TEST_DB_USER}",
            "--env",
            f"POSTGRES_PASSWORD={password}",
            "--env",
            f"POSTGRES_DB={_TEST_DB_NAME}",
            "--publish",
            "127.0.0.1::5432",
            image,
        ],
        capture_output=True,
        text=True,
    )
    if started.returncode != 0:
        raise RuntimeError(
            f"could not start the test database container:\n{started.stderr.strip()}"
        )
    try:
        port = _mapped_port(docker, container)
        _wait_until_ready(docker, container)
        print(f"==> Test database: ready on 127.0.0.1:{port}", flush=True)
        yield f"postgresql+psycopg://{_TEST_DB_USER}:{password}@127.0.0.1:{port}/{_TEST_DB_NAME}"
    finally:
        print(f"==> Test database: removing container {container}", flush=True)
        subprocess.run([docker, "rm", "--force", container], capture_output=True)


def _pg_env(url: str) -> dict[str, str]:
    """Environment for the PostgreSQL steps, mirroring the CI job env."""
    parsed = urlparse(url)
    env = {**os.environ, TEST_DATABASE_URL_ENV: url, "PYTHONPATH": "."}
    env["DATABASE_USERNAME"] = unquote(parsed.username or _TEST_DB_USER)
    env["DATABASE_PASSWORD"] = unquote(parsed.password or "")
    env["DATABASE_HOST"] = parsed.hostname or "127.0.0.1"
    env["DATABASE_PORT"] = str(parsed.port or 5432)
    env["DATABASE_NAME"] = (parsed.path or f"/{_TEST_DB_NAME}").lstrip("/")
    return env


def _run_step(
    name: str,
    command: str,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
) -> int:
    # Join backslash-continued lines first (CI blocks wrap long commands
    # that way), then run one logical line at a time, stopping at the
    # first failure so a failing line cannot be masked by a later one.
    joined = command.replace("\\\r\n", " ").replace("\\\n", " ")
    print(f"==> {name}", flush=True)
    for segment in [line.strip() for line in joined.splitlines() if line.strip()]:
        argv = shlex.split(segment)
        # Resolve through PATH explicitly: on Windows the npm-global pnpm
        # is a pnpm.CMD shim that bare CreateProcess cannot find by name,
        # while the resolved .CMD path launches fine. The displayed
        # command stays verbatim.
        resolved = shutil.which(argv[0])
        if resolved is not None:
            argv[0] = resolved
        print(f"$ {segment}  (cwd={cwd})", flush=True)
        result = subprocess.run(argv, cwd=cwd, env=env)
        if result.returncode != 0:
            print(f"FAILED ({result.returncode}): {name}", file=sys.stderr, flush=True)
            return result.returncode
    return 0


def main() -> int:
    if not os.environ.get(TEST_DATABASE_URL_ENV, "").strip() and not _docker_available():
        print(_NO_DATABASE_MESSAGE, file=sys.stderr, flush=True)
        return 1

    pg_env: dict[str, str] | None = None
    with ExitStack() as stack:
        for entry in COMMANDS:
            if len(entry) == 3:
                name, cwd, command = entry
                step_cwd = ROOT / cwd
            else:
                name, command = entry
                step_cwd = ROOT
            if name in _PG_STEPS:
                if pg_env is None:
                    try:
                        url = stack.enter_context(_postgres_database())
                    except RuntimeError as error:
                        print(f"FAILED: {error}", file=sys.stderr, flush=True)
                        return 1
                    pg_env = _pg_env(url)
                code = _run_step(name, command, cwd=step_cwd, env=pg_env)
            else:
                code = _run_step(name, command, cwd=step_cwd)
            if code != 0:
                return code
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
