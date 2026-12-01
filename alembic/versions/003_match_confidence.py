"""Persist the match confidence on each matched target track.

Revision ID: 003_match_confidence
Revises: 002_sync_row_uniqueness
Create Date: 2026-12-01 00:00:00.000000

Nullable column: older rows and MBID-exact matches have no score, and every
reader treats ``NULL`` as "unknown".
"""

import sqlalchemy as sa

from alembic import op

revision = "003_match_confidence"
down_revision = "002_sync_row_uniqueness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "playlist_track_targets",
        sa.Column("match_score", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("playlist_track_targets", "match_score")
