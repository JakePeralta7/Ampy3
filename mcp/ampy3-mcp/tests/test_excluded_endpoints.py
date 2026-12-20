"""Forbidden endpoint families are unreachable from every tool.

The check is a table equality over the committed OpenAPI snapshot: the routes
reachable from the MCP tool table are exactly the snapshot routes minus the
forbidden families and the unauthenticated health probes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from ampy3_client import default_registry

from ampy3_mcp import operations

ROOT = Path(__file__).resolve().parents[3]
OPENAPI = ROOT / "web" / "src" / "api" / "openapi.json"
MCP_SRC = ROOT / "mcp" / "ampy3-mcp" / "src"

FORBIDDEN_PREFIXES = (
    "/api/v1/tokens",
    "/api/v1/settings",
    "/api/v1/integrations",
    "/api/v1/sources/test",
    "/api/v1/targets/test",
)
FORBIDDEN_EXACT = {
    "/api/auth/logout",
    "/api/auth/oidc/callback",
    "/api/auth/oidc/config",
    "/api/auth/oidc/login",
    "/api/auth/plex/callback",
    "/api/auth/plex/login",
    "/api/auth/plex/resources",
    "/api/auth/plex/setup",
}
ALLOWED_AUTH_PATH = "/api/auth/me"
HEALTH_PATHS = {"/health", "/health/ready", "/readyz"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def _snapshot_routes() -> set[tuple[str, str]]:
    document = json.loads(OPENAPI.read_text(encoding="utf-8"))
    return {
        (method.upper(), path)
        for path, item in document["paths"].items()
        for method in item
        if method in HTTP_METHODS
    }


def _is_forbidden(path: str) -> bool:
    if path in FORBIDDEN_EXACT:
        return True
    if path == ALLOWED_AUTH_PATH:
        return False
    if path.startswith("/api/auth/"):
        return True
    return any(path == prefix or path.startswith(prefix + "/") for prefix in FORBIDDEN_PREFIXES)


def _tool_routes() -> set[tuple[str, str]]:
    return {
        (
            operations.operation(spec.operation_id).method,
            operations.operation(spec.operation_id).path,
        )
        for spec in operations.ALL_TOOLS
    }


def test_snapshot_is_readable() -> None:
    routes = _snapshot_routes()
    assert ("GET", "/api/v1/settings/") in routes
    assert ("GET", "/api/v1/tokens") in routes
    assert ("GET", ALLOWED_AUTH_PATH) in routes


def test_no_tool_reaches_a_forbidden_route() -> None:
    for method, path in _tool_routes():
        assert not _is_forbidden(path), f"{method} {path}"


def test_no_client_operation_is_forbidden() -> None:
    for operation in default_registry():
        assert not _is_forbidden(operation.path), operation.id


def test_tool_routes_equal_snapshot_minus_forbidden_and_health() -> None:
    expected = {
        route
        for route in _snapshot_routes()
        if not _is_forbidden(route[1]) and route[1] not in HEALTH_PATHS
    }
    assert _tool_routes() == expected


def test_allowlisted_whoami_is_reachable() -> None:
    assert ("GET", ALLOWED_AUTH_PATH) in _tool_routes()


def test_mcp_source_never_imports_the_server_app() -> None:
    pattern = re.compile(r"^\s*(?:from|import)\s+app(?:\s|\.|$)", re.MULTILINE)
    for source in MCP_SRC.rglob("*.py"):
        assert pattern.search(source.read_text(encoding="utf-8")) is None, source


def test_mcp_source_reads_no_database_environment() -> None:
    for source in MCP_SRC.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert "DATABASE_" not in text, source
        assert "os.environ" not in text or source.name == "server.py", source


def test_settings_ignore_database_environment() -> None:
    from ampy3_mcp.server import load_settings

    with pytest.raises(RuntimeError, match="AMPY3_URL"):
        load_settings({"DATABASE_HOST": "db", "DATABASE_PASSWORD": "x"})
