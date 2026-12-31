"""The registry exactly covers the bearer-reachable OpenAPI surface."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

from pydantic import BaseModel
from quoin_devtools import client as shared_client
from quoin_devtools import openapi as shared_openapi

from ampy3_client.models import _generated
from ampy3_client.operations import default_registry
from ampy3_client.registry import OperationRegistry

PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parents[1]
OPENAPI_PATH = REPO_ROOT / "contracts" / "openapi-v1.json"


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
    assert report.excluded_operations == 35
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
        "sync_id" in failure and "not declared in the contract operation" in failure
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
    assert "non-bearer operations excluded by policy: 35" in text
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
    assert not any(
        "not declared in the contract operation" in failure for failure in report.failures
    )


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


def test_a_root_model_with_mismatched_array_items_fails() -> None:
    module = _load()
    snapshot = _snapshot()
    snapshot["paths"]["/api/v1/explore/moods"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"] = {"type": "array", "items": {"type": "string"}}
    report = module.check_contract(default_registry(), snapshot)
    assert any("is not a list[str]" in failure for failure in report.failures)


def test_script_delegates_generic_contract_helpers_to_shared_package() -> None:
    module = _load()
    source = (PROJECT_DIR / "scripts" / "check_openapi_contract.py").read_text(encoding="utf-8")
    assert issubclass(module.ContractReport, shared_client.ContractReport)
    assert module.bearer_reachable is shared_client.bearer_reachable
    assert module.check_operation_path_parameters is shared_client.check_operation_path_parameters
    assert module.check_generated_model is shared_client.check_generated_model
    assert module.request_schema is shared_client.request_schema
    assert module.schema_index is shared_client.schema_index
    assert module.success_schema is shared_client.success_schema
    assert module.iter_operations is shared_openapi.iter_operations
    for duplicate in (
        "def _bearer_reachable",
        "def _declared_path_parameters",
        "def _resolve_ref",
        "def _request_schema",
        "def _success_schema",
        "def _normalize",
        "def _schema_index",
        "def _check_root_model",
        "from pydantic import RootModel",
        "import re",
    ):
        assert duplicate not in source, duplicate
