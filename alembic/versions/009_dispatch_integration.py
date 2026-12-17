"""Create the Dispatch integration persistence tables.

Revision ID: 009_dispatch_integration
Revises: 008_sync_run_latest_index
Create Date: 2026-12-17 00:00:00.000000

Four standalone tables (no cross-app foreign keys; Dispatch ids are plain
integers): the per-target connection with encrypted write-only secrets, the
managed artist tasks, the per-track reconcile pointers, and the durable
delivery outbox.

Existence-guarded like 005-008: fresh databases are created from current ORM
metadata (which already carries these tables) and stamped at head, and local
SQLite migration tests apply the chain to databases without them. ``JSON``
compiles to JSONB on PostgreSQL and plain JSON on SQLite so the same chain
runs in both harnesses; timestamps are ``timestamptz`` on PostgreSQL.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "009_dispatch_integration"
down_revision = "008_sync_run_latest_index"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
_ACTIVE_STATES = "state IN ('active', 'failed', 'operator_owned')"


def _has_table(name: str) -> bool:
    return name in sa.inspect(op.get_bind()).get_table_names()


def _timestamps() -> list[sa.Column]:
    return [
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
    ]


def upgrade() -> None:
    if not _has_table("integration_connection"):
        op.create_table(
            "integration_connection",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("integration_id", sa.String(length=64), nullable=False),
            sa.Column("target_id", sa.String(length=50), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("auto_push", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("config", _JSON, nullable=False, server_default=sa.text("'{}'")),
            sa.Column("secrets", _JSON, nullable=False, server_default=sa.text("'{}'")),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("state", sa.String(length=32), nullable=False, server_default="ok"),
            sa.Column("created_by", sa.String(length=64), nullable=False),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error_code", sa.String(length=64), nullable=True),
            sa.Column("last_error_summary", sa.Text(), nullable=True),
            *_timestamps(),
            sa.UniqueConstraint(
                "integration_id", "target_id", name="uq_integration_connection_target"
            ),
        )

    if not _has_table("dispatch_artist_task"):
        op.create_table(
            "dispatch_artist_task",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "connection_id",
                sa.Integer(),
                sa.ForeignKey("integration_connection.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("artist_key", sa.String(length=255), nullable=False),
            sa.Column("artist_display", sa.String(length=255), nullable=False),
            sa.Column("episode", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("dispatch_task_id", sa.Integer(), nullable=False),
            sa.Column("dispatch_task_key", sa.String(length=64), nullable=True),
            sa.Column("last_status_id", sa.Integer(), nullable=True),
            sa.Column("last_status_category", sa.String(length=16), nullable=True),
            sa.Column("last_task_version", sa.Integer(), nullable=True),
            sa.Column("content_hash", sa.String(length=64), nullable=True),
            sa.Column("state", sa.String(length=32), nullable=False),
            sa.Column("listed_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("correlation_id", sa.String(length=64), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            *_timestamps(),
        )
        op.create_index(
            "uq_dispatch_artist_task_active",
            "dispatch_artist_task",
            ["connection_id", "project_id", "artist_key"],
            unique=True,
            postgresql_where=sa.text(_ACTIVE_STATES),
            sqlite_where=sa.text(_ACTIVE_STATES),
        )

    if not _has_table("dispatch_track_pointer"):
        op.create_table(
            "dispatch_track_pointer",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "connection_id",
                sa.Integer(),
                sa.ForeignKey("integration_connection.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("sync_id", sa.Integer(), nullable=False),
            sa.Column("track_key", sa.String(length=128), nullable=False),
            sa.Column("artist_key", sa.String(length=255), nullable=False),
            sa.Column("artist_display", sa.String(length=255), nullable=False),
            sa.Column("track_metadata", _JSON, nullable=False, server_default=sa.text("'{}'")),
            sa.Column("state", sa.String(length=32), nullable=False),
            sa.Column("unmatched_run_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "parent_artist_task_id",
                sa.Integer(),
                sa.ForeignKey("dispatch_artist_task.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("dispatch_subtask_id", sa.Integer(), nullable=True),
            sa.Column("subtask_state", sa.String(length=32), nullable=True),
            sa.Column("subtask_decision_reason", sa.String(length=32), nullable=True),
            *_timestamps(),
            sa.UniqueConstraint(
                "connection_id", "sync_id", "track_key", name="uq_dispatch_track_pointer"
            ),
        )

    if not _has_table("dispatch_delivery"):
        op.create_table(
            "dispatch_delivery",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "connection_id",
                sa.Integer(),
                sa.ForeignKey("integration_connection.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("dedupe_key", sa.String(length=128), nullable=False),
            sa.Column("payload", _JSON, nullable=False, server_default=sa.text("'{}'")),
            sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("lease_token", sa.String(length=64), nullable=True),
            sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("correlation_id", sa.String(length=64), nullable=False),
            sa.Column("last_error_code", sa.String(length=64), nullable=True),
            sa.Column("last_error_summary", sa.Text(), nullable=True),
            *_timestamps(),
            sa.UniqueConstraint("dedupe_key", name="uq_dispatch_delivery_dedupe_key"),
        )


def downgrade() -> None:
    # Reverse dependency order; CASCADE would handle it, but an explicit
    # order keeps the SQLite harness working too.
    for table in (
        "dispatch_delivery",
        "dispatch_track_pointer",
        "dispatch_artist_task",
        "integration_connection",
    ):
        if _has_table(table):
            op.drop_table(table)
