"""Add uniqueness for playlist positions and active sync runs.

Revision ID: 002_sync_row_uniqueness
Revises: 001_orm_schema_baseline
Create Date: 2026-12-01 00:00:00.000000

Both constraints are added *after* de-duplicating existing rows, because the
application could produce duplicates before the constraints existed:

* ``playlist_tracks(sync_id, position)`` — a second concurrent fetch inserted a
  competing row for the same position. The survivor is the row with the most
  matched targets (so match data is not thrown away), then the lowest id.
* active ``sync_runs(sync_id, target_id, execution_id)`` — checked-then-inserted
  by the pipeline. The newest active row survives; terminal rows are excluded
  from the constraint so retries can still create a new attempt.

Run the upgrade against a copy of a populated database before deploying.
"""

import sqlalchemy as sa

from alembic import op

revision = "002_sync_row_uniqueness"
down_revision = "001_orm_schema_baseline"
branch_labels = None
depends_on = None


_DEDUPE_PLAYLIST_TRACKS = """
WITH ranked AS (
    SELECT
        pt.id,
        ROW_NUMBER() OVER (
            PARTITION BY pt.sync_id, pt.position
            ORDER BY (
                SELECT COUNT(*)
                FROM playlist_track_targets t
                WHERE t.playlist_track_id = pt.id
            ) DESC,
            pt.id ASC
        ) AS rn
    FROM playlist_tracks pt
)
DELETE FROM playlist_tracks
WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
"""

_DEDUPE_ACTIVE_SYNC_RUNS = """
WITH ranked AS (
    SELECT
        id,
        ROW_NUMBER() OVER (
            PARTITION BY sync_id, target_id, execution_id
            ORDER BY created_at DESC NULLS LAST, id DESC
        ) AS rn
    FROM sync_runs
    WHERE status IN ('running', 'pending') AND execution_id IS NOT NULL
)
DELETE FROM sync_runs
WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
"""


def upgrade() -> None:
    op.execute(_DEDUPE_PLAYLIST_TRACKS)
    op.execute(_DEDUPE_ACTIVE_SYNC_RUNS)

    op.create_unique_constraint(
        "uq_playlist_track_position",
        "playlist_tracks",
        ["sync_id", "position"],
    )
    op.create_index(
        "ix_playlist_tracks_sync_item",
        "playlist_tracks",
        ["sync_id", "item_id"],
    )
    op.create_index(
        "uq_sync_run_active_execution",
        "sync_runs",
        ["sync_id", "target_id", "execution_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('running', 'pending') AND execution_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_sync_run_active_execution", table_name="sync_runs")
    op.drop_index("ix_playlist_tracks_sync_item", table_name="playlist_tracks")
    op.drop_constraint("uq_playlist_track_position", "playlist_tracks", type_="unique")
