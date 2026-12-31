"""The model generator resolves repo paths and pins deterministic options."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from quoin_devtools import client as shared_client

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
    assert module.OPENAPI_PATH == REPO_ROOT / "contracts" / "openapi-v1.json"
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
    assert "contracts/openapi-v1.json" in command
    assert str(output) == command[-1]


def test_codegen_config_keeps_ampy3_generator_and_formatter_policy() -> None:
    module = _load("generate_models")
    config = module.CODEGEN_CONFIG
    assert isinstance(config, shared_client.CodegenConfig)
    assert config.root == REPO_ROOT
    assert config.input_path == Path("contracts/openapi-v1.json")
    assert config.output_path == module.DEFAULT_OUTPUT
    assert config.generator_options == module.GENERATOR_OPTIONS
    assert config.ruff_line_length == 100
    assert config.ruff_select == "E,W,F,I,UP,B,C4"
    assert config.ruff_target_version == "py314"
    assert config.ruff_ignore == ("E501",)
    assert config.ruff_unsafe_fixes is True
    assert config.append_all is True
    assert module.build_generator_command is shared_client.build_generator_command
    assert module.codegen_main is shared_client.codegen_main
    assert module.render_generated is shared_client.render_generated


def test_script_delegates_codegen_mechanics_to_shared_package() -> None:
    source = (PROJECT_DIR / "scripts" / "generate_models.py").read_text(encoding="utf-8")
    assert "from quoin_devtools.client import" in source
    for duplicate in (
        "def _model_names",
        "def _append_all",
        "def _ruff",
        "import ast",
        "import subprocess",
        "datamodel_code_generator",
    ):
        assert duplicate not in source, duplicate


def test_main_forwards_output_and_check_to_shared_cli(monkeypatch) -> None:
    module = _load("generate_models")
    calls: list[tuple[object, list[str]]] = []

    def fake_main(config: object, argv: list[str]) -> int:
        calls.append((config, argv))
        return 7

    monkeypatch.setattr(module, "codegen_main", fake_main)
    assert module.main(["--output", "models.py", "--check"]) == 7
    assert calls == [(module.CODEGEN_CONFIG, ["--output", "models.py", "--check"])]


def test_render_wrapper_uses_configured_generator(tmp_path, monkeypatch) -> None:
    module = _load("generate_models")
    calls: list[tuple[object, Path]] = []
    monkeypatch.setattr(
        module,
        "render_generated",
        lambda config, output: calls.append((config, output)),
    )
    target = tmp_path / "models.py"
    module.render(target)
    assert calls == [(module.CODEGEN_CONFIG, target)]
