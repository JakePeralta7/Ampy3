"""Snapshot the match confidence on sync-run track targets.

Revision ID: 006_snapshot_match_score
Revises: 005_drop_sync_run_track_mbids
Create Date: 2026-12-12 00:00:00.000000

``playlist_track_targets.match_score`` (003) recorded the winning match
confidence live, but the historical snapshot table had no equivalent
column, so run history/diff views could not show the score a match was
accepted with.  This mirrors 003's nullable ``match_score`` onto
``sync_run_track_targets``.

Existence-guarded like 005: fresh databases are created from current ORM
metadata (which already carries the column) and stamped at head, and
local SQLite migration tests apply the chain to databases that may not
have this table at all — both skip instead of failing.
"""

import sqlalchemy as sa

from alembic import op

revision = "006_snapshot_match_score"
down_revision = "005_drop_sync_run_track_mbids"
branch_labels = None
depends_on = None

_TABLE = "sync_run_track_targets"
_COLUMN = "match_score"


def _existing_columns() -> set[str] | None:
    """Return the table's column names, or ``None`` when the table is absent."""
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    if existing is None or _COLUMN in existing:
        return
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.Float(), nullable=True))


def downgrade() -> None:
    existing = _existing_columns()
    if existing is None or _COLUMN not in existing:
        return
    op.drop_column(_TABLE, _COLUMN)
