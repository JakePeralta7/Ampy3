"""Behavior tests for the Ampy3 ``tools/export_openapi.py`` host adapter.

The generic deterministic JSON render/write/check export comes from
``quoin_devtools.openapi``; these tests pin the host-owned paths, SPA
catch-all filter and write/check CLI behavior.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from quoin_devtools import openapi as shared_openapi

ROOT = Path(__file__).resolve().parents[1]


def _load():
    path = ROOT / "tools" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("ampy3_export_openapi_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeApp:
    def openapi(self) -> dict:
        return {"b": 2, "a": 1}


def test_script_delegates_render_export_to_shared_package() -> None:
    module = _load()
    assert module.build_openapi is shared_openapi.build_openapi
    assert module.export_openapi is shared_openapi.export_openapi
    assert module.render_json is shared_openapi.render_json
    assert module.TARGET == ROOT / "contracts" / "openapi-v1.json"


def test_render_uses_shared_deterministic_json(monkeypatch) -> None:
    module = _load()
    monkeypatch.setattr(module, "_load_app", lambda: _FakeApp())
    assert module.render() == '{\n  "a": 1,\n  "b": 2\n}\n'


def test_drop_spa_catchall_removes_only_the_spa_route(monkeypatch) -> None:
    module = _load()
    routes = [SimpleNamespace(path="/{path:path}"), SimpleNamespace(path="/api/v1/health")]
    fake_app = SimpleNamespace(router=SimpleNamespace(routes=routes))
    monkeypatch.setattr(module, "app", fake_app)
    module._drop_spa_catchall()
    assert [route.path for route in routes] == ["/api/v1/health"]
    module._drop_spa_catchall()
    assert [route.path for route in routes] == ["/api/v1/health"]


def test_main_writes_checks_and_reports_stale_snapshot(tmp_path: Path, monkeypatch, capsys) -> None:
    module = _load()
    target = tmp_path / "nested" / "openapi.json"
    monkeypatch.setattr(module, "TARGET", target)
    monkeypatch.setattr(module, "_load_app", lambda: _FakeApp())

    assert module.main(["--check"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "is stale" in captured.err
    assert not target.exists()

    assert module.main([]) == 0
    assert "wrote" in capsys.readouterr().out
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1, "b": 2}

    assert module.main(["--check"]) == 0
    assert "is up to date" in capsys.readouterr().out
