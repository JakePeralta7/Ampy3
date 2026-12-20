"""Opt-in live integration tests against a running Ampy3 instance.

This suite never silently skips: without the environment below pytest reports an
explicit skip reason. It is not part of the default CI run.

    AMPY3_INTEGRATION=1 AMPY3_TEST_URL=https://... AMPY3_TEST_TOKEN=amp_... \
        uv run pytest -q -m integration

The write round-trip additionally requires AMPY3_READ_ONLY=false (and a token
with write scope); mutating round-trips are intentionally not automated here.
"""

from __future__ import annotations

import os

import pytest
from ampy3_client import Ampy3Client
from ampy3_client.retry import RetryPolicy
from pydantic import SecretStr

from ampy3_mcp import runtime, tools

_INTEGRATION = os.environ.get("AMPY3_INTEGRATION") == "1"
_URL = os.environ.get("AMPY3_TEST_URL", "").strip()
_TOKEN = os.environ.get("AMPY3_TEST_TOKEN", "").strip()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (_INTEGRATION and _URL and _TOKEN),
        reason=(
            "live integration suite: set AMPY3_INTEGRATION=1, AMPY3_TEST_URL and AMPY3_TEST_TOKEN"
        ),
    ),
]


def _read_only() -> bool:
    return os.environ.get("AMPY3_READ_ONLY", "true").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


@pytest.fixture(scope="module")
def live_client():
    client = Ampy3Client(_URL, SecretStr(_TOKEN), retry=RetryPolicy(max_attempts=1))
    runtime.set_client(client)
    runtime.set_read_only(_read_only())
    if not runtime.is_read_only():
        tools.register_writes()
    yield client
    client.close()
    runtime.set_client(None)


def _call(name: str, arguments: dict | None = None):
    from tests.fakes import call_tool

    return call_tool(name, arguments or {})


def test_version_and_whoami(live_client) -> None:
    version = _call("get_version")
    me = _call("get_me")
    assert version.is_error is False
    assert me.is_error is False


def test_read_surface(live_client) -> None:
    assert _call("list_sources").is_error is False
    assert _call("list_targets").is_error is False
    assert _call("list_playlists").is_error is False
    assert _call("list_schedules").is_error is False
    assert _call("list_match_rules").is_error is False
    assert _call("list_audit_logs", {"limit": 5}).is_error is False


def test_write_round_trip_needs_an_explicit_opt_in(live_client) -> None:
    if runtime.is_read_only():
        pytest.skip("write round-trip needs AMPY3_READ_ONLY=false explicitly")
    assert _call("reload_scheduler").is_error is False
