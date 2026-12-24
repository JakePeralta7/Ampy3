"""Check the built wheel and sdist shape before they are ever published.

Run after ``uv build --no-sources`` (the CI and verify.py step order). Fails
when there is not exactly one wheel or one sdist, when either distribution
name or version does not match ``pyproject.toml``, when ``py.typed`` or the
generated models are missing, when the wheel carries tests, caches, dotenv
files, the lockfile or the scripts directory, or when the sdist uses GNU tar
headers instead of POSIX/pax headers.
"""

from __future__ import annotations

import gzip
import re
import sys
import tarfile
import tomllib
import zipfile
import zlib
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_DIR / "dist"
_REQUIRED = (
    "ampy3_client/__init__.py",
    "ampy3_client/py.typed",
    "ampy3_client/models/_generated.py",
)
_FORBIDDEN = re.compile(r"(^|/)(tests?|scripts|__pycache__)(/|$)|[.]env|uv[.]lock|[.]venv")
_GNU_TAR_MAGIC = b"ustar  \x00"
_POSIX_TAR_MAGIC = b"ustar\x0000"
_PAX_TYPEFLAGS = (b"x", b"g")


def check_distributions(project_dir: Path, dist_dir: Path) -> list[str]:
    pyproject = tomllib.loads((project_dir / "pyproject.toml").read_text(encoding="utf-8"))
    expected_name = pyproject["project"]["name"]
    expected_version = pyproject["project"]["version"]

    problems: list[str] = []
    wheels = sorted(dist_dir.glob("*.whl"))
    if len(wheels) != 1:
        problems.append(f"expected exactly one wheel in {dist_dir}, found {len(wheels)}")
    else:
        problems.extend(_check_wheel(wheels[0], expected_name, expected_version))

    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(sdists) != 1:
        problems.append(f"expected exactly one sdist in {dist_dir}, found {len(sdists)}")
    else:
        sdist = sdists[0]
        expected_sdist = _sdist_filename(expected_name, expected_version)
        if sdist.name != expected_sdist:
            problems.append(f"sdist filename is {sdist.name!r}, expected {expected_sdist!r}")
        problems.extend(_check_sdist_headers(sdist))
    return problems


def _sdist_filename(name: str, version: str) -> str:
    normalized = re.sub(r"[-_.]+", "_", name).lower()
    return f"{normalized}-{version}.tar.gz"


def _check_wheel(wheel: Path, expected_name: str, expected_version: str) -> list[str]:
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
    return problems


def _check_sdist_headers(sdist: Path) -> list[str]:
    problems: list[str] = []
    try:
        with gzip.open(sdist, "rb") as archive:
            header = archive.read(512)
    except (OSError, EOFError, zlib.error) as error:
        return [f"sdist {sdist.name} is not a readable gzip archive: {error}"]

    if len(header) < 512:
        problems.append(f"sdist {sdist.name} has a truncated tar header")
    else:
        typeflag = header[156:157]
        magic = header[257:265]
        if magic == _GNU_TAR_MAGIC:
            problems.append(
                f"sdist {sdist.name} uses GNU tar headers (magic {magic!r}); "
                "POSIX/pax headers are required"
            )
        elif magic != _POSIX_TAR_MAGIC and typeflag not in _PAX_TYPEFLAGS:
            problems.append(
                f"sdist {sdist.name} does not use POSIX/pax tar headers "
                f"(magic {magic!r}, typeflag {typeflag!r})"
            )

    try:
        with tarfile.open(sdist, mode="r:gz") as archive:
            if not archive.getmembers():
                problems.append(f"sdist {sdist.name} contains no members")
    except (OSError, EOFError, tarfile.TarError) as error:
        problems.append(f"sdist {sdist.name} is not a readable tar.gz archive: {error}")
    return problems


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
