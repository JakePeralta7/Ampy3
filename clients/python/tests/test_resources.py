"""Typed resource facades are thin, correctly tagged wrappers over execute()."""

from __future__ import annotations

from typing import Any

from ampy3_client.models import ReorderInput, SyncTriggerRequest
from ampy3_client.operations import default_registry
from ampy3_client.resources import Resources, typed_operation_ids


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, operation_id: str, **kwargs: Any) -> str:
        self.calls.append((operation_id, kwargs))
        return f"result:{operation_id}"


def _resources() -> tuple[Resources[str], Recorder]:
    recorder = Recorder()
    return Resources(recorder), recorder


def test_every_registered_operation_has_a_typed_method() -> None:
    assert typed_operation_ids() == frozenset(default_registry().ids())
    assert len(typed_operation_ids()) == 44


def test_all_resource_facades_are_exposed() -> None:
    resources, _ = _resources()
    for name in (
        "auth",
        "audit",
        "explore",
        "match_rules",
        "playlists",
        "schedules",
        "sources",
        "syncs",
        "system",
        "targets",
    ):
        assert hasattr(resources, name)


def test_no_argument_operation() -> None:
    resources, recorder = _resources()
    assert resources.targets.configured() == "result:targets.configured"
    assert recorder.calls == [("targets.configured", {})]


def test_query_parameters_are_forwarded() -> None:
    resources, recorder = _resources()
    resources.audit.logs(limit=5, offset=10, event_type="api_token.created")
    assert recorder.calls[-1] == (
        "audit.logs",
        {"query": {"limit": 5, "offset": 10, "event_type": "api_token.created"}},
    )


def test_path_and_query_parameters() -> None:
    resources, recorder = _resources()
    resources.explore.mood_playlists("mood-1", provider="youtube_music", refresh=True)
    assert recorder.calls[-1] == (
        "explore.mood_playlists",
        {
            "path_params": {"mood_id": "mood-1"},
            "query": {"provider": "youtube_music", "refresh": True},
        },
    )


def test_root_model_body_is_wrapped() -> None:
    resources, recorder = _resources()
    resources.match_rules.reorder([ReorderInput(id=2), ReorderInput(id=1)])
    operation_id, kwargs = recorder.calls[-1]
    assert operation_id == "match_rules.reorder"
    body = kwargs["body"]
    assert body.model_dump() == [{"id": 2}, {"id": 1}]


def test_body_and_path_are_forwarded() -> None:
    resources, recorder = _resources()
    body = SyncTriggerRequest(playlist_url="https://music.example.test/playlist/1")
    resources.syncs.trigger(body)
    assert recorder.calls[-1] == ("syncs.trigger", {"body": body})

    resources.schedules.delete(7)
    assert recorder.calls[-1] == ("schedules.delete", {"path_params": {"sync_id": 7}})


async def test_async_resources_return_awaitables() -> None:
    calls: list[str] = []

    async def execute(operation_id: str, **kwargs: Any) -> str:
        calls.append(operation_id)
        return f"async:{operation_id}"

    resources: Resources[Any] = Resources(execute)
    assert await resources.system.version() == "async:system.version"
    assert calls == ["system.version"]
