#!/usr/bin/env python
"""Bump the shared Ampy3 release version in every location where it is defined.

Ampy3, ``ampy3-client`` and ``ampy3-mcp`` ship one shared version. The
``version`` under ``[project]`` in the root pyproject.toml is the source of
truth; a bump rewrites every location to match it:

    pyproject.toml                              [project] version (canonical)
    app/__init__.py                             __version__
    web/package.json                            version
    clients/python/pyproject.toml               [project] version (ampy3-client)
    mcp/ampy3-mcp/pyproject.toml                [project] version (ampy3-mcp)
    mcp/ampy3-mcp/pyproject.toml                "ampy3-client==<version>" pin

After bumping, refresh the locks, exports and generated OpenAPI snapshot (this
script never runs uv, git or other tools):

    uv lock                                     # root, clients/python, mcp/ampy3-mcp
    python tools/export_openapi.py              # refresh contracts/openapi-v1.json info.version
    regenerate requirements.lock and requirements-dev.lock exports at the root
    pnpm run gen:api                            # in web/, only if generated types change

The bumped version must be higher than every existing release tag.

Usage:
    python tools/bump_version.py 0.2.0     # Set an explicit version (X.Y.Z)
    python tools/bump_version.py minor     # Increment major | minor | patch
    python tools/bump_version.py check     # Verify all locations agree; edit nothing

No git commit or tag is created.
"""

import os
import re
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

VERSION_PATHS = {
    "pyproject.toml": REPO_ROOT / "pyproject.toml",
    "__init__.py": REPO_ROOT / "app" / "__init__.py",
    "package.json": REPO_ROOT / "web" / "package.json",
    "mcp/ampy3-mcp/pyproject.toml": REPO_ROOT / "mcp" / "ampy3-mcp" / "pyproject.toml",
    "mcp/ampy3-mcp/pyproject.toml (ampy3-client pin)": (
        REPO_ROOT / "mcp" / "ampy3-mcp" / "pyproject.toml"
    ),
    "clients/python/pyproject.toml": REPO_ROOT / "clients" / "python" / "pyproject.toml",
}

VERSION_PATTERNS = {
    "pyproject.toml": r'^version\s*=\s*"(?P<version>[^"]+)"',
    "__init__.py": r'^__version__\s*=\s*"(?P<version>[^"]+)"',
    "package.json": r'^\s*"version"\s*:\s*"(?P<version>[^"]+)"',
    "mcp/ampy3-mcp/pyproject.toml": r'^version\s*=\s*"(?P<version>[^"]+)"',
    "mcp/ampy3-mcp/pyproject.toml (ampy3-client pin)": (r'^\s*"ampy3-client==(?P<version>[^"]+)"'),
    "clients/python/pyproject.toml": r'^version\s*=\s*"(?P<version>[^"]+)"',
}

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

USAGE = (
    f"Usage: python tools/{Path(__file__).name} 0.2.0 | major | minor | patch | check"
    "  (shared app/client/mcp version)"
)


def read_current(name: str) -> str | None:
    path = VERSION_PATHS[name]
    text = path.read_text(encoding="utf-8")
    match = re.search(VERSION_PATTERNS[name], text, re.MULTILINE)
    return match.group("version") if match else None


def atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically (temp file in the same directory +
    ``os.replace``), preserving the file's previous permission bits.

    A crash or I/O error mid-write can then never leave a truncated version
    file behind: readers see either the complete old contents or the
    complete new contents.
    """
    try:
        mode = path.stat().st_mode
    except OSError:
        mode = None
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _replace_version(text: str, name: str, version: str) -> str:
    match = re.search(VERSION_PATTERNS[name], text, re.MULTILINE)
    if match is None:
        raise RuntimeError(
            f"Could not locate the version field for {name} in {VERSION_PATHS[name]}"
        )
    start, end = match.span("version")
    return f"{text[:start]}{version}{text[end:]}"


def _render_version(name: str, version: str) -> tuple[str, str]:
    """Return ``(current_text, new_text)`` for *name* with *version* applied."""
    path = VERSION_PATHS[name]
    text = path.read_text(encoding="utf-8")
    return text, _replace_version(text, name, version)


def _grouped_targets() -> dict[Path, list[str]]:
    """Group version targets by physical file, preserving insertion order.

    ``mcp/ampy3-mcp/pyproject.toml`` carries two targets (the project version
    and its exact ``ampy3-client`` pin); both are rendered and written in one
    atomic file write so the file can never be left half-updated.
    """
    grouped: dict[Path, list[str]] = {}
    for name, path in VERSION_PATHS.items():
        grouped.setdefault(path, []).append(name)
    return grouped


def write_version(name: str, version: str) -> None:
    path = VERSION_PATHS[name]
    names = _grouped_targets()[path]
    text = path.read_text(encoding="utf-8")
    rendered = text
    for target in names:
        rendered = _replace_version(rendered, target, version)
    atomic_write(path, rendered)


def increment(current: str, part: str) -> str:
    major, minor, patch = (int(piece) for piece in current.split("."))
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    return f"{major}.{minor}.{patch}"


def verify(version: str) -> bool:
    ok = True
    width = max(len(name) for name in VERSION_PATHS)
    for name in VERSION_PATHS:
        value = read_current(name)
        matches = value == version
        ok = ok and matches
        marker = "OK" if matches else "MISMATCH"
        print(f"  {name:<{width}} {value or 'MISSING':<12} {marker}")
    return ok


def check() -> None:
    current = read_current("pyproject.toml")
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)
    print(f"Canonical version: {current}")
    if not verify(current):
        sys.exit(1)


def bump(raw: str) -> None:
    current = read_current("pyproject.toml")
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)

    if raw in ("major", "minor", "patch"):
        new = increment(current, raw)
    elif VERSION_RE.match(raw):
        new = raw
    else:
        print(f"Invalid version {raw!r}: expected X.Y.Z or major|minor|patch.")
        sys.exit(1)

    if new == current:
        print(f"Version is already {current}; nothing to change.")
        return

    print(f"Bumping version {current} -> {new}")
    # Render every file first, then write each unique file atomically. If a
    # write fails part-way, roll the already-written files back to their
    # previous contents so a crashed bump never leaves the shared locations
    # split between the old and new versions (including the mcp file's
    # version + ampy3-client pin, which share one atomic write).
    previous_by_name = {name: read_current(name) for name in VERSION_PATHS}
    files = _grouped_targets()
    previous_contents: dict[Path, str] = {}
    rendered: dict[Path, str] = {}
    for path, names in files.items():
        text = path.read_text(encoding="utf-8")
        updated = text
        for name in names:
            updated = _replace_version(updated, name, new)
        previous_contents[path] = text
        rendered[path] = updated

    width = max(len(name) for name in VERSION_PATHS)
    written: list[Path] = []
    try:
        for path, names in files.items():
            atomic_write(path, rendered[path])
            written.append(path)
            for name in names:
                print(f"  {name:<{width}} {previous_by_name[name]} -> {new}")
    except BaseException:
        for path in written:
            with suppress(OSError):
                atomic_write(path, previous_contents[path])
        raise

    print("Verifying...")
    if not verify(new):
        print(f"ERROR: not all locations were updated to {new}")
        sys.exit(1)
    print("Done.")
    print(
        "Next: run `uv lock` in the root, clients/python and mcp/ampy3-mcp, "
        "regenerate the root requirements.lock/requirements-dev.lock exports, "
        "and run `python tools/export_openapi.py` to refresh "
        "contracts/openapi-v1.json."
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(USAGE)
        sys.exit(1)
    try:
        check() if sys.argv[1] == "check" else bump(sys.argv[1])
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)
