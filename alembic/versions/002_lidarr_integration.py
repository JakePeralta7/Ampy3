"""Lidarr global integration tracking tables.

Revision ID: 002_lidarr_integration
Revises: 001_orm_schema_baseline
Create Date: 2026-12-28 00:00:00.000000

Forward-only expand migration: adds the local Lidarr artist-add tracking and
durable run outbox tables. No existing table is altered or dropped.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "002_lidarr_integration"
down_revision = "001_orm_schema_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lidarr_artist_add",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("artist_key", sa.String(length=255), nullable=False),
        sa.Column("artist_display", sa.String(length=255), nullable=False),
        sa.Column("foreign_artist_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_summary", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["integration_connection.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connection_id",
            "foreign_artist_id",
            name="uq_lidarr_artist_add_foreign_id",
        ),
    )
    op.create_table(
        "lidarr_add_run",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("skipped", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_summary", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["integration_connection.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lidarr_add_run_connection_state",
        "lidarr_add_run",
        ["connection_id", "state"],
        unique=False,
    )
    op.create_index(
        "uq_lidarr_add_run_open_connection",
        "lidarr_add_run",
        ["connection_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('pending', 'in_flight')"),
        sqlite_where=sa.text("state IN ('pending', 'in_flight')"),
    )
    op.create_table(
        "lidarr_add_attempt",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("foreign_artist_id", sa.String(length=64), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["integration_connection.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lidarr_add_attempt_connection_time",
        "lidarr_add_attempt",
        ["connection_id", "attempted_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_lidarr_add_attempt_connection_time", table_name="lidarr_add_attempt")
    op.drop_table("lidarr_add_attempt")
    op.drop_index("uq_lidarr_add_run_open_connection", table_name="lidarr_add_run")
    op.drop_index("ix_lidarr_add_run_connection_state", table_name="lidarr_add_run")
    op.drop_table("lidarr_add_run")
    op.drop_table("lidarr_artist_add")
