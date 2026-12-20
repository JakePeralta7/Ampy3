"""Runtime behaviour: coded errors, redaction, correlation and gates."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from ampy3_client.testing import make_problem
from mcp.server.mcpserver.exceptions import ToolError

from ampy3_mcp import runtime, tools
from ampy3_mcp.runtime import Ampy3McpError
from tests.fakes import (
    TEST_TOKEN,
    TEST_URL,
    RecordingClient,
    make_client,
    make_settings,
    tool_names,
)


def _problem_error(status: int, *, detail: str = "demo message", code: str = "demo") -> Any:
    client, _transport = make_client(
        make_problem(status, code=code, detail=detail, request_id="req-demo")
    )
    runtime.set_client(client)

    @runtime.ampy3_errors
    def fails() -> None:
        client.execute("system.version")

    return fails


def test_error_carries_code_and_is_a_tool_error() -> None:
    error = Ampy3McpError("NOT_FOUND", "missing")
    assert isinstance(error, ToolError)
    assert error.code == "NOT_FOUND"
    assert error.message == "missing"
    assert str(error) == "NOT_FOUND: missing"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, "INVALID_INPUT"),
        (401, "AUTH_FAILED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (409, "CONFLICT"),
        (422, "INVALID_INPUT"),
        (429, "RATE_LIMITED"),
        (418, "HTTP_ERROR"),
        (500, "UPSTREAM_ERROR"),
        (503, "UPSTREAM_ERROR"),
    ],
)
def test_status_maps_to_a_code(status: int, expected: str) -> None:
    fails = _problem_error(status)
    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value.code == expected


def test_problem_detail_and_request_id_are_preserved() -> None:
    fails = _problem_error(404, detail="Workspace not found.", code="not_found")
    with pytest.raises(Ampy3McpError) as caught:
        fails()
    message = str(caught.value)
    assert "HTTP 404" in message
    assert "not_found" in message
    assert "Workspace not found." in message
    assert "req-demo" in message


def test_problem_field_errors_are_preserved() -> None:
    client, _transport = make_client(
        make_problem(
            422,
            code="validation_error",
            detail="Request validation failed.",
            errors=[{"field": "name", "code": "missing", "detail": "Field required"}],
        )
    )
    runtime.set_client(client)

    @runtime.ampy3_errors
    def fails() -> None:
        client.execute("system.version")

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value.code == "INVALID_INPUT"
    assert "Field required" in str(caught.value)


def test_transport_error_maps_to_upstream_error() -> None:
    client, _transport = make_client(httpx.ConnectError("connection refused"))
    runtime.set_client(client)

    @runtime.ampy3_errors
    def fails() -> None:
        client.execute("system.version")

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value.code == "UPSTREAM_ERROR"


def test_configured_token_never_reaches_the_message() -> None:
    client, _transport = make_client(
        make_problem(401, code="unauthorized", detail=f"bad token {TEST_TOKEN}")
    )
    runtime.set_client(client)
    runtime.set_api_token(TEST_TOKEN)

    @runtime.ampy3_errors
    def fails() -> None:
        client.execute("system.version")

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    message = str(caught.value)
    assert TEST_TOKEN not in message
    assert "[REDACTED]" in message


def test_value_error_is_wrapped() -> None:
    @runtime.ampy3_errors
    def fails() -> None:
        raise ValueError("bad limit")

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value.code == "INVALID_INPUT"
    assert "bad limit" in str(caught.value)


def test_unexpected_error_is_wrapped_without_leaking() -> None:
    @runtime.ampy3_errors
    def fails() -> None:
        raise RuntimeError("boom password=hunter2")

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value.code == "INTERNAL_ERROR"
    assert "hunter2" not in str(caught.value)


def test_anticipated_error_is_preserved() -> None:
    sentinel = Ampy3McpError("CONFIRMATION_REQUIRED", "nope")

    @runtime.ampy3_errors
    def fails() -> None:
        raise sentinel

    with pytest.raises(Ampy3McpError) as caught:
        fails()
    assert caught.value is sentinel


def test_require_confirm() -> None:
    runtime.require_confirm(True, "delete_schedule")
    with pytest.raises(Ampy3McpError) as caught:
        runtime.require_confirm(False, "delete_schedule")
    assert caught.value.code == "CONFIRMATION_REQUIRED"
    assert "confirm=true" in str(caught.value)
    assert "delete_schedule" in str(caught.value)


def test_correlation_id_is_set_during_call_and_reset_after() -> None:
    @runtime.ampy3_errors
    def current() -> str | None:
        return runtime.get_correlation_id()

    cid = current()
    assert cid is not None
    assert len(cid) == 12
    assert runtime.get_correlation_id() is None


def test_sensitive_arguments_are_redacted(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="ampy3_mcp.runtime")

    @runtime.ampy3_errors
    def tool(username: str, password: str, content: str, body: str, api_token: str) -> str:
        return "ok"

    assert tool("owner", "hunter2", "file contents", "rule body", "tok-9") == "ok"
    safe_args = next(record.safe_args for record in caplog.records if hasattr(record, "safe_args"))
    assert safe_args["username"] == "owner"
    assert safe_args["password"] == "[REDACTED]"
    assert safe_args["content"] == "[REDACTED]"
    assert safe_args["body"] == "[REDACTED]"
    assert safe_args["api_token"] == "[REDACTED]"
    assert "hunter2" not in str(safe_args)
    assert "tok-9" not in str(safe_args)


def test_bulk_arguments_are_summarized_without_stringifying(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="ampy3_mcp.runtime")

    class ExplodingDocument(dict):
        def __str__(self) -> str:
            raise AssertionError("the whole document must not be stringified")

    @runtime.ampy3_errors
    def tool(document: dict, user_map: dict, blob: bytes) -> str:
        return "ok"

    document = ExplodingDocument({"rules": [{"id": index} for index in range(1_000)]})
    assert tool(document, {"alice": "bob"}, b"--binary") == "ok"
    safe_args = next(record.safe_args for record in caplog.records if hasattr(record, "safe_args"))
    assert safe_args["document"] == "<ExplodingDocument len=1>"
    assert safe_args["user_map"] == "<dict len=1>"
    assert safe_args["blob"] == "<bytes len=8>"
    assert "alice" not in str(safe_args)


def test_correlation_filter_fills_missing_field() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "msg", (), None)
    assert runtime._CorrelationFilter().filter(record) is True
    assert record.correlation_id == "init"


def test_annotations() -> None:
    assert runtime.READ_ONLY.read_only_hint is True
    assert runtime.READ_ONLY.destructive_hint is False
    assert runtime.READ_ONLY.idempotent_hint is True

    assert runtime.WRITE_SAFE.read_only_hint is False
    assert runtime.WRITE_SAFE.destructive_hint is False

    assert runtime.WRITE_DESTRUCTIVE.read_only_hint is False
    assert runtime.WRITE_DESTRUCTIVE.destructive_hint is True


def test_server_metadata_and_instructions() -> None:
    assert runtime.mcp.name == "ampy3-mcp"
    assert runtime.mcp.title == "Ampy3"
    instructions = runtime.mcp.instructions or ""
    assert "AMPY3_READ_ONLY=false" in instructions
    assert "confirm=true" in instructions
    for field in ("items", "total_count", "returned_count", "has_more", "next_page"):
        assert field in instructions


def test_get_client_fails_closed() -> None:
    runtime.set_client(None)
    with pytest.raises(Ampy3McpError) as caught:
        runtime.get_client()
    assert caught.value.code == "CONFIG_ERROR"


def test_get_client_returns_the_guard() -> None:
    runtime.set_client(RecordingClient())  # type: ignore[arg-type]
    guarded = runtime.get_client()
    assert guarded.execute("system.version").status == 200


def test_read_tools_registered_at_import() -> None:
    # Write tools may have been registered by another test in this process, so
    # assert the read subset; the clean read-only set is pinned by a
    # subprocess test in test_guards.py.
    from ampy3_mcp import operations

    expected = {spec.name for spec in operations.READ_TOOLS}
    assert expected <= tool_names()


def test_register_writes_is_idempotent() -> None:
    runtime.set_read_only(False)
    tools.register_writes()
    assert tools.writes_registered() is True
    before = tool_names()
    tools.register_writes()
    assert tool_names() == before


def test_read_only_mode_skips_write_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    from ampy3_mcp import server

    called: list[bool] = []
    monkeypatch.setattr(tools, "register_writes", lambda: called.append(True))

    server.register_helpers(read_only=True)
    assert called == []
    assert runtime.is_read_only() is True

    server.register_helpers(read_only=False)
    assert called == [True]
    assert runtime.is_read_only() is False


def test_main_wires_read_only_and_runs_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    from ampy3_mcp import server

    calls: dict[str, object] = {}
    settings = make_settings(read_only=True, max_rows=25)
    monkeypatch.setattr(server, "load_settings", lambda: settings)
    monkeypatch.setattr(server, "create_client", lambda _: RecordingClient())
    monkeypatch.setattr(tools, "register_writes", lambda: calls.setdefault("writes", True))
    monkeypatch.setattr(runtime.mcp, "run", lambda **kwargs: calls.setdefault("run", kwargs))

    server.main()

    assert "writes" not in calls
    assert calls["run"] == {"transport": "stdio"}
    assert runtime.get_max_rows() == 25
    assert runtime.is_read_only() is True


def test_main_warns_when_write_tools_are_enabled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ampy3_mcp import server

    settings = make_settings(read_only=False)
    monkeypatch.setattr(server, "load_settings", lambda: settings)
    monkeypatch.setattr(server, "create_client", lambda _: RecordingClient())
    monkeypatch.setattr(tools, "register_writes", lambda: None)
    monkeypatch.setattr(runtime.mcp, "run", lambda **kwargs: None)

    with caplog.at_level(logging.WARNING, logger="ampy3_mcp.server"):
        server.main()

    assert any("token scope cannot be attested" in record.getMessage() for record in caplog.records)


def test_package_ships_the_py_typed_marker() -> None:
    import ampy3_mcp

    assert (Path(ampy3_mcp.__file__).parent / "py.typed").is_file()


def test_create_client_uses_the_configured_origin() -> None:
    from ampy3_mcp.server import create_client

    settings = make_settings(url=TEST_URL)
    client = create_client(settings)
    try:
        assert client.base_url == TEST_URL
        assert client.token_configured is True
    finally:
        client.close()
