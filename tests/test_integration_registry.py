"""Integration framework: registry, Dispatch adapter metadata and config rules."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from dispatch_client import AsyncDispatchClient, ConfigurationError, RawResponse
from pydantic import SecretStr, ValidationError

from src.app.core.integrations import (
    BaseIntegration,
    Capability,
    IntegrationRegistry,
    register_integration,
)
from src.app.core.integrations.dispatch import client_factory
from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
from src.app.core.integrations.dispatch.integration import DispatchIntegration
from src.app.services import crypto

REPO_ROOT = Path(__file__).resolve().parents[1]
INTEGRATIONS_DIR = REPO_ROOT / "src" / "app" / "core" / "integrations"
# Public IP literal keeps fake-transport tests offline under the URL guard.
BASE_URL = "https://93.184.216.34"


@pytest.fixture
def registry_snapshot() -> Iterator[None]:
    """Restore the registry after a test registers a throwaway adapter."""
    snapshot = dict(IntegrationRegistry.items())
    yield
    IntegrationRegistry.clear()
    for key, adapter in snapshot.items():
        IntegrationRegistry.register(key, adapter)


# ── Registry ────────────────────────────────────────────────────


def test_dispatch_is_registered_with_metadata() -> None:
    assert IntegrationRegistry.ids() == ["dispatch"]
    assert IntegrationRegistry.get("dispatch") is DispatchIntegration
    assert DispatchIntegration.integration_id == "dispatch"
    assert DispatchIntegration.display_name == "Dispatch"
    assert DispatchIntegration.sensitive_keys == frozenset({"token"})
    assert DispatchIntegration.capabilities == frozenset(
        {
            Capability.TEST_CONNECTION,
            Capability.RECONCILE_AFTER_SYNC,
            Capability.MANUAL_PUSH,
            Capability.TRACK_TASKS,
        }
    )
    assert [capability.value for capability in Capability] == [
        "test_connection",
        "reconcile_after_sync",
        "manual_push",
        "track_tasks",
    ]


def test_register_integration_binds_id(registry_snapshot: None) -> None:
    class FakeIntegration(BaseIntegration):
        display_name = "Fake"
        config_model = DispatchConnectionConfig

        @classmethod
        async def test_connection(cls, draft):  # noqa: ANN001, ANN206
            return {"ok": True}

    registered = register_integration("fake")(FakeIntegration)

    assert registered is FakeIntegration
    assert FakeIntegration.integration_id == "fake"
    assert IntegrationRegistry.get("fake") is FakeIntegration


def test_register_integration_rejects_contradicting_id(registry_snapshot: None) -> None:
    class Contradiction(BaseIntegration):
        integration_id = "declared"
        display_name = "Contradiction"
        config_model = DispatchConnectionConfig

        @classmethod
        async def test_connection(cls, draft):  # noqa: ANN001, ANN206
            return {"ok": True}

    with pytest.raises(ValueError, match="does not match registration key"):
        register_integration("other")(Contradiction)


def test_unknown_integration_error_lists_available() -> None:
    with pytest.raises(KeyError, match="Unknown integration 'nope'. Available: dispatch"):
        IntegrationRegistry.get("nope")


# ── Import discipline ─────────────────────────────────────────


def _module_scope_imports(path: Path) -> list[str]:
    """Module names imported at runtime module scope.

    Imports inside functions/methods (the lazy-import discipline) and inside
    ``if TYPE_CHECKING:`` blocks are deliberately not counted.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: list[str] = []

    def visit(nodes: list[ast.stmt]) -> None:
        for node in nodes:
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Name)
                and node.test.id == "TYPE_CHECKING"
            ):
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
            elif isinstance(node, ast.If):
                visit(node.body)
                visit(node.orelse)
            elif isinstance(node, ast.Try):
                visit(node.body)
                for handler in node.handlers:
                    visit(handler.body)
                visit(node.orelse)
                visit(node.finalbody)

    visit(tree.body)
    return imports


def test_base_and_registry_import_only_framework_layers() -> None:
    allowed = {"__future__", "abc", "collections.abc", "enum", "typing", "pydantic"}
    base_imports = _module_scope_imports(INTEGRATIONS_DIR / "base.py")
    registry_imports = _module_scope_imports(INTEGRATIONS_DIR / "registry.py")

    assert {name for name in base_imports if name not in allowed} == set()
    assert {
        name for name in registry_imports if name not in allowed | {"src.app.core.registry"}
    } == set()


@pytest.mark.parametrize(
    "path",
    sorted(p for p in INTEGRATIONS_DIR.rglob("*.py") if "__pycache__" not in p.parts),
    ids=lambda p: p.relative_to(INTEGRATIONS_DIR).as_posix(),
)
def test_integrations_never_import_services_at_module_scope(path: Path) -> None:
    """The adapter imports models/crypto/audit lazily so registry import is cheap."""
    forbidden = ("src.app.services", "src.app.db", "src.app.models")
    offenders = [name for name in _module_scope_imports(path) if name.startswith(forbidden)]
    assert not offenders, f"{path.name} imports {offenders} at module scope"


def test_registry_import_does_not_boot_service_singletons() -> None:
    code = (
        "import sys; import src.app.core.integrations; "
        "loaded = sorted(m for m in sys.modules if m.startswith('src.app.services')); "
        "assert not loaded, loaded"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


# ── Config model ──────────────────────────────────────────────


def test_config_defaults() -> None:
    config = DispatchConnectionConfig(base_url=BASE_URL, project_id=7)

    assert config.resolve_status_id is None
    assert config.include_ad_hoc is False
    assert config.allow_private_network is False
    assert config.allow_insecure_http is False
    assert config.min_unique_tracks_per_artist == 1
    assert config.track_subtask_mode == "off"
    assert config.subtask_after_runs == 2
    assert config.max_track_subtasks == 20
    assert config.history_retention_days == 365
    assert config.token is None


def test_config_rejects_invalid_base_urls() -> None:
    with pytest.raises(ValidationError, match="absolute http"):
        DispatchConnectionConfig(base_url="dispatch.example.test", project_id=1)
    with pytest.raises(ValidationError, match="allow_insecure_http"):
        DispatchConnectionConfig(base_url="http://dispatch.example.test", project_id=1)
    # https with a private host is a valid *config*: the network guard decides
    # at request time based on allow_private_network.
    config = DispatchConnectionConfig(
        base_url="http://localhost:8000", project_id=1, allow_insecure_http=True
    )
    assert config.base_url == "http://localhost:8000"


def test_config_enforces_bounds_and_closed_shape() -> None:
    for kwargs in (
        {"project_id": 0},
        {"project_id": 1, "min_unique_tracks_per_artist": 0},
        {"project_id": 1, "min_unique_tracks_per_artist": 11},
        {"project_id": 1, "track_subtask_mode": "sometimes"},
        {"project_id": 1, "subtask_after_runs": 0},
        {"project_id": 1, "max_track_subtasks": -1},
        {"project_id": 1, "resolve_status_id": 0},
    ):
        with pytest.raises(ValidationError):
            DispatchConnectionConfig(base_url=BASE_URL, **kwargs)

    assert (
        DispatchConnectionConfig(
            base_url=BASE_URL, project_id=1, max_track_subtasks=0
        ).max_track_subtasks
        == 0
    )
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        DispatchConnectionConfig(base_url=BASE_URL, project_id=1, password="nope")


def test_config_token_is_secret() -> None:
    token = "super-secret-dispatch-token"
    config = DispatchConnectionConfig(base_url=BASE_URL, project_id=1, token=token)

    assert isinstance(config.token, SecretStr)
    assert token not in repr(config)
    assert token not in config.model_dump_json()
    assert config.model_dump(mode="json")["token"] == "**********"


# ── Field metadata projection ─────────────────────────────────


def test_config_fields_projection_is_metadata_only() -> None:
    fields = DispatchIntegration.config_fields()
    by_key = {field["key"]: field for field in fields}

    assert [field["key"] for field in fields] == list(DispatchConnectionConfig.model_fields)
    assert by_key["token"]["secret"] is True
    assert by_key["token"]["type"] == "password"
    assert all(not field["secret"] for key, field in by_key.items() if key != "token")
    assert by_key["base_url"]["type"] == "url"
    assert by_key["base_url"]["required"] is True
    assert by_key["project_id"]["required"] is True
    assert by_key["resolve_status_id"]["required"] is False
    assert by_key["track_subtask_mode"]["type"] == "select"
    assert by_key["track_subtask_mode"]["options"] == ["off", "auto", "always"]
    assert by_key["min_unique_tracks_per_artist"]["min"] == 1
    assert by_key["min_unique_tracks_per_artist"]["max"] == 10
    assert by_key["include_ad_hoc"]["type"] == "boolean"
    assert by_key["project_id"]["confirm_on_change"] is True
    assert by_key["resolve_status_id"]["options_source"] == "draft_test_statuses"
    assert "confirm_on_change" not in by_key["base_url"]
    assert "options_source" not in by_key["base_url"]
    # Never a configured value: metadata carries names, labels and hints only.
    assert all(not {"value", "default", "current"} & set(field) for field in fields)


def test_config_fields_follow_registered_config_model(registry_snapshot: None) -> None:
    from pydantic import BaseModel

    class TinyConfig(BaseModel):
        host: str

    class TinyIntegration(BaseIntegration):
        display_name = "Tiny"
        config_model = TinyConfig

        @classmethod
        async def test_connection(cls, draft):  # noqa: ANN001, ANN206
            return {"ok": True}

    register_integration("tiny")(TinyIntegration)

    assert TinyIntegration.config_fields() == [
        {
            "key": "host",
            "label": "Host",
            "type": "text",
            "secret": False,
            "required": True,
        }
    ]


# ── Adapter probes (fake transport, no network) ───────────────


class FakeAsyncTransport:
    def __init__(self, responses: list[RawResponse | BaseException]) -> None:
        self._responses = list(responses)
        self.requests = []
        self.closed = False

    async def send(self, request):  # noqa: ANN001, ANN201
        self.requests.append(request)
        outcome = self._responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


def _response(payload: dict, status: int = 200) -> RawResponse:
    return RawResponse(
        status_code=status,
        headers={"content-type": "application/json"},
        content=json.dumps(payload).encode(),
        request_id="dispatch-req-1",
    )


USER_PAYLOAD = {
    "created_at": "2026-01-01T00:00:00Z",
    "display_name": "Operator",
    "email": None,
    "has_password": False,
    "id": 1,
    "is_disabled": False,
    "is_instance_admin": True,
    "last_login_at": None,
    "updated_at": "2026-01-01T00:00:00Z",
    "username": "operator",
}
PROJECT_PAYLOAD = {
    "created_at": "2026-01-01T00:00:00Z",
    "description": None,
    "id": 11,
    "is_archived": False,
    "key_prefix": "AMP",
    "name": "Ampy3",
    "role": "owner",
    "slug": "ampy3",
    "updated_at": "2026-01-01T00:00:00Z",
    "workspace_id": 1,
}
STATUS_PAYLOAD = {
    "category": "done",
    "color": None,
    "created_at": "2026-01-01T00:00:00Z",
    "id": 5,
    "is_default": True,
    "name": "Done",
    "position_key": "a0",
    "project_id": 11,
    "updated_at": "2026-01-01T00:00:00Z",
    "wip_limit": None,
}


def _draft(**overrides) -> DispatchConnectionConfig:
    values = {
        "base_url": BASE_URL,
        "project_id": 11,
        "resolve_status_id": 5,
        "token": "draft-token",
        **overrides,
    }
    return DispatchConnectionConfig(**values)


async def test_dispatch_test_connection_probes_and_returns_metadata(monkeypatch) -> None:
    transport = FakeAsyncTransport(
        [
            _response(USER_PAYLOAD),
            _response(PROJECT_PAYLOAD),
            _response({"items": [STATUS_PAYLOAD]}),
        ]
    )

    def fake_build(config, *, async_):  # noqa: ANN001, ANN202
        assert async_ is True
        return AsyncDispatchClient(
            base_url=config.base_url, token=config.token, transport=transport
        )

    monkeypatch.setattr(client_factory, "build_draft_client", fake_build)

    result = await DispatchIntegration.test_connection(_draft())

    assert result["ok"] is True
    assert result["project_id"] == 11
    assert result["project_name"] == "Ampy3"
    assert result["statuses"] == [{"id": 5, "name": "Done", "category": "done", "is_default": True}]
    assert result["resolve_status"]["name"] == "Done"
    assert [request.url for request in transport.requests] == [
        f"{BASE_URL}/api/v1/auth/me",
        f"{BASE_URL}/api/v1/projects/11",
        f"{BASE_URL}/api/v1/projects/11/statuses",
    ]
    assert transport.closed is True


async def test_dispatch_test_connection_reports_peer_errors_safely(monkeypatch) -> None:
    transport = FakeAsyncTransport(
        [_response({"code": "authentication_failed", "message": "invalid token"}, status=401)]
    )
    monkeypatch.setattr(
        client_factory,
        "build_draft_client",
        lambda config, *, async_: AsyncDispatchClient(  # noqa: ARG005
            base_url=config.base_url, token=config.token, transport=transport
        ),
    )

    result = await DispatchIntegration.test_connection(_draft(token="secret-token"))

    assert result["ok"] is False
    assert result["error_code"] == "authentication_failed"
    assert "secret-token" not in json.dumps(result)


async def test_dispatch_test_connection_reports_transport_errors(monkeypatch) -> None:
    from dispatch_client import RetryPolicy, TransportError

    transport = FakeAsyncTransport([TransportError("dispatch unreachable")])
    monkeypatch.setattr(
        client_factory,
        "build_draft_client",
        lambda config, *, async_: AsyncDispatchClient(  # noqa: ARG005
            base_url=config.base_url,
            token=config.token,
            transport=transport,
            retry=RetryPolicy(max_attempts=1),
        ),
    )

    result = await DispatchIntegration.test_connection(_draft())

    assert result["ok"] is False
    assert result["error_code"] == "transport_error"
    assert "dispatch unreachable" in result["error_message"]


async def test_build_draft_client_enforces_network_guard() -> None:
    insecure = _draft(base_url="http://localhost:8000", allow_insecure_http=True)

    with pytest.raises(ConfigurationError, match="blocks local hostname"):
        client_factory.build_draft_client(insecure, async_=True)

    allowed = _draft(
        base_url="http://localhost:8000",
        allow_insecure_http=True,
        allow_private_network=True,
    )
    client = client_factory.build_draft_client(allowed, async_=True)
    assert client.base_url == "http://localhost:8000/api/v1"
    await client.aclose()


def test_build_draft_client_requires_token() -> None:
    with pytest.raises(ValueError, match="token is required"):
        client_factory.build_draft_client(_draft(token=None), async_=True)


def test_build_client_decrypts_stored_token_and_injects_audit(monkeypatch) -> None:
    captured: dict = {}

    class CapturingClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("dispatch_client.DispatchClient", CapturingClient)
    connection = SimpleNamespace(
        config={"base_url": BASE_URL, "project_id": 3},
        secrets={"token": crypto.encrypt_token("stored-token")},
    )

    client_factory.build_client(connection, async_=False)

    assert isinstance(captured["token"], SecretStr)
    assert captured["token"].get_secret_value() == "stored-token"
    assert [plugin.id for plugin in captured["plugins"]] == ["correlation", "ampy3_audit"]
    assert captured["allow_private_network"] is False
    assert captured["allow_insecure_http"] is False


def test_build_client_requires_stored_token() -> None:
    connection = SimpleNamespace(config={"base_url": BASE_URL, "project_id": 3}, secrets={})

    with pytest.raises(ValueError, match="no token"):
        client_factory.build_client(connection, async_=False)
