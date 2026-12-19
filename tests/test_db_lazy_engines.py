"""EAB-7: explicit engine setup with no import-time engine construction.

``src.app.db`` exposes lazy proxies so every existing
``from src.app.db import async_engine / AsyncSessionLocal`` consumer keeps
working while the real engines are only built on first use. The import check
runs in a subprocess: other tests in this suite legitimately resolve the
process-wide proxies, so only a fresh interpreter proves import purity.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from src.app.db import _Lazy, async_engine_kwargs, sync_engine_kwargs
from src.app.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=120,
    )


def test_import_does_not_construct_engines_or_session_factories() -> None:
    proc = _run_fresh(
        "import src.app.db as d;"
        "print(d.async_engine.resolved, d.sync_engine.resolved,"
        " d.AsyncSessionLocal.resolved, d.SessionLocal.resolved)"
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "False False False False"


def test_lazy_proxy_resolves_once_and_can_be_replaced() -> None:
    calls: list[int] = []

    def build() -> object:
        calls.append(1)
        return object()

    lazy = _Lazy(build)
    assert lazy.resolved is False
    assert calls == []
    first = lazy._resolve()
    assert lazy._resolve() is first
    assert calls == [1]
    replacement = object()
    lazy.replace(replacement)
    assert lazy.resolved is True
    assert lazy._resolve() is replacement


def test_engine_kwargs_helpers_are_explicit_and_settings_driven() -> None:
    configured = Settings(db_pool_timeout_seconds=9, db_statement_timeout_ms=1234)
    async_kwargs = async_engine_kwargs(configured)
    sync_kwargs = sync_engine_kwargs(configured)
    assert async_kwargs["pool_timeout"] == sync_kwargs["pool_timeout"] == 9
    assert async_kwargs["connect_args"] == {
        "server_settings": {"statement_timeout": "1234"}
    }
    assert sync_kwargs["connect_args"] == {"options": "-c statement_timeout=1234"}
    for kwargs in (async_kwargs, sync_kwargs):
        assert kwargs["pool_pre_ping"] is True
        assert kwargs["pool_recycle"] == 3600
        assert kwargs["pool_size"] > 0
        assert kwargs["max_overflow"] >= 0


def test_engine_kwargs_pool_overrides_only_change_sizes() -> None:
    configured = Settings()
    default = async_engine_kwargs(configured)
    custom = async_engine_kwargs(configured, pool_size=3, max_overflow=1)
    assert (custom["pool_size"], custom["max_overflow"]) == (3, 1)
    untouched = {"pool_size", "max_overflow"}
    assert {k: v for k, v in custom.items() if k not in untouched} == {
        k: v for k, v in default.items() if k not in untouched
    }


def test_replace_waits_for_an_in_flight_resolve() -> None:
    import threading

    started = threading.Event()
    release = threading.Event()

    def build() -> str:
        started.set()
        assert release.wait(5)
        return "built"

    lazy = _Lazy(build)
    resolved: list[str] = []
    resolver = threading.Thread(target=lambda: resolved.append(lazy._resolve()))
    resolver.start()
    assert started.wait(5)
    replacer = threading.Thread(target=lambda: lazy.replace("reconfigured"))
    replacer.start()
    replacer.join(0.2)
    # replace() blocks on the resolve lock instead of racing the builder;
    # without the lock it would finish and be overwritten by "built".
    assert replacer.is_alive()
    release.set()
    resolver.join(5)
    replacer.join(5)
    assert resolved == ["built"]
    assert lazy._resolve() == "reconfigured"
