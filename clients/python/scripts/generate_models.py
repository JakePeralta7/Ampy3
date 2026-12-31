"""Generate the Ampy3 wire models from the committed OpenAPI snapshot.

Reads ``contracts/openapi-v1.json`` from the Ampy3 repository root and writes
``src/ampy3_client/models/_generated.py`` with the pinned
``datamodel-code-generator``. The output is deterministic (no timestamp header,
explicit isolated ruff formatting), so regenerating and diffing is a meaningful
freshness check. Use ``--check`` to verify the committed file is current
without rewriting it. Requires the project's dev dependencies
(``datamodel-code-generator``, ``ruff`` and ``quoin-devtools``).

Generic deterministic codegen invocation, isolated ruff formatting/cleanup,
generated-file freshness checking and the ``--output``/``--check`` CLI come
from the exact-pinned ``quoin-devtools`` package; Ampy3 keeps its repo-root
paths, pinned generator options/dependencies and model export policy.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from quoin_devtools.client import (
    CodegenConfig,
    build_generator_command,
    codegen_main,
    render_generated,
)

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"
PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_DIR / "src" / "ampy3_client" / "models" / "_generated.py"

GENERATOR_OPTIONS = (
    "--input-file-type",
    "openapi",
    "--output-model-type",
    "pydantic_v2.BaseModel",
    "--target-python-version",
    "3.14",
    "--use-standard-collections",
    "--use-union-operator",
    "--use-annotated",
    "--field-constraints",
    "--use-default",
    "--openapi-scopes",
    "schemas",
    "paths",
    "--formatters",
    "black",
    "isort",
    "--disable-timestamp",
)

CODEGEN_CONFIG = CodegenConfig(
    root=ROOT,
    input_path=Path("contracts") / "openapi-v1.json",
    output_path=DEFAULT_OUTPUT,
    generator_options=GENERATOR_OPTIONS,
    ruff_line_length=100,
    ruff_select="E,W,F,I,UP,B,C4",
    ruff_target_version="py314",
    ruff_ignore=("E501",),
    ruff_unsafe_fixes=True,
    append_all=True,
)


def build_command(output: Path) -> list[str]:
    """The exact generator command, independent of where it is run from."""
    return build_generator_command(CODEGEN_CONFIG, output)


def render(output: Path) -> None:
    """Regenerate ``output`` from the OpenAPI snapshot."""
    render_generated(CODEGEN_CONFIG, output)


def main(argv: Sequence[str] | None = None) -> int:
    return codegen_main(CODEGEN_CONFIG, argv)


if __name__ == "__main__":
    raise SystemExit(main())
