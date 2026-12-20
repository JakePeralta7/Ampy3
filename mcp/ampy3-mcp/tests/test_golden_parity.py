"""Golden parity: the MCP tool surface and the error-code mapping never drift.

`tests/golden/tools.json` pins every registered tool's input/output schema,
annotations and description; `tests/golden/error_codes.json` pins the
`Ampy3McpError` code produced for each HTTP status (plus the transport and
read-only cases). Both files are deterministic (sorted keys, no timestamps).

Regenerate `tools.json` after an intentional tool-surface change with::

    python tests/test_golden_parity.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ampy3_client.testing import make_problem

from ampy3_mcp import runtime, tools
from tests.fakes import list_tools, make_client

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
TOOLS_GOLDEN = GOLDEN_DIR / "tools.json"
ERRORS_GOLDEN = GOLDEN_DIR / "error_codes.json"

STATUSES = (400, 401, 403, 404, 409, 418, 422, 429, 500, 502, 503, 504)


def _clean(value: Any) -> Any:
    """Drop nulls recursively so a golden file only records real surface."""
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def tool_snapshot() -> dict[str, Any]:
    """Deterministic snapshot of every registered MCP tool."""
    runtime.set_read_only(False)
    tools.register_writes()
    snapshot: dict[str, Any] = {}
    for tool in sorted(list_tools(), key=lambda item: item.name):
        dumped = tool.model_dump(mode="json")
        snapshot[tool.name] = _clean(
            {
                "description": dumped.get("description"),
                "input_schema": dumped.get("input_schema"),
                "output_schema": dumped.get("output_schema"),
                "annotations": dumped.get("annotations"),
            }
        )
    return snapshot


def _error_code(status: int) -> str:
    client, _transport = make_client(
        make_problem(status, code="demo_code", detail="demo message", request_id="req-demo")
    )

    @runtime.ampy3_errors
    def call() -> None:
        client.execute("system.version")

    with pytest.raises(Exception) as caught:  # noqa: B017 - the code is the contract
        call()
    return getattr(caught.value, "code", type(caught.value).__name__)


def _transport_code() -> str:
    client, _transport = make_client(httpx.ConnectError("connection refused"))

    @runtime.ampy3_errors
    def call() -> None:
        client.execute("system.version")

    with pytest.raises(Exception) as caught:  # noqa: B017 - the code is the contract
        call()
    return getattr(caught.value, "code", type(caught.value).__name__)


def _read_only_code() -> str:
    from ampy3_mcp.tools.schedules import do_reload_scheduler

    client, _transport = make_client()
    runtime.set_client(client)
    runtime.set_read_only(True)
    try:
        with pytest.raises(Exception) as caught:  # noqa: B017 - the code is the contract
            do_reload_scheduler(runtime.get_client())
        return getattr(caught.value, "code", type(caught.value).__name__)
    finally:
        runtime.set_read_only(False)


def _golden_errors() -> dict[str, str]:
    return json.loads(ERRORS_GOLDEN.read_text(encoding="utf-8"))


def test_tool_schemas_match_the_golden_snapshot() -> None:
    golden = json.loads(TOOLS_GOLDEN.read_text(encoding="utf-8"))
    assert tool_snapshot() == golden


@pytest.mark.parametrize("status", STATUSES)
def test_error_code_for_status_matches_golden(status: int) -> None:
    assert _error_code(status) == _golden_errors()[str(status)]


def test_transport_error_code_matches_golden() -> None:
    assert _transport_code() == _golden_errors()["transport"]


def test_read_only_error_code_matches_golden() -> None:
    assert _read_only_code() == _golden_errors()["read_only"]


if __name__ == "__main__":
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    TOOLS_GOLDEN.write_text(
        json.dumps(tool_snapshot(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    errors = {str(status): _error_code(status) for status in STATUSES}
    errors["transport"] = _transport_code()
    errors["read_only"] = _read_only_code()
    ERRORS_GOLDEN.write_text(
        json.dumps(errors, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"wrote {TOOLS_GOLDEN} and {ERRORS_GOLDEN}")
