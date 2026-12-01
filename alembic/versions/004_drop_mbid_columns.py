"""Drop the unused source MusicBrainz ID columns.

Revision ID: 004_drop_mbid_columns
Revises: 003_match_confidence
Create Date: 2026-12-01 00:00:00.000000

Matching is string-based: sources never supplied these IDs (every row was
NULL), and nothing read them once MBID matching was removed.
"""

import sqlalchemy as sa

from alembic import op

revision = "004_drop_mbid_columns"
down_revision = "003_match_confidence"
branch_labels = None
depends_on = None

_COLUMNS = ("source_mbid", "source_artist_mbid", "source_album_mbid")


def upgrade() -> None:
    for column in _COLUMNS:
        op.drop_column("playlist_tracks", column)


def downgrade() -> None:
    for column in _COLUMNS:
        op.add_column(
            "playlist_tracks",
            sa.Column(column, sa.String(length=36), nullable=True),
        )
