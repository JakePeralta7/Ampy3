"""Check the built wheel's shape before it is ever published.

Run after ``uv build --no-sources`` (the CI and verify.py step order). Fails
when there is not exactly one wheel, when the distribution name or version
does not match ``pyproject.toml``, when ``py.typed`` or the generated models
are missing, or when the wheel carries tests, caches, dotenv files, the
lockfile or the scripts directory.
"""

from __future__ import annotations

import re
import sys
import tomllib
import zipfile
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_DIR / "dist"
_REQUIRED = (
    "ampy3_client/__init__.py",
    "ampy3_client/py.typed",
    "ampy3_client/models/_generated.py",
)
_FORBIDDEN = re.compile(r"(^|/)(tests?|scripts|__pycache__)(/|$)|[.]env|uv[.]lock|[.]venv")


def main() -> int:
    pyproject = tomllib.loads((PROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    expected_name = pyproject["project"]["name"]
    expected_version = pyproject["project"]["version"]

    wheels = sorted(DIST_DIR.glob("*.whl"))
    if len(wheels) != 1:
        print(f"expected exactly one wheel in {DIST_DIR}, found {len(wheels)}", file=sys.stderr)
        return 1
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = _metadata(archive)

    problems: list[str] = []
    missing = [name for name in _REQUIRED if name not in names]
    if missing:
        problems.append(f"missing required entries: {missing}")
    forbidden = [name for name in names if _FORBIDDEN.search(name)]
    if forbidden:
        problems.append(f"forbidden entries: {forbidden}")
    if metadata.get("Name") != expected_name:
        problems.append(f"wheel Name is {metadata.get('Name')!r}, expected {expected_name!r}")
    if metadata.get("Version") != expected_version:
        problems.append(
            f"wheel Version is {metadata.get('Version')!r}, expected {expected_version!r}"
        )

    if problems:
        for problem in problems:
            print(f"wheel check failed: {problem}", file=sys.stderr)
        return 1
    print(f"wheel OK: {wheel.name} ({len(names)} entries)")
    return 0


def _metadata(archive: zipfile.ZipFile) -> dict[str, str]:
    metadata_name = next(
        (name for name in archive.namelist() if name.endswith(".dist-info/METADATA")), None
    )
    if metadata_name is None:
        return {}
    metadata: dict[str, str] = {}
    for line in archive.read(metadata_name).decode("utf-8", errors="replace").splitlines():
        key, separator, value = line.partition(": ")
        if separator and key in {"Name", "Version"}:
            metadata[key] = value
    return metadata


if __name__ == "__main__":
    raise SystemExit(main())
