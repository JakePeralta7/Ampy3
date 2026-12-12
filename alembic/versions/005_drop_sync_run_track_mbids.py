"""Drop the unused source MusicBrainz ID columns from sync run tracks.

Revision ID: 005_drop_sync_run_track_mbids
Revises: 004_drop_mbid_columns
Create Date: 2026-12-12 00:00:00.000000

004 dropped the MBID columns from ``playlist_tracks`` but left the copies on
``sync_run_tracks``. Fresh databases are created from current ORM metadata
(which has neither), so this upgrade is existence-guarded: databases already
at the current schema (e.g. restamped after an unknown-revision recovery, or
fresh ``create_all`` databases that were stamped at 004) skip columns that
are already gone instead of failing. The downgrade is guarded likewise.
"""

import sqlalchemy as sa

from alembic import op

revision = "005_drop_sync_run_track_mbids"
down_revision = "004_drop_mbid_columns"
branch_labels = None
depends_on = None

_TABLE = "sync_run_tracks"
_COLUMNS = ("source_mbid", "source_artist_mbid", "source_album_mbid")


def _existing_columns() -> set[str] | None:
    """Return the table's column names, or ``None`` when the table is absent."""
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing_columns()
    if existing is None:
        return
    for column in _COLUMNS:
        if column in existing:
            op.drop_column(_TABLE, column)


def downgrade() -> None:
    existing = _existing_columns()
    if existing is None:
        return
    for column in _COLUMNS:
        if column not in existing:
            op.add_column(
                _TABLE,
                sa.Column(column, sa.String(length=36), nullable=True),
            )
