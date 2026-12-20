"""Cross-check the operation registry against the committed OpenAPI snapshot.

Reads ``web/src/api/openapi.json`` from the Ampy3 repository root (``ROOT`` is
``parents[3]``, the same anchor as ``generate_models.py``) and verifies:

- every registered ``(method, path)`` exists in the snapshot (**failure**);
- every registered operation is bearer-reachable in the snapshot's
  ``security`` (**failure**): the registry is exactly the token-reachable set;
- every bearer-reachable snapshot operation is registered (**failure**): an
  operation may not be silently dropped from the client;
- every snapshot path parameter is declared on the operation and vice versa;
- every request/response model the registry references is a generated wire
  model that exists in the snapshot's schemas;
- a component model's required fields are a subset of the snapshot schema's
  required fields (full schema equality is deliberately not asserted: the API
  may add optional fields without breaking the client);
- an inline ``RootModel`` request/response matches the snapshot's array item
  type;
- every operation has a typed resource method (``typed_operation_ids``).

Exit code 0 when there are no failures, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from pydantic import RootModel

from ampy3_client.models import _generated
from ampy3_client.operations import default_registry
from ampy3_client.registry import Operation, OperationRegistry, path_placeholders
from ampy3_client.resources import typed_operation_ids

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "web" / "src" / "api" / "openapi.json"
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})


@dataclass(slots=True)
class ContractReport:
    """Failures block the client; the counts summarize the covered surface."""

    registered: int = 0
    typed: frozenset[str] = frozenset()
    bearer_operations: int = 0
    excluded_operations: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


def check_contract(
    registry: OperationRegistry,
    snapshot: Mapping[str, Any],
    *,
    typed: frozenset[str] | None = None,
) -> ContractReport:
    """Run every contract check for ``registry`` against ``snapshot``."""
    typed_ids = typed_operation_ids() if typed is None else typed
    report = ContractReport(registered=len(registry), typed=typed_ids)
    paths = snapshot.get("paths") or {}
    schemas = (snapshot.get("components") or {}).get("schemas") or {}
    schema_index = _schema_index(schemas)
    registered_routes: set[tuple[str, str]] = set()
    registered_ids = set(registry.ids())

    for operation in registry:
        key = operation.path
        method = operation.method.lower()
        registered_routes.add((method, key))
        document = (paths.get(key) or {}).get(method)
        if document is None:
            report.failures.append(
                f"{operation.id}: {operation.method} {key} is missing from the snapshot"
            )
            continue
        if not _bearer_reachable(document.get("security")):
            report.failures.append(
                f"{operation.id}: {operation.method} {key} is not bearer-reachable in the snapshot"
            )
        _check_path_parameters(operation, key, document, paths.get(key) or {}, snapshot, report)
        _check_model(
            operation.id,
            "request",
            operation.request_model,
            _request_schema(document),
            schema_index,
            report,
        )
        _check_model(
            operation.id,
            "response",
            operation.response_model,
            _success_schema(document),
            schema_index,
            report,
        )
        if operation.id not in typed_ids:
            report.failures.append(
                f"{operation.id}: no typed resource method is tagged with this id"
            )

    for operation_id in sorted(typed_ids - registered_ids):
        report.failures.append(f"{operation_id}: typed resource method has no registered operation")

    for path in sorted(paths):
        for method in sorted(m for m in paths[path] if m.lower() in HTTP_METHODS):
            document = paths[path][method]
            if not _bearer_reachable(document.get("security")):
                report.excluded_operations += 1
                continue
            report.bearer_operations += 1
            if (method.lower(), path) not in registered_routes:
                report.failures.append(
                    f"{method.upper()} {path} is bearer-reachable but not registered in the client"
                )
    return report


def format_report(report: ContractReport) -> str:
    """Render the report as the operator-facing coverage summary."""
    lines = ["ampy3-client OpenAPI contract check"]
    lines.append(
        f"registered operations: {report.registered} (typed resource methods: {len(report.typed)})"
    )
    lines.append(
        f"bearer-reachable snapshot operations: {report.bearer_operations};"
        f" non-bearer operations excluded by policy: {report.excluded_operations}"
    )
    lines.extend(f"failure: {failure}" for failure in report.failures)
    lines.append(f"{len(report.failures)} failure(s)")
    return "\n".join(lines)


def _bearer_reachable(security: Any) -> bool:
    if not isinstance(security, list):
        return False
    for requirement in security:
        if isinstance(requirement, Mapping) and "bearerAuth" in requirement:
            return True
    return False


def _check_path_parameters(
    operation: Operation,
    key: str,
    document: Mapping[str, Any],
    path_item: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    report: ContractReport,
) -> None:
    placeholders = path_placeholders(key)
    declared_in_snapshot = _declared_path_parameters(document, path_item, snapshot)
    for name in placeholders:
        if name not in operation.path_params:
            report.failures.append(
                f"{operation.id}: snapshot path parameter {name!r} is not declared on the operation"
            )
        if name not in declared_in_snapshot:
            report.failures.append(
                f"{operation.id}: path parameter {name!r} is not declared in the snapshot operation"
            )
    for name in operation.path_params:
        if name not in placeholders:
            report.failures.append(
                f"{operation.id}: operation path parameter {name!r} does not appear in {key}"
            )


def _declared_path_parameters(
    document: Mapping[str, Any],
    path_item: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> set[str]:
    names: set[str] = set()
    parameters = [*(path_item.get("parameters") or ()), *(document.get("parameters") or ())]
    for parameter in parameters:
        resolved = _resolve_ref(parameter, snapshot)
        if resolved.get("in") == "path" and resolved.get("name"):
            names.add(resolved["name"])
    return names


def _resolve_ref(value: Any, snapshot: Mapping[str, Any]) -> Any:
    ref = value.get("$ref") if isinstance(value, Mapping) else None
    if not ref:
        return value
    target: Any = snapshot
    for part in ref.lstrip("#/").split("/"):
        target = target[part]
    return target


def _request_schema(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    body = document.get("requestBody") or {}
    schema = (body.get("content") or {}).get("application/json", {}).get("schema")
    return schema if isinstance(schema, Mapping) else None


def _success_schema(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for status, response in (document.get("responses") or {}).items():
        if not str(status).startswith("2"):
            continue
        schema = (response.get("content") or {}).get("application/json", {}).get("schema")
        if isinstance(schema, Mapping):
            return schema
    return None


def _check_model(
    operation_id: str,
    role: str,
    model: type | None,
    schema: Mapping[str, Any] | None,
    schema_index: Mapping[str, Mapping[str, Any]],
    report: ContractReport,
) -> None:
    if model is None:
        if schema is not None:
            report.failures.append(
                f"{operation_id}: {role} schema is declared in the snapshot"
                " but the registry has no model"
            )
        return
    name = model.__name__
    if getattr(_generated, name, None) is not model:
        report.failures.append(f"{operation_id}: {role} model {name} is not a generated wire model")
        return
    if issubclass(model, RootModel):
        _check_root_model(operation_id, role, model, schema, report)
        return
    snapshot_schema = schema_index.get(_normalize(name))
    if snapshot_schema is None:
        report.failures.append(f"{operation_id}: {role} model {name} has no schema in the snapshot")
        return
    generated_required = {field for field, info in model.model_fields.items() if info.is_required()}
    snapshot_required = set(snapshot_schema.get("required") or ())
    extra = sorted(generated_required - snapshot_required)
    if extra:
        report.failures.append(
            f"{operation_id}: {role} model {name} requires {extra} but the snapshot schema does not"
        )


def _check_root_model(
    operation_id: str,
    role: str,
    model: type[RootModel],
    schema: Mapping[str, Any] | None,
    report: ContractReport,
) -> None:
    if schema is None or schema.get("type") != "array":
        return
    root_field = model.model_fields.get("root")
    if root_field is None:
        report.failures.append(f"{operation_id}: {role} model {model.__name__} has no root field")
        return
    arguments = get_args(root_field.annotation)
    item_schema = schema.get("items") or {}
    ref = item_schema.get("$ref") if isinstance(item_schema, Mapping) else None
    if isinstance(ref, str):
        expected = _normalize(ref.rsplit("/", 1)[-1])
        actual = arguments[0] if arguments else None
        actual_name = getattr(actual, "__name__", str(actual))
        if _normalize(actual_name) != expected:
            report.failures.append(
                f"{operation_id}: {role} model {model.__name__} holds {actual_name}"
                f" but the snapshot array items are {ref.rsplit('/', 1)[-1]}"
            )
    elif item_schema.get("type") == "string":
        if not arguments or arguments[0] is not str:
            report.failures.append(
                f"{operation_id}: {role} model {model.__name__} is not a list[str]"
            )


def _normalize(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", name)


def _schema_index(schemas: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    index: dict[str, Mapping[str, Any]] = {}
    for name, schema in schemas.items():
        if isinstance(schema, Mapping):
            index.setdefault(_normalize(name), schema)
    return index


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--openapi",
        type=Path,
        default=OPENAPI_PATH,
        help="OpenAPI snapshot to check (default: web/src/api/openapi.json)",
    )
    args = parser.parse_args(argv)
    snapshot = json.loads(args.openapi.read_text(encoding="utf-8"))
    registry = default_registry()
    registry.validate()
    report = check_contract(registry, snapshot)
    print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
