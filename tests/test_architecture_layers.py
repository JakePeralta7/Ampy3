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
    "session.execute(",
    "session.add(",
    "session.commit(",
    "session.flush(",
    "session.delete(",
    "sqlalchemy",
)


def _python_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _id(path: Path) -> str:
    return str(path.relative_to(SRC))


def _api_imports(path: Path) -> list[str]:
    return API_IMPORT_RE.findall(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_import_api(path: Path) -> None:
    """Services are below the API layer and must not depend on it."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "core"), ids=_id)
def test_core_does_not_import_api(path: Path) -> None:
    """Core domain logic must not depend on HTTP handlers."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "api" / "syncs"), ids=_id)
def test_syncs_api_has_no_direct_db_access(path: Path) -> None:
    """The syncs endpoints are thin wrappers over SyncService.

    Keeping SQLAlchemy and session management out of this package prevents the
    duplication that the service extraction removed from coming back.
    """
    text = path.read_text(encoding="utf-8")
    offenders = [token for token in DB_ACCESS_TOKENS if token in text]
    assert not offenders, f"{path.relative_to(ROOT)} accesses the DB directly: {offenders}"
