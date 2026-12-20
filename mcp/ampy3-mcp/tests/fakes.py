"""Test doubles and helpers for the MCP suite (no network)."""

from __future__ import annotations

import asyncio
import inspect
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ampy3_client import Ampy3Client, OperationResult, RetryPolicy
from ampy3_client.testing import FakeTransport
from pydantic import SecretStr

from ampy3_mcp import runtime
from ampy3_mcp.server import Settings

TEST_URL = "https://ampy3.invalid"
#: Obvious fake token; never a real credential.
TEST_TOKEN = "amp_test_fake_token_not_a_secret"

__all__ = [
    "TEST_TOKEN",
    "TEST_URL",
    "RecordedCall",
    "RecordingClient",
    "call_tool",
    "list_tools",
    "make_client",
    "make_settings",
    "tool_names",
]


def make_settings(**overrides: Any) -> Settings:
    """Build Settings with test defaults."""
    values: dict[str, Any] = {
        "url": TEST_URL,
        "api_token": SecretStr(TEST_TOKEN),
        "timeout": 30.0,
        "read_only": False,
        "max_rows": 100,
    }
    values.update(overrides)
    return Settings(**values)


def make_client(*responses: Any) -> tuple[Ampy3Client, FakeTransport]:
    """A real client over a scripted fake transport (no retries, no sleeps)."""
    transport = FakeTransport(responses)
    client = Ampy3Client(
        TEST_URL,
        SecretStr(TEST_TOKEN),
        retry=RetryPolicy(max_attempts=1),
        transport=transport,
    )
    return client, transport


@dataclass(frozen=True)
class RecordedCall:
    """One call recorded by the recording client."""

    operation_id: str
    path_params: dict[str, Any] | None = None
    query: dict[str, Any] | None = None
    body: Any = None
    request_id: str | None = None


def _default_data(operation_id: str) -> dict[str, Any]:
    if operation_id == "audit.logs":
        return {"logs": [], "total": 0, "limit": 50, "offset": 0}
    if operation_id == "syncs.tracks":
        return {"tracks": [], "total_count": 0}
    return {"items": []}


@dataclass
class RecordingClient:
    """Records executed operations; returns scripted results or defaults."""

    outcomes: deque[Any] = field(default_factory=deque)
    calls: list[RecordedCall] = field(default_factory=list)

    def queue(self, *outcomes: Any) -> RecordingClient:
        self.outcomes.extend(outcomes)
        return self

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        request_id: str | None = None,
    ) -> OperationResult:
        self.calls.append(
            RecordedCall(
                operation_id=operation_id,
                path_params=dict(path_params) if path_params else None,
                query=dict(query) if query else None,
                body=body,
                request_id=request_id,
            )
        )
        if self.outcomes:
            outcome = self.outcomes.popleft()
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return OperationResult(
            operation_id=operation_id,
            status=200,
            data=_default_data(operation_id),
            headers={},
            request_id="req-test",
            attempts=1,
        )


def list_tools() -> list[Any]:
    """List the MCP tools on either supported SDK call style."""
    result = runtime.mcp.list_tools()
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    return list(result)


def tool_names() -> set[str]:
    """Names of every currently registered MCP tool."""
    return {tool.name for tool in list_tools()}


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> Any:
    """Invoke a registered MCP tool synchronously (tests only)."""
    return asyncio.run(runtime.mcp.call_tool(name, arguments or {}))
