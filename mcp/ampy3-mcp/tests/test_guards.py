"""Read-only enforcement at registration and at the client seam."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from ampy3_mcp import operations, runtime, tools
from tests.fakes import RecordingClient


def _guard(client: RecordingClient):
    runtime.set_client(client)  # type: ignore[arg-type]
    return runtime.get_client()


def test_get_is_allowed_in_read_only() -> None:
    runtime.set_read_only(True)
    client = RecordingClient()
    result = _guard(client).execute("system.version")
    assert result.status == 200
    assert [call.operation_id for call in client.calls] == ["system.version"]


@pytest.mark.parametrize("operation_id", sorted(operations.write_operation_ids()))
def test_every_write_operation_is_refused_in_read_only(operation_id: str) -> None:
    runtime.set_read_only(True)
    client = RecordingClient()
    with pytest.raises(runtime.Ampy3McpError) as caught:
        _guard(client).execute(operation_id)
    assert caught.value.code == "READ_ONLY"
    assert client.calls == []


def test_write_is_allowed_when_read_only_is_false() -> None:
    runtime.set_read_only(False)
    client = RecordingClient()
    result = _guard(client).execute("schedules.reload_scheduler")
    assert result.status == 200
    assert [call.operation_id for call in client.calls] == ["schedules.reload_scheduler"]


def test_direct_write_helper_is_blocked_by_the_client_seam() -> None:
    from ampy3_mcp.tools.schedules import do_reload_scheduler

    runtime.set_read_only(True)
    client = RecordingClient()
    with pytest.raises(runtime.Ampy3McpError) as caught:
        do_reload_scheduler(_guard(client))
    assert caught.value.code == "READ_ONLY"
    assert client.calls == []


def test_unknown_operation_fails_closed() -> None:
    runtime.set_read_only(False)
    with pytest.raises(runtime.Ampy3McpError) as caught:
        _guard(RecordingClient()).execute("no.such.operation")
    assert caught.value.code == "CONFIG_ERROR"


def test_register_writes_refuses_read_only_and_registers_nothing() -> None:
    # A fresh interpreter is required: write registration is process-global
    # and another test in this process may already have registered writes.
    script = """
import asyncio, json, inspect
from ampy3_mcp import operations, runtime, tools

runtime.set_read_only(True)
outcome = {}
try:
    tools.register_writes()
except runtime.Ampy3McpError as exc:
    outcome["code"] = exc.code
registered = runtime.mcp.list_tools()
if inspect.isawaitable(registered):
    registered = asyncio.run(registered)
names = {tool.name for tool in registered}
write_names = {spec.name for spec in operations.WRITE_TOOLS}
outcome["total"] = len(names)
outcome["write_tools"] = sorted(names & write_names)
print(json.dumps(outcome))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    outcome = json.loads(completed.stdout.strip().splitlines()[-1])
    assert outcome["code"] == "READ_ONLY"
    assert outcome["write_tools"] == []
    assert outcome["total"] == 28


def test_register_writes_after_explicit_opt_in() -> None:
    runtime.set_read_only(False)
    tools.register_writes()
    assert tools.writes_registered() is True


def test_read_only_flag_is_dynamic_for_the_guard() -> None:
    client = RecordingClient()
    guard = _guard(client)
    runtime.set_read_only(False)
    guard.execute("schedules.reload_scheduler")
    runtime.set_read_only(True)
    with pytest.raises(runtime.Ampy3McpError):
        guard.execute("schedules.reload_scheduler")
    assert len(client.calls) == 1
