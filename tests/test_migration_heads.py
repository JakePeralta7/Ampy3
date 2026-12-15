"""Service-free single-head guard for the Alembic revision graph.

Revision history must stay linear so ``alembic upgrade head`` resolves
exactly one head. The second test builds a temporary two-head tree to prove
the guard fails for a divergent graph without committing an extra revision.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _heads(script_location: Path) -> list[str]:
    cfg = Config()
    cfg.set_main_option("script_location", str(script_location))
    return list(ScriptDirectory.from_config(cfg).get_heads())


def assert_single_head(script_location: Path) -> None:
    heads = _heads(script_location)
    assert len(heads) == 1, f"Expected exactly one Alembic head, found {len(heads)}: {heads}"


def test_alembic_history_has_single_head() -> None:
    assert_single_head(_REPO_ROOT / "alembic")


def test_single_head_guard_fails_for_two_head_tree(tmp_path: Path) -> None:
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0001_base.py").write_text("revision = '0001_base'\ndown_revision = None\n")
    (versions / "0002_branch_a.py").write_text(
        "revision = '0002_branch_a'\ndown_revision = '0001_base'\n"
    )
    (versions / "0002_branch_b.py").write_text(
        "revision = '0002_branch_b'\ndown_revision = '0001_base'\n"
    )
    assert len(_heads(tmp_path)) == 2
    with pytest.raises(AssertionError, match="Expected exactly one Alembic head"):
        assert_single_head(tmp_path)
