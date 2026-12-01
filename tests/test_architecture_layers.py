"""Architecture guardrails: keep layer dependencies pointing downward.

The API layer is the HTTP edge; it must not reach into the database directly
or depend on the service layer in reverse. These checks are deliberately
cheap (source scans) so they can run in every test invocation.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "app"

API_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+(src\.app\.api(?:\.[A-Za-z0-9_.]+)?)",
    re.MULTILINE,
)

DB_ACCESS_TOKENS = (
    "AsyncSessionLocal",
    ".execute(",
    ".commit(",
    ".flush(",
    ".delete(",
    "select(",
    "insert(",
    "update(",
)

# Files that still reach into the database from the HTTP layer. The list may
# only shrink: removing an entry requires fixing the file, and a new entry is a
# regression. Empty means every API module goes through a service.
KNOWN_DB_VIOLATIONS: set[str] = set()


def _python_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _id(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _api_imports(path: Path) -> list[str]:
    return API_IMPORT_RE.findall(path.read_text(encoding="utf-8"))


def _without_decorators(text: str) -> str:
    """Drop ``@router.<verb>(...)`` lines so routing verbs are not mistaken for queries."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("@"))


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_import_api(path: Path) -> None:
    """Services are below the API layer and must not depend on it."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_raise_http_exceptions(path: Path) -> None:
    """Services raise domain errors; only the API layer knows about HTTP."""
    offenders = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("raise HTTPException")
    ]

    assert not offenders, (
        f"{path.relative_to(ROOT)} raises HTTPException: {offenders}. "
        "Raise a src.app.core.errors.AppError instead."
    )


@pytest.mark.parametrize("path", _python_files(SRC / "core"), ids=_id)
def test_core_does_not_import_api(path: Path) -> None:
    """Core domain logic must not depend on HTTP handlers."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "api"), ids=_id)
def test_other_api_packages_have_no_direct_db_access(path: Path) -> None:
    """Every API module is a thin wrapper over the service layer.

    ``api/syncs`` is checked separately; this covers the rest of ``api/`` and is
    newline-tolerant for the files still on the allowlist.
    """
    relative = _id(path)
    text = _without_decorators(path.read_text(encoding="utf-8"))
    offenders = [token for token in DB_ACCESS_TOKENS if token in text]

    if relative in KNOWN_DB_VIOLATIONS:
        # Documented debt: assert it is still debt, so the entry can be removed
        # as soon as the file is fixed (an entry never silently outlives it).
        assert offenders, (
            f"{relative} no longer accesses the DB — remove it from KNOWN_DB_VIOLATIONS"
        )
        return

    assert not offenders, (
        f"{relative} accesses the DB directly: {offenders}. Move the query into a "
        "service; the allowlist may only shrink."
    )
