"""Add source_isrc to playlist_tracks and sync_run_tracks.

Revision ID: 007_source_isrc
Revises: 006_snapshot_match_score
Create Date: 2026-12-12 00:00:00.000000

The Deezer source exposes each track's ISRC, and the matcher gained an
exact-ID fast path (Task 12) that needs that identifier to survive from
fetch/persist time to match time. ``TrackColumns`` is shared by
``playlist_tracks`` and ``sync_run_tracks``, so both tables gain the
nullable column here.

Existence-guarded like 005/006: fresh databases are created from current
ORM metadata (which already carries the column) and stamped at head, and
local SQLite migration tests apply the chain to databases that may not
have these tables at all — both skip instead of failing.
"""

import sqlalchemy as sa

from alembic import op

revision = "007_source_isrc"
down_revision = "006_snapshot_match_score"
branch_labels = None
depends_on = None

_TABLES = ("playlist_tracks", "sync_run_tracks")
_COLUMN = "source_isrc"


def _existing_columns(table: str) -> set[str] | None:
    """Return the table's column names, or ``None`` when the table is absent."""
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    for table in _TABLES:
        existing = _existing_columns(table)
        if existing is None or _COLUMN in existing:
            continue
        op.add_column(table, sa.Column(_COLUMN, sa.String(length=32), nullable=True))


def downgrade() -> None:
    for table in _TABLES:
        existing = _existing_columns(table)
        if existing is None or _COLUMN not in existing:
            continue
        op.drop_column(table, _COLUMN)
