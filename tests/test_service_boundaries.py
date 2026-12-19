"""Boundary tests for the service layer.

Covers the dispatcher port (services never import the worker task graph),
the injected bulk-operation limit for request-schema validation, and the
event-loop bridge.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from src.app.schemas.schedules import BulkDeleteInput


class _FakeDispatcher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def enqueue_sync(self, **kwargs):
        self.calls.append(("sync", kwargs))
        return SimpleNamespace(id="task-sync")

    def enqueue_prune(self):
        self.calls.append(("prune", {}))
        return SimpleNamespace(id="task-prune")

    def enqueue_match(self, **kwargs):
        self.calls.append(("match", kwargs))
        return SimpleNamespace(id="task-match")


def test_dispatcher_port_is_injectable():
    from src.app.services import dispatcher

    fake = _FakeDispatcher()
    dispatcher.set_task_dispatcher(fake)
    try:
        assert dispatcher.get_task_dispatcher() is fake
        task = dispatcher.get_task_dispatcher().enqueue_sync(
            playlist_url="https://example.test/playlist", target_ids=["Plex"]
        )
        assert task.id == "task-sync"
        assert fake.calls == [
            ("sync", {"playlist_url": "https://example.test/playlist", "target_ids": ["Plex"]})
        ]
    finally:
        dispatcher.reset_task_dispatcher()


def test_dispatcher_default_is_worker_owned():
    from src.app.services import dispatcher
    from src.app.worker.dispatcher import CeleryTaskDispatcher

    dispatcher.reset_task_dispatcher()
    try:
        assert isinstance(dispatcher.get_task_dispatcher(), CeleryTaskDispatcher)
    finally:
        dispatcher.reset_task_dispatcher()


def test_bulk_schema_without_api_scope_only_enforces_the_hard_ceiling():
    # No request context: the dynamic limit is absent, so ordinary lists pass.
    assert len(BulkDeleteInput(ids=[1, 2, 3]).ids) == 3


def test_bulk_limit_dependency_binds_before_body_validation():
    from src.app.api.deps import apply_bulk_limit, get_settings

    app = FastAPI()
    router = APIRouter(dependencies=[Depends(apply_bulk_limit)])

    @router.post("/bulk")
    def bulk(body: BulkDeleteInput) -> dict[str, int]:
        return {"n": len(body.ids)}

    app.include_router(router)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(max_bulk_operations=2)
    client = TestClient(app)

    assert client.post("/bulk", json={"ids": [1, 2]}).status_code == 200
    response = client.post("/bulk", json={"ids": [1, 2, 3]})
    assert response.status_code == 422
    assert "At most 2 schedule IDs" in response.text


async def test_event_loop_bridge_schedules_on_a_running_loop():
    from src.app.services.async_bridge import run_coroutine

    seen: list[str] = []

    async def work() -> str:
        seen.append("ran")
        return "done"

    task = run_coroutine(work())
    assert asyncio.isfuture(task) or isinstance(task, asyncio.Task)
    assert await task == "done"
    assert seen == ["ran"]
