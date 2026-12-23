"""Regression tests for the worker's configured-state detection."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_worker_entrypoint_is_valid_bash():
    if os.name == "nt":
        pytest.skip("Git Bash cannot accept Windows-style paths")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    script = ROOT / "docker" / "worker-entrypoint.sh"
    result = subprocess.run([bash, "-n", str(script)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_app_image_installs_psql_client():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "postgresql-client" in dockerfile


def test_dockerfile_has_a_single_runtime_target():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert " AS web" in dockerfile
    assert " AS worker" not in dockerfile
    assert dockerfile.count("ENTRYPOINT") == 1
    assert dockerfile.count("CMD ") == 0


def test_worker_entrypoint_distinguishes_unavailable_from_unconfigured():
    script = (ROOT / "docker" / "worker-entrypoint.sh").read_text(encoding="utf-8")
    assert 'echo "unavailable"' in script
    assert 'client.exists("app:configured")' in script


def test_worker_entrypoint_does_not_duplicate_the_compose_command():
    """The worker runs the single app image with an explicit compose command.

    Compose overrides the entrypoint and passes the Celery command as
    arguments. The entrypoint used to append them to its own celery
    invocation, producing ``celery -A app.worker.app worker celery -A
    app.worker.app worker``; Celery rejects the trailing ``-A`` ("No such
    option: -A") and the container exits 2. Every exit path must pass the
    arguments it received to the one start_worker helper instead.
    """
    script = (ROOT / "docker" / "worker-entrypoint.sh").read_text(encoding="utf-8")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    worker = compose["services"]["worker"]

    assert worker["entrypoint"] == ["/app/docker/worker-entrypoint.sh"]
    assert worker["command"] == ["celery", "-A", "app.worker.app", "worker"]
    # Exactly one celery invocation: the fallback inside start_worker. Every
    # exit path must pass the arguments it received to that helper instead of
    # appending them to its own command.
    assert script.count('exec celery -A app.worker.app worker "$@"') == 1
    assert script.count('start_worker "$@"') == 2
    assert 'if [ "${1:-}" = "celery" ]; then' in script


def _load_web_entrypoint(monkeypatch, username: str, password: str):
    """Import docker/entrypoint.py with the given DB credentials in env."""
    import importlib.util

    # Isolate from ambient DATABASE_HOST/PORT/NAME (CI sets localhost:5432):
    # default-behaviour assertions must not depend on the runner's env.
    for var in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATABASE_USERNAME", username)
    monkeypatch.setenv("DATABASE_PASSWORD", password)
    spec = importlib.util.spec_from_file_location(
        "ampy3_web_entrypoint", ROOT / "docker" / "entrypoint.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_entrypoint_url_quoting_round_trips_reserved_characters(monkeypatch):
    """Credentials with URL-reserved characters survive build -> parse.

    The entrypoint percent-encodes with ``quote`` (not ``quote_plus``) so a
    literal ``+`` stays a plus and reserved characters (@ : / ? # %) cannot
    be reparsed as URL structure.
    """
    username = "user+tag@example.com"
    password = "p@ss:w/rd?#%+ üñï"
    entrypoint = _load_web_entrypoint(monkeypatch, username, password)

    url = entrypoint.build_database_url()
    parsed_user, parsed_password, host, port, db = entrypoint.parse_database_url(url)

    assert parsed_user == username
    assert parsed_password == password
    assert (host, port, db) == ("postgres", 5432, "ampy3")
    # quote_plus would have turned the literal plus into %2B-safe confusion
    # the other way (space <-> +); assert the raw URL carries %2B, not +.
    assert "%2B" in url
    assert "p%40ss" in url


def test_entrypoint_url_round_trip_plain_credentials(monkeypatch):
    entrypoint = _load_web_entrypoint(monkeypatch, "ampy3", "s3cret")
    url = entrypoint.build_database_url()
    assert entrypoint.parse_database_url(url) == ("ampy3", "s3cret", "postgres", 5432, "ampy3")


def test_entrypoint_honours_database_host_port_name_env(monkeypatch):
    entrypoint = _load_web_entrypoint(monkeypatch, "ampy3", "s3cret")
    # build_database_url reads env at call time, so set after load (the
    # loader deliberately clears these vars to isolate default-behaviour
    # tests from ambient runner env).
    monkeypatch.setenv("DATABASE_HOST", "db.example.internal")
    monkeypatch.setenv("DATABASE_PORT", "6543")
    monkeypatch.setenv("DATABASE_NAME", "otherdb")
    url = entrypoint.build_database_url()
    assert entrypoint.parse_database_url(url) == (
        "ampy3",
        "s3cret",
        "db.example.internal",
        6543,
        "otherdb",
    )


def test_api_persists_configured_flag_before_publishing():
    main_source = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
    service_source = (ROOT / "src" / "app" / "services" / "settings_service.py").read_text(
        encoding="utf-8"
    )
    assert 'await valkey.set("app:configured", "1")' in main_source
    assert 'await valkey.set("app:configured", "1")' in service_source
