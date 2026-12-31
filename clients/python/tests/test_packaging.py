"""Packaging/adoption guardrails for the quoin-client runtime migration."""

from __future__ import annotations

import tomllib
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]


def test_quoin_client_runtime_dependency_is_exact_pinned() -> None:
    pyproject = tomllib.loads((PROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = pyproject["project"]["dependencies"]
    assert "quoin-client==0.1.0" in dependencies
    assert dependencies.count("quoin-client==0.1.0") == 1
    assert not any(
        dep.startswith("quoin-client @") or "quoin-client @ file" in dep for dep in dependencies
    )
    assert not any("/quoin-client" in dep for dep in dependencies)


def test_quoin_client_shared_runtime_is_used() -> None:
    from quoin_client.testing import AsyncFakeTransport as QuoinAsyncFakeTransport
    from quoin_client.testing import FakeTransport as QuoinFakeTransport
    from quoin_client.transport import HttpxAsyncTransport as QuoinHttpxAsyncTransport
    from quoin_client.transport import HttpxSyncTransport as QuoinHttpxSyncTransport

    from ampy3_client.testing import AsyncFakeTransport, FakeTransport
    from ampy3_client.transport import HttpxAsyncTransport, HttpxSyncTransport

    assert FakeTransport is QuoinFakeTransport
    assert AsyncFakeTransport is QuoinAsyncFakeTransport
    assert issubclass(HttpxSyncTransport, QuoinHttpxSyncTransport)
    assert issubclass(HttpxAsyncTransport, QuoinHttpxAsyncTransport)
