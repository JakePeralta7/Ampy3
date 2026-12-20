"""Create the API-token table for bearer access.

Revision ID: 010_api_tokens
Revises: 009_dispatch_integration
Create Date: 2026-12-20 00:00:00.000000

Hashed, scoped, expiring, revocable tokens bound to the single owner
identity (owner_plex_user_id at mint time). Only the SHA-256 hex digest is
stored -- never the plaintext -- with a unique constraint for lookup.
Existence-guarded like 005-009: fresh databases are created from current
ORM metadata (which already carries the table) and stamped at head, and
local SQLite migration tests apply the chain to databases without it.
JSON compiles to JSONB on PostgreSQL and plain JSON on SQLite.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "010_api_tokens"
down_revision = "009_dispatch_integration"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _has_table(name: str) -> bool:
    return name in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _has_table("api_tokens"):
        return
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", _JSON, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
    )
    op.create_index("ix_api_tokens_owner_id", "api_tokens", ["owner_id"])
    op.create_index("ix_api_tokens_expires_at", "api_tokens", ["expires_at"])


def downgrade() -> None:
    if _has_table("api_tokens"):
        op.drop_table("api_tokens")
