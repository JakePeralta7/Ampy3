"""The registry exactly covers the bearer-reachable OpenAPI surface."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

from pydantic import BaseModel

from ampy3_client.models import _generated
from ampy3_client.operations import default_registry
from ampy3_client.registry import OperationRegistry

PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parents[1]
OPENAPI_PATH = REPO_ROOT / "web" / "src" / "api" / "openapi.json"


def _load():
    path = PROJECT_DIR / "scripts" / "check_openapi_contract.py"
    spec = importlib.util.spec_from_file_location("ampy3_client_scripts_contract", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _snapshot() -> dict:
    return json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))


def test_the_registry_exactly_covers_the_bearer_surface() -> None:
    module = _load()
    report = module.check_contract(default_registry(), _snapshot())
    assert report.ok, module.format_report(report)
    assert report.registered == 44
    assert report.bearer_operations == 44
    assert report.excluded_operations == 30
    assert report.typed == frozenset(default_registry().ids())


def test_a_registered_operation_missing_from_the_snapshot_fails() -> None:
    module = _load()
    snapshot = _snapshot()
    del snapshot["paths"]["/api/v1/system/version"]
    report = module.check_contract(default_registry(), snapshot)
    assert not report.ok
    assert any("system.version" in failure and "missing" in failure for failure in report.failures)


def test_an_unregistered_bearer_operation_fails() -> None:
    module = _load()
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/brand-new"] = {
        "get": {"security": [{"bearerAuth": []}], "responses": {}}
    }
    report = module.check_contract(default_registry(), snapshot)
    assert any(
        "GET /api/v1/brand-new is bearer-reachable but not registered" in f for f in report.failures
    )


def test_a_registered_operation_that_is_not_bearer_reachable_fails() -> None:
    module = _load()
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/system/version"]["get"]["security"] = [{"cookieAuth": []}]
    report = module.check_contract(default_registry(), snapshot)
    assert any(
        "system.version" in failure and "not bearer-reachable" in failure
        for failure in report.failures
    )


def test_a_snapshot_path_parameter_must_be_declared() -> None:
    module = _load()
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/schedules/{sync_id}"]["get"]["parameters"] = []
    report = module.check_contract(default_registry(), snapshot)
    assert any(
        "sync_id" in failure and "not declared in the snapshot" in failure
        for failure in report.failures
    )


def test_a_model_that_is_not_generated_fails() -> None:
    module = _load()

    class NotGenerated(BaseModel):
        value: int

    operation = replace(default_registry().get("system.version"), response_model=NotGenerated)
    report = module.check_contract(OperationRegistry([operation]), _snapshot())
    assert any("is not a generated wire model" in failure for failure in report.failures)


def test_a_generated_model_requiring_more_than_the_snapshot_fails(monkeypatch) -> None:
    module = _load()

    class VersionResponse(BaseModel):
        version: str
        repository_url: str
        extra: int

    monkeypatch.setattr(_generated, "VersionResponse", VersionResponse)
    operation = replace(default_registry().get("system.version"), response_model=VersionResponse)
    report = module.check_contract(OperationRegistry([operation]), _snapshot())
    assert any("requires ['extra']" in failure for failure in report.failures)


def test_every_operation_needs_a_typed_method() -> None:
    module = _load()
    report = module.check_contract(default_registry(), _snapshot(), typed=frozenset())
    assert len(report.failures) == 44
    assert all("no typed resource method" in failure for failure in report.failures)


def test_report_format_summarizes_the_surface() -> None:
    module = _load()
    text = module.format_report(module.check_contract(default_registry(), _snapshot()))
    assert "bearer-reachable snapshot operations: 44" in text
    assert "non-bearer operations excluded by policy: 30" in text
    assert "0 failure(s)" in text


def test_path_item_level_parameters_are_recognized() -> None:
    module = _load()
    snapshot = _snapshot()
    path = "/api/v1/schedules/{sync_id}"
    document = snapshot["paths"][path]["get"]
    document["parameters"], snapshot["paths"][path]["parameters"] = (
        [],
        document["parameters"],
    )
    report = module.check_contract(default_registry(), snapshot)
    assert not any("not declared in the snapshot" in failure for failure in report.failures)


def test_a_snapshot_schema_without_a_registry_model_fails() -> None:
    module = _load()
    operation = replace(default_registry().get("system.version"), response_model=None)
    report = module.check_contract(OperationRegistry([operation]), _snapshot())
    assert any("registry has no model" in failure for failure in report.failures)


def test_a_snapshot_request_body_without_a_registry_model_fails() -> None:
    module = _load()
    operation = replace(default_registry().get("match_rules.create"), request_model=None)
    report = module.check_contract(OperationRegistry([operation]), _snapshot())
    assert any("registry has no model" in failure for failure in report.failures)
