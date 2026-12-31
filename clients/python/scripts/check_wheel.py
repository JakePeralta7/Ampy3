"""Check the built wheel and sdist shape before they are ever published.

Run after ``uv build --no-sources`` (the CI and verify.py step order). Fails
when there is not exactly one wheel or one sdist, when either distribution
name or version does not match ``pyproject.toml``, when ``py.typed`` or the
generated models are missing, when the wheel carries tests, caches, dotenv
files, the lockfile or the scripts directory, or when the sdist uses GNU tar
headers instead of POSIX/pax headers.

Generic wheel/sdist shape inspection comes from the exact-pinned
``quoin-devtools`` package; Ampy3 keeps its project/dist paths, required
generated-model entry and operator-facing CLI output.
"""

from __future__ import annotations

import sys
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
PACKAGE = "ampy3_client"
_REQUIRED_WHEEL_ENTRIES = ("ampy3_client/models/_generated.py",)


def build_spec(project_dir: Path) -> DistributionSpec:
    """Build the Ampy3 distribution policy from ``pyproject.toml``."""
    return spec_from_pyproject(
        project_dir,
        package=PACKAGE,
        required_wheel_entries=_REQUIRED_WHEEL_ENTRIES,
        require_sdist_pax_headers=True,
    )


def check_distributions(project_dir: Path, dist_dir: Path) -> list[str]:
    return shared_check_distributions(dist_dir, build_spec(project_dir))


def main() -> int:
    problems = check_distributions(PROJECT_DIR, DIST_DIR)
    if problems:
        for problem in problems:
            print(f"distribution check failed: {problem}", file=sys.stderr)
        return 1
    wheel = next(DIST_DIR.glob("*.whl"))
    sdist = next(DIST_DIR.glob("*.tar.gz"))
    print(f"wheel OK: {wheel.name}; sdist OK: {sdist.name} (POSIX/pax headers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
