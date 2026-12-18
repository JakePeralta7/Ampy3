"""Opt-in live Dispatch integration smoke test.

Skipped unless ``DISPATCH_INTEGRATION=1`` and both ``DISPATCH_TEST_URL`` and
``DISPATCH_TEST_TOKEN`` are supplied by the operator. It creates a scratch
workspace/project/task in that Dispatch instance and removes everything it
created. No hostnames, tokens or secrets are committed here.

Run only against an operator-provided instance:

    DISPATCH_INTEGRATION=1 DISPATCH_TEST_URL=... DISPATCH_TEST_TOKEN=... \
      uv run --no-sync python -m pytest tests/test_dispatch_live.py -q

Optional opt-ins for a local test instance:
``DISPATCH_TEST_ALLOW_PRIVATE_NETWORK=1`` and
``DISPATCH_TEST_ALLOW_INSECURE_HTTP=1``.
"""

from __future__ import annotations

import os
import uuid
from contextlib import suppress
from typing import Any

import pytest
from dispatch_client import (
    DispatchClient,
    NotFoundError,
    Operation,
    Scope,
    default_registry,
)
from dispatch_client.models import (
    ProjectCreate,
    ProjectRead,
    TaskCreate,
    TaskPatch,
    WorkspaceCreate,
    WorkspaceRead,
)
from pydantic import SecretStr

_LIVE_ENABLED = (
    os.environ.get("DISPATCH_INTEGRATION") == "1"
    and bool(os.environ.get("DISPATCH_TEST_URL"))
    and bool(os.environ.get("DISPATCH_TEST_TOKEN"))
)

pytestmark = pytest.mark.skipif(
    not _LIVE_ENABLED,
    reason=(
        "live Dispatch test disabled: set DISPATCH_INTEGRATION=1, "
        "DISPATCH_TEST_URL and DISPATCH_TEST_TOKEN to run it"
    ),
)


def _live_client() -> DispatchClient:
    base_url = os.environ["DISPATCH_TEST_URL"]
    token = os.environ["DISPATCH_TEST_TOKEN"]
    registry = default_registry().extend(
        [
            Operation(
                id="workspaces.create",
                method="POST",
                path="/workspaces",
                resource="workspaces",
                required_scope=Scope.WRITE,
                request_model=WorkspaceCreate,
                response_model=WorkspaceRead,
                summary="Create a scratch workspace for the live test.",
            ),
            Operation(
                id="workspaces.delete",
                method="DELETE",
                path="/workspaces/{workspace_id}",
                resource="workspaces",
                required_scope=Scope.WRITE,
                request_model=None,
                response_model=None,
                retry_safe=True,
                retry_reason="DELETE is idempotent by contract",
                path_params=("workspace_id",),
                summary="Delete the scratch workspace.",
            ),
            Operation(
                id="projects.create",
                method="POST",
                path="/workspaces/{workspace_id}/projects",
                resource="projects",
                required_scope=Scope.WRITE,
                request_model=ProjectCreate,
                response_model=ProjectRead,
                path_params=("workspace_id",),
                summary="Create a scratch project for the live test.",
            ),
            Operation(
                id="projects.delete",
                method="DELETE",
                path="/projects/{project_id}",
                resource="projects",
                required_scope=Scope.WRITE,
                request_model=None,
                response_model=None,
                retry_safe=True,
                retry_reason="DELETE is idempotent by contract",
                path_params=("project_id",),
                summary="Delete the scratch project.",
            ),
        ]
    )
    return DispatchClient(
        base_url,
        SecretStr(token),
        registry=registry,
        allow_private_network=os.environ.get("DISPATCH_TEST_ALLOW_PRIVATE_NETWORK") == "1",
        allow_insecure_http=os.environ.get("DISPATCH_TEST_ALLOW_INSECURE_HTTP") == "1",
    )


def _cleanup(client: DispatchClient, **ids: Any) -> None:
    task_id = ids.get("task_id")
    if task_id is not None:
        with suppress(NotFoundError):
            client.tasks.delete(task_id)
    project_id = ids.get("project_id")
    if project_id is not None:
        with suppress(NotFoundError):
            client.execute("projects.delete", path_params={"project_id": project_id})
    workspace_id = ids.get("workspace_id")
    if workspace_id is not None:
        with suppress(NotFoundError):
            client.execute("workspaces.delete", path_params={"workspace_id": workspace_id})


def test_live_dispatch_scratch_workspace_project_and_task_round_trip() -> None:
    """Create a scratch workspace/project/task via dispatch-client and clean up."""
    suffix = uuid.uuid4().hex[:8]
    client = _live_client()
    created: dict[str, int] = {}
    try:
        workspace = client.execute(
            "workspaces.create",
            body=WorkspaceCreate(name=f"Ampy3 live test {suffix}"),
        ).data
        assert workspace is not None
        created["workspace_id"] = int(workspace.id)

        project = client.execute(
            "projects.create",
            path_params={"workspace_id": created["workspace_id"]},
            body=ProjectCreate(
                name=f"Ampy3 live test {suffix}",
                key_prefix=f"AL{suffix[:4]}".upper(),
            ),
        ).data
        assert project is not None
        created["project_id"] = int(project.id)

        me = client.auth.me().data
        assert me is not None and me.id

        statuses = client.statuses.list(created["project_id"]).data
        assert statuses is not None

        task = client.tasks.create(
            created["project_id"],
            TaskCreate(title=f"Ampy3 scratch task {suffix}"),
        ).data
        assert task is not None
        created["task_id"] = int(task.id)

        fetched = client.tasks.get(created["task_id"]).data
        assert fetched is not None
        assert int(fetched.id) == created["task_id"]
        assert fetched.title == f"Ampy3 scratch task {suffix}"

        listed = client.tasks.list(created["project_id"]).data
        assert listed is not None
        assert any(int(item.id) == created["task_id"] for item in listed.items)

        updated = client.tasks.update(
            created["task_id"],
            TaskPatch(
                version=fetched.version,
                title=f"Ampy3 scratch task updated {suffix}",
            ),
        ).data
        assert updated is not None
        assert updated.title == f"Ampy3 scratch task updated {suffix}"
    finally:
        _cleanup(client, **created)
        client.close()
