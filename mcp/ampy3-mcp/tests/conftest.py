"""Shared fixtures: every test starts and ends with a clean runtime."""

from __future__ import annotations

import pytest

from ampy3_mcp import runtime


@pytest.fixture(autouse=True)
def reset_runtime():
    """Clear the injected client and restore default runtime flags."""
    runtime.set_client(None)
    runtime.set_read_only(False)
    runtime.set_max_rows(runtime.DEFAULT_MAX_ROWS)
    runtime.set_api_token("")
    yield
    runtime.set_client(None)
    runtime.set_read_only(False)
    runtime.set_max_rows(runtime.DEFAULT_MAX_ROWS)
    runtime.set_api_token("")
