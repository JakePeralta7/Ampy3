"""Generate the Ampy3 wire models from the committed OpenAPI snapshot.

Reads ``web/src/api/openapi.json`` from the Ampy3 repository root and writes
``src/ampy3_client/models/_generated.py`` with the pinned
``datamodel-code-generator``. The output is deterministic (no timestamp header,
explicit isolated ruff formatting), so regenerating and diffing is a meaningful
freshness check. Requires the project's dev dependencies
(``datamodel-code-generator`` and ``ruff``).
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "web" / "src" / "api" / "openapi.json"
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

RUFF_LINE_LENGTH = "100"
RUFF_TARGET_VERSION = "py314"
RUFF_SELECT = "E,W,F,I,UP,B,C4"


def build_command(output: Path) -> list[str]:
    """The exact generator command, independent of where it is run from."""
    return [
        sys.executable,
        "-m",
        "datamodel_code_generator",
        "--input",
        OPENAPI_PATH.relative_to(ROOT).as_posix(),
        *GENERATOR_OPTIONS,
        "--output",
        str(output),
    ]


def render(output: Path) -> None:
    """Regenerate ``output`` from the OpenAPI snapshot.

    Formatting and lint fixes run with an explicit, isolated ruff
    configuration so the result does not depend on where ``output`` lives.
    """
    if not OPENAPI_PATH.is_file():
        raise FileNotFoundError(f"OpenAPI snapshot not found: {OPENAPI_PATH}")
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(build_command(output), cwd=ROOT, check=True)
    _ruff("format", "--isolated", "--line-length", RUFF_LINE_LENGTH, str(output))
    _ruff(
        "check",
        "--isolated",
        "--fix",
        "--unsafe-fixes",
        "--target-version",
        RUFF_TARGET_VERSION,
        "--line-length",
        RUFF_LINE_LENGTH,
        "--select",
        RUFF_SELECT,
        "--ignore",
        "E501",
        str(output),
    )
    _ruff("format", "--isolated", "--line-length", RUFF_LINE_LENGTH, str(output))
    _append_all(output)
    _ruff("format", "--isolated", "--line-length", RUFF_LINE_LENGTH, str(output))


def _model_names(source: str) -> list[str]:
    """Every module-level class name, sorted for deterministic output."""
    tree = ast.parse(source)
    return sorted(node.name for node in tree.body if isinstance(node, ast.ClassDef))


def _append_all(output: Path) -> None:
    """Write an explicit __all__ so wildcard re-exports never leak generator imports."""
    source = output.read_text(encoding="utf-8")
    names = _model_names(source)
    block = "\n\n__all__ = [\n" + "".join(f'    "{name}",\n' for name in names) + "]\n"
    output.write_text(source.rstrip() + block, encoding="utf-8")


def _ruff(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "ruff", *args], cwd=ROOT, check=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="destination file (default: src/ampy3_client/models/_generated.py)",
    )
    args = parser.parse_args(argv)
    render(args.output)
    print(f"generated {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
