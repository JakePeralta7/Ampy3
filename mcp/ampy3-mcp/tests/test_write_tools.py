"""Write tools: gated registration, annotations, confirmation and bodies."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from ampy3_mcp import operations, runtime, tools
from tests.fakes import RecordingClient, call_tool

WRITE_ARGS: dict[str, dict[str, object]] = {
    "trigger_sync": {"playlist_url": "https://music.example.test/playlist/1"},
    "match_track": {"sync_id": 1, "title": "Song"},
    "create_schedule": {
        "schedule_interval": "daily",
        "source": "youtube_music",
        "source_url": "https://music.example.test/playlist/1",
        "target_playlist_name": "Mix",
    },
    "update_schedule": {"sync_id": 1},
    "delete_schedule": {"sync_id": 1, "confirm": True},
    "bulk_delete_schedules": {"ids": [1, 2], "confirm": True},
    "bulk_sync_now": {"ids": [1]},
    "bulk_toggle_schedules": {"ids": [1], "is_active": False},
    "reload_scheduler": {},
    "sync_schedule_now": {"sync_id": 1},
    "create_match_rule": {"name": "rule", "yaml_content": "name: rule"},
    "update_match_rule": {"rule_id": 1},
    "delete_match_rule": {"rule_id": 1, "confirm": True},
    "reorder_match_rules": {"rule_ids": [2, 1]},
    "clone_match_rule": {"rule_id": 1},
    "test_match_rules": {"title": "Song"},
}


@pytest.fixture(autouse=True)
def writes_registered():
    runtime.set_read_only(False)
    tools.register_writes()


@pytest.mark.parametrize("spec", operations.WRITE_TOOLS, ids=lambda spec: spec.name)
def test_write_tool_executes_its_declared_operation(spec: operations.ToolSpec) -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    result = call_tool(spec.name, WRITE_ARGS[spec.name])
    assert result.is_error is False
    assert [call.operation_id for call in client.calls] == [spec.operation_id]


@pytest.mark.parametrize(
    "spec",
    [spec for spec in operations.WRITE_TOOLS if spec.confirm],
    ids=lambda spec: spec.name,
)
def test_destructive_tool_refuses_without_confirm(spec: operations.ToolSpec) -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    arguments = {key: value for key, value in WRITE_ARGS[spec.name].items() if key != "confirm"}
    with pytest.raises(ToolError, match="CONFIRMATION_REQUIRED"):
        call_tool(spec.name, arguments)
    assert client.calls == []


def test_read_only_blocks_write_tools_at_the_seam() -> None:
    runtime.set_read_only(True)
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    with pytest.raises(ToolError, match="READ_ONLY"):
        call_tool("reload_scheduler", {})
    assert client.calls == []


def test_trigger_sync_carries_the_idempotency_key() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    call_tool(
        "trigger_sync",
        {
            "playlist_url": "https://music.example.test/playlist/1",
            "execution_id": "exec-42",
            "target_id": "plex",
        },
    )
    body = client.calls[-1].body
    assert body.execution_id.root == "exec-42"
    assert body.playlist_url == "https://music.example.test/playlist/1"
    assert body.target_id == "plex"


def test_create_schedule_body_omits_unset_fields() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    call_tool(
        "create_schedule",
        {
            "schedule_interval": "weekly",
            "source": "youtube_music",
            "source_url": "https://music.example.test/playlist/1",
            "target_playlist_name": "Mix",
        },
    )
    dumped = client.calls[-1].body.model_dump(exclude_unset=True)
    assert dumped == {
        "schedule_interval": "weekly",
        "source": "youtube_music",
        "source_url": "https://music.example.test/playlist/1",
        "target_playlist_name": "Mix",
    }


def test_update_schedule_only_sends_provided_fields() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    call_tool("update_schedule", {"sync_id": 9, "is_active": False})
    assert client.calls[-1].path_params == {"sync_id": 9}
    assert client.calls[-1].body.model_dump(exclude_unset=True) == {"is_active": False}


def test_reorder_match_rules_sends_the_id_order() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    call_tool("reorder_match_rules", {"rule_ids": [3, 1, 2]})
    body = client.calls[-1].body
    assert [entry.id for entry in body.root] == [3, 1, 2]


def test_bulk_toggle_sends_ids_and_state() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    call_tool("bulk_toggle_schedules", {"ids": [4, 5], "is_active": True})
    body = client.calls[-1].body
    assert body.ids == [4, 5]
    assert body.is_active is True


def test_delete_schedule_returns_the_deleted_envelope() -> None:
    client = RecordingClient()
    runtime.set_client(client)  # type: ignore[arg-type]
    result = call_tool("delete_schedule", {"sync_id": 1, "confirm": True})
    assert result.structured_content == {"deleted": True, "status": 200}
