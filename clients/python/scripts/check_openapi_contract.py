"""Cross-check the operation registry against the committed OpenAPI snapshot.

Reads ``contracts/openapi-v1.json`` from the Ampy3 repository root (``ROOT`` is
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

Generic OpenAPI/model contract building blocks (schema normalization/indexing,
ref resolution, path-parameter checks, bearer reachability, request/success
schemas, generated-model checks and report accumulation) come from the
exact-pinned ``quoin-devtools`` package; Ampy3 keeps its registry,
model-none/required-field policy and the operator-facing report layout/counts.
Delegated diagnostics use the package's contract wording (for example
``not declared in the contract operation``, ``has no schema in the contract``
and ``contract schema does not``) rather than the earlier snapshot wording.

Exit code 0 when there are no failures, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from quoin_devtools.client import (
    ContractReport as SharedContractReport,
)
from quoin_devtools.client import (
    bearer_reachable,
    check_generated_model,
    check_operation_path_parameters,
    request_schema,
    schema_index,
    success_schema,
)
from quoin_devtools.openapi import iter_operations

from ampy3_client.models import _generated
from ampy3_client.operations import default_registry
from ampy3_client.registry import OperationRegistry
from ampy3_client.resources import typed_operation_ids

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"


@dataclass(slots=True)
class ContractReport(SharedContractReport):
    """Failures block the client; the counts summarize the covered surface."""

    bearer_operations: int = 0
    excluded_operations: int = 0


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
    schema_map = schema_index(schemas)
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
        if not bearer_reachable(document.get("security")):
            report.failures.append(
                f"{operation.id}: {operation.method} {key} is not bearer-reachable in the snapshot"
            )
        check_operation_path_parameters(
            report,
            operation_id=operation.id,
            path=key,
            operation_params=operation.path_params,
            document=document,
            path_item=paths.get(key) or {},
            snapshot=snapshot,
        )
        _check_model(
            report,
            operation.id,
            "request",
            operation.request_model,
            request_schema(document),
            schema_map,
        )
        _check_model(
            report,
            operation.id,
            "response",
            operation.response_model,
            success_schema(document),
            schema_map,
        )
        if operation.id not in typed_ids:
            report.failures.append(
                f"{operation.id}: no typed resource method is tagged with this id"
            )

    for operation_id in sorted(typed_ids - registered_ids):
        report.failures.append(f"{operation_id}: typed resource method has no registered operation")

    for path, method, document in iter_operations(snapshot):
        if not bearer_reachable(document.get("security")):
            report.excluded_operations += 1
            continue
        report.bearer_operations += 1
        if (method, path) not in registered_routes:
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
    lines.extend(f"warning: {warning}" for warning in report.warnings)
    lines.extend(f"failure: {failure}" for failure in report.failures)
    lines.append(f"{len(report.failures)} failure(s)")
    return "\n".join(lines)


def _check_model(
    report: ContractReport,
    operation_id: str,
    role: str,
    model: type | None,
    schema: Mapping[str, Any] | None,
    schema_map: Mapping[str, Mapping[str, Any]],
) -> None:
    if model is None:
        if schema is not None:
            report.failures.append(
                f"{operation_id}: {role} schema is declared in the snapshot"
                " but the registry has no model"
            )
        return
    check_generated_model(
        report,
        operation_id=operation_id,
        role=role,
        model=model,
        schema=schema,
        schema_index_map=schema_map,
        generated_module=_generated,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--openapi",
        type=Path,
        default=OPENAPI_PATH,
        help="OpenAPI snapshot to check (default: contracts/openapi-v1.json)",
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
