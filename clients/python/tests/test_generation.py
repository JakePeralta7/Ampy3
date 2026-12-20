"""The model generator resolves repo paths and pins deterministic options."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parents[1]


def _load(name: str):
    path = PROJECT_DIR / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ampy3_client_scripts_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_script_paths_resolve_to_the_repo_snapshot_and_package() -> None:
    module = _load("generate_models")
    assert module.ROOT == REPO_ROOT
    assert module.OPENAPI_PATH == REPO_ROOT / "web" / "src" / "api" / "openapi.json"
    assert module.OPENAPI_PATH.is_file()
    assert (
        module.DEFAULT_OUTPUT == PROJECT_DIR / "src" / "ampy3_client" / "models" / "_generated.py"
    )


def test_generator_options_are_pinned_for_determinism() -> None:
    module = _load("generate_models")
    options = module.GENERATOR_OPTIONS
    assert "--output-model-type" in options
    assert options[options.index("--output-model-type") + 1] == "pydantic_v2.BaseModel"
    assert options[options.index("--target-python-version") + 1] == "3.14"
    assert "--disable-timestamp" in options
    assert options[
        options.index("--openapi-scopes") + 1 : options.index("--openapi-scopes") + 3
    ] == (
        "schemas",
        "paths",
    )


def test_build_command_is_relative_to_the_repo_root(tmp_path) -> None:
    module = _load("generate_models")
    output = tmp_path / "models.py"
    command = module.build_command(output)
    assert command[1:3] == ["-m", "datamodel_code_generator"]
    assert "web/src/api/openapi.json" in command
    assert str(output) == command[-1]
