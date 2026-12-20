"""Read tools: every tool maps to its declared operation and shapes results."""

from __future__ import annotations

import pytest
from ampy3_client import OperationResult
from ampy3_client.testing import make_response

from ampy3_mcp import operations, runtime
from tests.fakes import RecordingClient, call_tool, make_client

READ_ARGS: dict[str, dict[str, object]] = {
    "get_version": {},
    "get_me": {},
    "list_playlists": {},
    "search_playlists": {"query": "chill"},
    "list_playlist_sources": {},
    "get_explore_home": {},
    "get_explore_charts": {},
    "list_explore_moods": {},
    "list_mood_playlists": {"mood_id": "mood-1"},
    "list_explore_providers": {},
    "search_explore": {"q": "jazz"},
    "get_sync_status": {"task_id": "task-1"},
    "list_unmatched_tracks": {},
    "get_sync_diff": {"sync_id": 1, "from_run": 2, "to_run": 3},
    "list_sync_history": {"sync_id": 1},
    "get_sync_open_url": {"sync_id": 1},
    "get_sync_pipeline": {"sync_id": 1},
    "list_sync_tracks": {"sync_id": 1},
    "list_schedules": {},
    "get_schedule": {"sync_id": 1},
    "list_match_rules": {},
    "get_match_rule": {"rule_id": 1},
    "list_match_rule_nodes": {},
    "get_match_rule_template": {},
    "list_targets": {},
    "list_configured_targets": {},
    "list_sources": {},
    "list_audit_logs": {},
}


def _inject(client: RecordingClient) -> None:
    runtime.set_client(client)  # type: ignore[arg-type]


@pytest.mark.parametrize("spec", operations.READ_TOOLS, ids=lambda spec: spec.name)
def test_read_tool_executes_its_declared_operation(spec: operations.ToolSpec) -> None:
    client = RecordingClient()
    _inject(client)
    result = call_tool(spec.name, READ_ARGS[spec.name])
    assert result.is_error is False
    assert [call.operation_id for call in client.calls] == [spec.operation_id]


def test_search_playlists_sends_the_query_parameter() -> None:
    client = RecordingClient()
    _inject(client)
    call_tool("search_playlists", {"query": "lofi", "target_id": "plex"})
    assert client.calls[-1].query == {"query": "lofi", "target_id": "plex"}


def test_get_sync_diff_sends_both_run_ids() -> None:
    client = RecordingClient()
    _inject(client)
    call_tool("get_sync_diff", {"sync_id": 7, "from_run": 2, "to_run": 5})
    assert client.calls[-1].path_params == {"sync_id": 7}
    assert client.calls[-1].query == {"from_run": 2, "to_run": 5}


def test_audit_logs_are_clamped_by_max_rows() -> None:
    runtime.set_max_rows(2)
    client = RecordingClient()
    _inject(client)
    call_tool("list_audit_logs", {"page": 2, "limit": 50})
    query = client.calls[-1].query
    assert query is not None
    assert query["offset"] == 2
    assert query["limit"] == 3  # display 2 + probe 1


def test_audit_logs_envelope_trims_the_probe_row() -> None:
    runtime.set_max_rows(2)
    client = RecordingClient().queue(
        OperationResult(
            operation_id="audit.logs",
            status=200,
            data={"logs": [{"id": 1}, {"id": 2}, {"id": 3}], "total": 10},
            headers={},
            request_id="req-42",
            attempts=1,
        )
    )
    _inject(client)
    result = call_tool("list_audit_logs", {"limit": 2})
    payload = result.structured_content
    assert payload is not None
    assert payload["items"] == [{"id": 1}, {"id": 2}]
    assert payload["returned_count"] == 2
    assert payload["has_more"] is True
    assert payload["next_page"] == 2
    assert payload["total_count"] == 10
    assert payload["query_id"] == "req-42"


def test_invalid_page_is_rejected_by_the_input_schema() -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    _inject(RecordingClient())
    with pytest.raises(ToolError, match="greater than or equal to 1"):
        call_tool("list_audit_logs", {"page": 0})


def test_real_client_end_to_end_version_and_me() -> None:
    client, transport = make_client(
        make_response(200, {"version": "0.1.35", "repository_url": "https://example.test"}),
        make_response(
            200,
            {"plex_user_id": "owner-1", "require_auth": True, "username": "owner"},
        ),
    )
    runtime.set_client(client)
    version = call_tool("get_version", {})
    me = call_tool("get_me", {})
    assert version.structured_content == {
        "version": "0.1.35",
        "repository_url": "https://example.test",
    }
    assert me.structured_content["username"] == "owner"
    paths = [request.url.split("https://ampy3.invalid")[1] for request in transport.requests]
    assert paths == ["/api/v1/system/version", "/api/auth/me"]
    assert all(
        request.headers["Authorization"].startswith("Bearer ") for request in transport.requests
    )
