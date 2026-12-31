"""Check the built ampy3-mcp wheel's shape before it is ever published.

Run after ``uv build --no-sources`` (the CI and verify.py step order). Fails
when there is not exactly one wheel, when the wheel filename or metadata name,
version or ``Requires-Python`` does not match ``pyproject.toml``, when the
package marker, ``py.typed`` or the server module is missing, or when the wheel
carries tests, caches, dotenv files, the lockfile or scripts. Only the wheel is
inspected; the sdist is not checked here.

Generic wheel inspection, metadata checks and forbidden-entry patterns come
from the exact-pinned ``quoin-devtools`` package; Ampy3 keeps its project/dist
paths, package identity, required server entry and operator-facing CLI output
and exit codes.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

from quoin_devtools.client import (
    DistributionSpec,
    spec_from_pyproject,
)
from quoin_devtools.client import (
    check_distributions as shared_check_distributions,
)

PROJECT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_DIR / "dist"
PACKAGE = "ampy3_mcp"
_REQUIRED_WHEEL_ENTRIES = ("ampy3_mcp/server.py",)


def build_spec(project_dir: Path) -> DistributionSpec:
    """Build the ampy3-mcp wheel policy from ``pyproject.toml``."""
    return spec_from_pyproject(
        project_dir,
        package=PACKAGE,
        required_wheel_entries=_REQUIRED_WHEEL_ENTRIES,
        check_sdist=False,
    )


def check_distributions(project_dir: Path, dist_dir: Path) -> list[str]:
    return shared_check_distributions(dist_dir, build_spec(project_dir))


def main() -> int:
    problems = check_distributions(PROJECT_DIR, DIST_DIR)
    if problems:
        for problem in problems:
            print(f"wheel check failed: {problem}", file=sys.stderr)
        return 1
    wheel = next(DIST_DIR.glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        entry_count = len(archive.namelist())
    print(f"wheel OK: {wheel.name} ({entry_count} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
