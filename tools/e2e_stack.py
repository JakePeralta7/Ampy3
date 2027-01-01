"""Start the real Ampy3 stack for the critical-journey Playwright suite.

Launched by ``web/playwright.critical.config.ts`` as its Playwright webServer
command. It builds the production SPA, provisions an isolated scratch
PostgreSQL database, a throwaway Valkey when no loopback broker URL is
provided, boots the FastAPI app (which serves the built SPA and API on one
origin) with a fresh schema, waits for the per-boot setup token and writes it
into the gitignored ``web/.e2e-state`` directory for the spec.

Failures are explicit: missing database configuration, a scratch database name
that is not clearly disposable, a non-loopback broker URL, or missing
Docker/pnpm dependencies abort with instructions instead of silently mocking or
skipping the journey.
"""

from __future__ import annotations

import http.client
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

import yaml
from quoin_devtools.testing import ensure_destructive_database_name, quote_identifier
from quoin_devtools.verify import docker_available, docker_command

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
STATE_DIR = WEB_DIR / ".e2e-state"
COMPOSE_PATH = ROOT / "compose.yaml"
SETUP_TOKEN_PATTERN = re.compile(r"Ampy3 setup token for this boot: ([A-Za-z0-9_-]+)")
DEFAULT_DATABASE_NAME = "ampy3_e2e_test"
DEFAULT_PORT = 44175
_DESTRUCTIVE_OVERRIDE_ENV = "AMPY3_TEST_ALLOW_DESTRUCTIVE"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class DatabaseConfig:
    """PostgreSQL connection coordinates (excluding the scratch database name)."""

    username: str
    password: str
    host: str
    port: int


def resolve_database_config(environ: Mapping[str, str] | None = None) -> DatabaseConfig:
    """Resolve DATABASE_* with an AMPY3_TEST_DATABASE_URL fallback."""
    env = os.environ if environ is None else environ
    url = env.get("AMPY3_TEST_DATABASE_URL", "").strip()
    username = env.get("DATABASE_USERNAME", "")
    password = env.get("DATABASE_PASSWORD", "")
    host = env.get("DATABASE_HOST", "")
    port = env.get("DATABASE_PORT", "")
    if url:
        parsed = urlparse(url)
        username = username or unquote(parsed.username or "")
        password = password if "DATABASE_PASSWORD" in env else unquote(parsed.password or "")
        host = host or (parsed.hostname or "")
        if not port and parsed.port:
            port = str(parsed.port)
    if not username:
        raise RuntimeError(
            "Critical-journey E2E needs PostgreSQL: set DATABASE_USERNAME and "
            "DATABASE_PASSWORD (or AMPY3_TEST_DATABASE_URL)."
        )
    host = host or "127.0.0.1"
    port_text = port or "5432"
    try:
        port_number = int(port_text)
    except ValueError as error:
        raise RuntimeError("DATABASE_PORT must be an integer") from error
    return DatabaseConfig(
        username=username,
        password=password,
        host=host,
        port=port_number,
    )


def resolve_database_name(environ: Mapping[str, str] | None = None) -> str:
    """Resolve and guard the disposable scratch database name."""
    env = os.environ if environ is None else environ
    name = env.get("AMPY3_E2E_DATABASE_NAME", DEFAULT_DATABASE_NAME).strip()
    name = name or DEFAULT_DATABASE_NAME
    ensure_destructive_database_name(
        name,
        override_env=_DESTRUCTIVE_OVERRIDE_ENV,
        marker="_test",
        match="contains",
        error_context="the critical-journey E2E stack drops and recreates its scratch database",
    )
    return name


def validate_loopback_broker_url(url: str) -> str:
    """Only accept an explicitly configured loopback test broker."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"redis", "valkey"}:
        raise RuntimeError("AMPY3_E2E_VALKEY_URL must use redis:// or valkey://")
    if (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS:
        raise RuntimeError(
            "Critical-journey E2E refuses a non-loopback Valkey/Redis URL; "
            "use a throwaway local service."
        )
    return url.strip()


def read_valkey_image(compose_path: Path = COMPOSE_PATH) -> str:
    """Read the digest-pinned Valkey image shared with compose.yaml."""
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    try:
        image = compose["services"]["valkey"]["image"]
    except (KeyError, TypeError) as error:
        raise RuntimeError(f"{compose_path} has no valkey service image") from error
    if not isinstance(image, str) or not re.fullmatch(
        r"valkey/valkey:[^\s@]+@sha256:[0-9a-f]{64}", image
    ):
        raise RuntimeError("compose.yaml valkey image must be digest-pinned")
    return image


def read_setup_token(log_path: Path) -> str | None:
    """Extract the latest per-boot setup token from the backend log."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    matches = SETUP_TOKEN_PATTERN.findall(text)
    return matches[-1] if matches else None


def write_setup_token(token_path: Path, token: str) -> None:
    """Write the setup token atomically for the Playwright spec."""
    token_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = token_path.with_name(f".{token_path.name}.{os.getpid()}.tmp")
    temporary.write_text(token, encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(token_path)


def _port_from_env(environ: Mapping[str, str], key: str, default: int) -> int:
    raw = environ.get(key, "").strip()
    if not raw:
        return default
    try:
        port = int(raw)
    except ValueError as error:
        raise RuntimeError(f"{key} must be an integer") from error
    if not 1 <= port <= 65535:
        raise RuntimeError(f"{key} must be between 1 and 65535")
    return port


def _prepare_database(config: DatabaseConfig, name: str) -> None:
    import psycopg

    try:
        with (
            psycopg.connect(
                host=config.host,
                port=config.port,
                user=config.username,
                password=config.password,
                dbname="postgres",
                autocommit=True,
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            cursor.execute(f"DROP DATABASE IF EXISTS {quote_identifier(name)}")
            cursor.execute(f"CREATE DATABASE {quote_identifier(name)}")
    except Exception as error:
        raise RuntimeError(
            f"Could not create scratch database {name!r} on "
            f"{config.host}:{config.port}: {type(error).__name__}"
        ) from error


def _valkey_ping(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.sendall(b"PING\r\n")
            return b"PONG" in connection.recv(64)
    except OSError:
        return False


def _wait_for_valkey(host: str, port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _valkey_ping(host, port):
            return
        time.sleep(0.2)
    raise RuntimeError("Throwaway Valkey container did not become ready")


@contextmanager
def provision_valkey(environ: Mapping[str, str] | None = None) -> Iterator[str]:
    """Yield a loopback Valkey/Redis URL, provisioning a throwaway container if needed."""
    env = os.environ if environ is None else environ
    explicit = env.get("AMPY3_E2E_VALKEY_URL", "").strip()
    if explicit:
        yield validate_loopback_broker_url(explicit)
        return

    docker = docker_command()
    if docker is None or not docker_available(docker):
        raise RuntimeError(
            "Critical-journey E2E needs Valkey: set AMPY3_E2E_VALKEY_URL to a "
            "loopback test broker, or make Docker available so a throwaway "
            "Valkey container can be started automatically."
        )

    image = read_valkey_image()
    container = f"ampy3-e2e-valkey-{os.getpid()}-{secrets.token_hex(4)}"
    run = subprocess.run(
        [
            docker,
            "run",
            "-d",
            "--rm",
            "--name",
            container,
            "-p",
            "127.0.0.1::6379",
            image,
            "valkey-server",
            "--save",
            "",
            "--appendonly",
            "no",
            "--loglevel",
            "warning",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if run.returncode != 0:
        raise RuntimeError(f"Could not start throwaway Valkey container: {run.stderr.strip()}")
    try:
        mapping = subprocess.run(
            [docker, "port", container, "6379/tcp"],
            capture_output=True,
            text=True,
            check=False,
        )
        lines = [line.strip() for line in mapping.stdout.splitlines() if line.strip()]
        if mapping.returncode != 0 or not lines:
            raise RuntimeError("Could not determine the throwaway Valkey port")
        _host, _, port_text = lines[0].rpartition(":")
        if not port_text.isdigit():
            raise RuntimeError("Could not determine the throwaway Valkey port")
        port = int(port_text)
        _wait_for_valkey("127.0.0.1", port)
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        subprocess.run(
            [docker, "rm", "-f", container],
            capture_output=True,
            text=True,
            check=False,
        )


def _http_status(host: str, port: int, path: str) -> int | None:
    connection = http.client.HTTPConnection(host, port, timeout=1.0)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status
    except OSError:
        return None
    finally:
        connection.close()


def _wait_for_backend(
    process: subprocess.Popen[bytes],
    host: str,
    port: int,
    log_path: Path,
    timeout: float = 120.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"Ampy3 backend exited early with code {process.returncode}; see {log_path}"
            )
        if _http_status(host, port, "/health/ready") == 200:
            return
        time.sleep(0.25)
    raise RuntimeError(f"Ampy3 backend did not become ready; see {log_path}")


def _wait_for_setup_token(
    process: subprocess.Popen[bytes],
    log_path: Path,
    timeout: float = 30.0,
) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"Ampy3 backend exited early with code {process.returncode}; see {log_path}"
            )
        token = read_setup_token(log_path)
        if token:
            return token
        time.sleep(0.2)
    raise RuntimeError(f"Ampy3 setup token was not logged; see {log_path}")


def _find_pnpm() -> str:
    pnpm = shutil.which("pnpm") or shutil.which("pnpm.cmd")
    if pnpm is None:
        raise RuntimeError(
            "Critical-journey E2E needs pnpm on PATH (install locked web dependencies first)."
        )
    return pnpm


def _pythonpath(environ: Mapping[str, str]) -> str:
    existing = environ.get("PYTHONPATH", "")
    return f"{ROOT}{os.pathsep}{existing}" if existing else str(ROOT)


def _backend_env(
    environ: Mapping[str, str],
    config: DatabaseConfig,
    database_name: str,
    broker_url: str,
) -> dict[str, str]:
    return {
        **environ,
        "APP_ENV": "development",
        "PYTHONPATH": _pythonpath(environ),
        "PYTHONUNBUFFERED": "1",
        "DATABASE_HOST": config.host,
        "DATABASE_PORT": str(config.port),
        "DATABASE_NAME": database_name,
        "DATABASE_USERNAME": config.username,
        "DATABASE_PASSWORD": config.password,
        "CELERY_BROKER_URL": broker_url,
        "CELERY_RESULT_BACKEND": broker_url,
    }


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except ProcessLookupError, subprocess.TimeoutExpired:
        if process.poll() is None:
            try:
                if os.name == "nt":
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)


def _build_web(pnpm: str, environ: Mapping[str, str], state_dir: Path) -> None:
    """Build the production SPA served by the FastAPI app on the same origin."""
    log_path = state_dir / "web-build.log"
    with log_path.open("wb") as output:
        result = subprocess.run(
            [pnpm, "run", "build"],
            cwd=WEB_DIR,
            env=dict(environ),
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if result.returncode != 0:
        raise RuntimeError(
            f"web production build failed with code {result.returncode}; see {log_path}"
        )


def run_stack(environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    try:
        config = resolve_database_config(env)
        database_name = resolve_database_name(env)
        port = _port_from_env(env, "AMPY3_E2E_WEB_PORT", DEFAULT_PORT)
        token_path = Path(
            env.get("AMPY3_E2E_SETUP_TOKEN_FILE", str(STATE_DIR / "setup-token"))
        ).expanduser()
        state_dir = token_path.parent
        state_dir.mkdir(parents=True, exist_ok=True)
        token_path.unlink(missing_ok=True)

        pnpm = _find_pnpm()
        _build_web(pnpm, env, state_dir)
        _prepare_database(config, database_name)
        with provision_valkey(env) as broker_url:
            backend_log = state_dir / "backend.log"
            stop_event = threading.Event()
            processes: list[subprocess.Popen[bytes]] = []
            previous_handlers: dict[int, object] = {}

            def request_stop(_signum: int, _frame: object) -> None:
                stop_event.set()

            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.signal(signum, request_stop)
            try:
                with backend_log.open("wb") as backend_output:
                    backend = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "uvicorn",
                            "app.main:app",
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(port),
                        ],
                        cwd=ROOT,
                        env=_backend_env(env, config, database_name, broker_url),
                        stdout=backend_output,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name != "nt",
                    )
                processes.append(backend)
                _wait_for_backend(backend, "127.0.0.1", port, backend_log)
                token = _wait_for_setup_token(backend, backend_log)
                write_setup_token(token_path, token)
                print(
                    f"Ampy3 critical-journey stack ready: http://127.0.0.1:{port}",
                    flush=True,
                )
                while not stop_event.wait(0.5):
                    code = backend.poll()
                    if code is not None:
                        raise RuntimeError(
                            f"backend exited early with code {code}; see {state_dir}"
                        )
                return 0
            finally:
                for process in reversed(processes):
                    _terminate(process)
                token_path.unlink(missing_ok=True)
                for signum, handler in previous_handlers.items():
                    signal.signal(signum, handler)
    except RuntimeError as error:
        print(f"e2e stack failed: {error}", file=sys.stderr, flush=True)
        return 1


def main() -> int:
    return run_stack()


if __name__ == "__main__":
    raise SystemExit(main())
