"""Add the sync_runs latest-per-target index.

Revision ID: 008_sync_run_latest_index
Revises: 007_source_isrc
Create Date: 2026-12-12 01:00:00.000000

Latest-run-per-target queries (``FinalizePhase._update_stats``, the sync
pipeline status endpoint, retention) partition by ``target_id`` and order
by ``created_at DESC, id DESC`` within a sync. The index
``ix_sync_runs_sync_target_created`` on ``(sync_id, target_id,
created_at DESC, id DESC)`` serves those lookups directly instead of
loading every run row for the sync into Python.

Existence-guarded like 005-007: fresh databases are created from current
ORM metadata (which already carries the index) and stamped at head, and
local SQLite migration tests apply the chain to databases whose
``sync_runs`` table may already carry the index from ``create_all`` —
both skip instead of failing.
"""

import sqlalchemy as sa

from alembic import op

revision = "008_sync_run_latest_index"
down_revision = "007_source_isrc"
branch_labels = None
depends_on = None

_TABLE = "sync_runs"
_INDEX = "ix_sync_runs_sync_target_created"


def _index_exists() -> bool | None:
    """Return whether the index exists, or ``None`` when the table is absent."""
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None
    return any(index["name"] == _INDEX for index in inspector.get_indexes(_TABLE))


def upgrade() -> None:
    # Skip when the table is absent (None) or the index already exists
    # (databases created from ORM metadata); create only when the table
    # exists and the index does not (False).
    if _index_exists() is not False:
        return
    op.create_index(
        _INDEX,
        _TABLE,
        ["sync_id", "target_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )


def downgrade() -> None:
    if _index_exists():
        op.drop_index(_INDEX, table_name=_TABLE)
