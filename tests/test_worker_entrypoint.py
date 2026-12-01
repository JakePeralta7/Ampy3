"""Regression tests for the worker's configured-state detection."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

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


def test_worker_image_installs_psql_client():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "postgresql-client" in dockerfile


def test_worker_entrypoint_distinguishes_unavailable_from_unconfigured():
    script = (ROOT / "docker" / "worker-entrypoint.sh").read_text(encoding="utf-8")
    assert 'echo "unavailable"' in script
    assert 'client.exists("app:configured")' in script


def test_worker_entrypoint_does_not_duplicate_the_image_command():
    """`docker run <image>` passes CMD to the entrypoint as arguments.

    The entrypoint used to append them to its own celery invocation, producing
    ``celery -A app.worker.app worker celery -A app.worker.app worker``. Celery
    rejects the trailing ``-A`` ("No such option: -A") and the container exits
    2. A compose ``entrypoint:`` override clears CMD, which hid the bug.
    """
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    script = (ROOT / "docker" / "worker-entrypoint.sh").read_text(encoding="utf-8")

    assert 'CMD ["celery", "-A", "app.worker.app", "worker"]' in dockerfile
    # Exactly one celery invocation: the fallback inside start_worker. Every
    # exit path must pass the arguments it received to that helper instead of
    # appending them to its own command.
    assert script.count('exec celery -A app.worker.app worker "$@"') == 1
    assert script.count('start_worker "$@"') == 2
    assert 'if [ "${1:-}" = "celery" ]; then' in script


def test_api_persists_configured_flag_before_publishing():
    main_source = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
    service_source = (ROOT / "src" / "app" / "services" / "settings_service.py").read_text(
        encoding="utf-8"
    )
    assert 'await valkey.set("app:configured", "1")' in main_source
    assert 'await valkey.set("app:configured", "1")' in service_source
