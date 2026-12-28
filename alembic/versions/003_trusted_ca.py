"""Trusted CA certificate store.

Revision ID: 003_trusted_ca
Revises: 002_lidarr_integration
Create Date: 2026-12-28 00:00:00.000000

Forward-only expand migration: adds the operator-managed trusted custom CA
table. No existing table is altered or dropped.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "003_trusted_ca"
down_revision = "002_lidarr_integration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trusted_cas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_trusted_cas_fingerprint",
        "trusted_cas",
        ["fingerprint"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_trusted_cas_fingerprint", table_name="trusted_cas")
    op.drop_table("trusted_cas")
