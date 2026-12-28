from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# JSONB on PostgreSQL (the deployment database); plain JSON on SQLite so the
# ORM metadata stays createable in the local test harness.
JsonB = JSONB().with_variant(JSON(), "sqlite")

# ─── Column Mixins ───────────────────────────────────────────────


class CreatedAtMixin:
    """Adds a ``created_at`` timestamp column (no index)."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TimestampMixin(CreatedAtMixin):
    """Adds ``created_at`` and ``updated_at`` timestamp columns."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TrackColumns:
    """Shared source columns for any table tracking a YouTube Music track."""

    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Source (YouTube Music) metadata
    source_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_artist: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_album: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    item_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Recording ISRC when the source provides one (e.g. Deezer tracks);
    # feeds the matcher's exact-ID fast path. Null for sources without one.
    source_isrc: Mapped[str | None] = mapped_column(String(32), nullable=True)


class MatchRule(TimestampMixin, Base):
    __tablename__ = "match_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    yaml_content: Mapped[str] = mapped_column(Text, nullable=False, default="")

    __table_args__ = (Index("ix_match_rules_active_priority", "is_active", "priority"),)

    def __repr__(self) -> str:
        return f"<MatchRule(id={self.id}, name={self.name}, priority={self.priority})>"


class ScheduleIntervalEnum(StrEnum):
    EVERY_6H = "every_6h"
    EVERY_12H = "every_12h"
    DAILY = "daily"
    WEEKLY = "weekly"
    EVERY_24H = "every_24h"


class PlaylistSourceEnum(StrEnum):
    YOUTUBE_MUSIC = "youtube_music"
    DEEZER = "deezer"


class ScheduledPlaylistSync(TimestampMixin, Base):
    __tablename__ = "scheduled_playlist_syncs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_sessions.plex_user_id"), nullable=False, index=True
    )
    execution_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source: Mapped[str] = mapped_column(
        String(50), default=PlaylistSourceEnum.YOUTUBE_MUSIC, nullable=False
    )
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    target_playlist_name: Mapped[str] = mapped_column(String(255), nullable=False)

    schedule_interval: Mapped[str] = mapped_column(
        String(50), default=ScheduleIntervalEnum.DAILY, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_sync_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    matched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    tracks: Mapped[list[PlaylistTrack]] = relationship(
        back_populates="sync", cascade="all, delete-orphan", order_by="PlaylistTrack.position"
    )
    schedule_targets: Mapped[list[ScheduleTarget]] = relationship(
        back_populates="sync", cascade="all, delete-orphan"
    )
    runs: Mapped[list[SyncRun]] = relationship(
        back_populates="sync", cascade="all, delete-orphan", order_by="SyncRun.created_at.desc()"
    )
    user: Mapped[UserSession] = relationship(back_populates="scheduled_syncs")

    __table_args__ = (
        # Defined by the ORM schema baseline: the uniqueness only applies to
        # ad-hoc rows that actually carry an idempotency key. Scheduled syncs
        # store the key on the schedule row itself, so their scope is the row
        # (one key per schedule) and they are deliberately not covered here —
        # otherwise the same client key could not be reused for a second
        # schedule.
        Index(
            "uq_sync_execution_per_user",
            "user_id",
            "execution_id",
            unique=True,
            postgresql_where=text("execution_id IS NOT NULL AND schedule_interval = 'once'"),
        ),
    )

    def __repr__(self) -> str:
        return f"<ScheduledPlaylistSync(id={self.id}, playlist={self.target_playlist_name})>"

    @property
    def target_ids(self) -> list[str]:
        """Computed from junction table — replaces former JSON column."""
        return [t.target_id for t in self.schedule_targets]

    @property
    def target_playlist_id(self) -> str | None:
        """Backward-compat: first target's playlist_id."""
        for t in self.schedule_targets:
            if t.playlist_id:
                return t.playlist_id
        return None


class ScheduleTarget(Base):
    """Junction table linking schedules to their target platforms with persisted playlist IDs."""

    __tablename__ = "schedule_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    sync_id: Mapped[int] = mapped_column(
        ForeignKey("scheduled_playlist_syncs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    playlist_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    sync: Mapped[ScheduledPlaylistSync] = relationship(back_populates="schedule_targets")

    __table_args__ = (UniqueConstraint("sync_id", "target_id", name="uq_schedule_target"),)

    def __repr__(self) -> str:
        return (
            f"<ScheduleTarget(id={self.id}, sync_id={self.sync_id}, "
            f"target_id='{self.target_id}', playlist_id='{self.playlist_id}')>"
        )


class PlaylistTrack(TrackColumns, CreatedAtMixin, Base):
    __tablename__ = "playlist_tracks"

    id: Mapped[int] = mapped_column(primary_key=True)
    sync_id: Mapped[int] = mapped_column(
        ForeignKey("scheduled_playlist_syncs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    sync: Mapped[ScheduledPlaylistSync] = relationship(back_populates="tracks")
    targets: Mapped[list[PlaylistTrackTarget]] = relationship(
        back_populates="playlist_track", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # A playlist has exactly one track per position. Without this, two
        # concurrent fetches for the same schedule insert competing rows and
        # the source listing silently doubles.
        UniqueConstraint("sync_id", "position", name="uq_playlist_track_position"),
        # The match loop looks tracks up by (sync_id, item_id) per track.
        Index("ix_playlist_tracks_sync_item", "sync_id", "item_id"),
    )

    def __repr__(self) -> str:
        return (
            f"<PlaylistTrack(id={self.id}, sync_id={self.sync_id}, source='{self.source_title}')>"
        )


class Config(Base):
    __tablename__ = "config"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<Config(key={self.key})>"


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    resource_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    def __repr__(self) -> str:
        return f"<AuditLog(id={self.id}, event_type={self.event_type})>"


class UserSession(CreatedAtMixin, Base):
    """Server-side session store. The cookie only carries a signed session ID."""

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plex_user_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    thumb: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    plex_token: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    scheduled_syncs: Mapped[list[ScheduledPlaylistSync]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class ApiToken(TimestampMixin, Base):
    """Hashed, scoped, expiring bearer token bound to the single owner.

    Only the SHA-256 hex digest of the plaintext is stored; the plaintext is
    shown once at mint time. owner_id is the owner_plex_user_id value at mint,
    compared on every request, so an ownership reset invalidates old tokens
    without a hook.
    """

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    scopes: Mapped[list[str]] = mapped_column(JsonB, default=list, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<ApiToken(id={self.id}, name='{self.name}', owner='{self.owner_id}')>"


class TrustedCA(CreatedAtMixin, Base):
    """An operator-managed custom certificate authority for outbound TLS.

    Rows are immutable after creation; ``content`` is canonical PEM and
    ``fingerprint`` is the SHA-256 of that canonical bundle. Certificates are
    public material, but ``__repr__`` never includes the content.
    """

    __tablename__ = "trusted_cas"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)

    def __repr__(self) -> str:
        return f"<TrustedCA(id={self.id}, name={self.name!r})>"


class SyncRun(CreatedAtMixin, Base):
    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    sync_id: Mapped[int] = mapped_column(
        ForeignKey("scheduled_playlist_syncs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="running", nullable=False)
    matched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    sync: Mapped[ScheduledPlaylistSync] = relationship(back_populates="runs")

    tracks: Mapped[list[SyncRunTrack]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="SyncRunTrack.position"
    )

    __table_args__ = (
        # At most one active run per (sync, target, execution). This is a
        # partial index on purpose: a retry after a failed run must be able to
        # create a new attempt with the same execution id, so terminal rows are
        # deliberately excluded.
        Index(
            "uq_sync_run_active_execution",
            "sync_id",
            "target_id",
            "execution_id",
            unique=True,
            postgresql_where=text("status IN ('running', 'pending') AND execution_id IS NOT NULL"),
        ),
        # Latest-run-per-target lookups (history stats, pipeline status,
        # retention guard) order by (created_at DESC, id DESC) within
        # (sync_id, target_id); this index serves them without a sort and
        # without loading the sync's whole run history.
        Index(
            "ix_sync_runs_sync_target_created",
            "sync_id",
            "target_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
    )

    def __repr__(self) -> str:
        return f"<SyncRun(id={self.id}, sync_id={self.sync_id}, matched={self.matched_count})>"


class SyncRunTrack(TrackColumns, Base):
    __tablename__ = "sync_run_tracks"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("sync_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    run: Mapped[SyncRun] = relationship(back_populates="tracks")
    targets: Mapped[list[SyncRunTrackTarget]] = relationship(
        back_populates="sync_run_track", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<SyncRunTrack(id={self.id}, run_id={self.run_id}, source='{self.source_title}')>"


class PlaylistTrackTarget(Base):
    """Per-target match data for a playlist track."""

    __tablename__ = "playlist_track_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    playlist_track_id: Mapped[int] = mapped_column(
        ForeignKey("playlist_tracks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    item_id: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    artist_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    album_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Confidence of the winning strategy (0..1); None for rows recorded
    # before scoring was persisted.
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    playlist_track: Mapped[PlaylistTrack] = relationship(back_populates="targets")

    __table_args__ = (
        UniqueConstraint("playlist_track_id", "target_id", name="uq_playlist_track_target"),
    )

    def __repr__(self) -> str:
        return (
            f"<PlaylistTrackTarget(id={self.id}, target={self.target_id}, "
            f"item_id='{self.item_id}')>"
        )


class SyncRunTrackTarget(Base):
    """Per-target match data for a sync run track (history)."""

    __tablename__ = "sync_run_track_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    sync_run_track_id: Mapped[int] = mapped_column(
        ForeignKey("sync_run_tracks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    item_id: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    artist_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    album_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Confidence of the winning strategy (0..1), snapshotted alongside the
    # match so history/diff views have score parity with the live
    # ``playlist_track_targets`` rows.  Nullable: older rows and
    # MBID-exact matches have no score.
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    sync_run_track: Mapped[SyncRunTrack] = relationship(back_populates="targets")

    __table_args__ = (
        UniqueConstraint("sync_run_track_id", "target_id", name="uq_sync_run_track_target"),
    )

    def __repr__(self) -> str:
        return (
            f"<SyncRunTrackTarget(id={self.id}, target={self.target_id}, item_id='{self.item_id}')>"
        )


# ─── Dispatch integration ────────────────────────────────────────
# The four tables behind the optional Dispatch integration. They never hold
# Dispatch's own records: Dispatch ids are plain integers (no cross-app FK),
# and ``integration_connection.secrets`` holds Fernet ciphertext only.


class IntegrationConnection(TimestampMixin, Base):
    """One configured connection between an Ampy3 target and an integration."""

    __tablename__ = "integration_connection"

    id: Mapped[int] = mapped_column(primary_key=True)
    integration_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(50), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_push: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Non-secret settings; declared sensitive keys live in ``secrets``.
    config: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    # Declared sensitive key -> Fernet ciphertext. Written only by
    # ``services.integration_service``.
    secrets: Mapped[dict[str, str]] = mapped_column(JsonB, default=dict, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="ok", nullable=False)
    # Operator attribution (the Ampy3 user who saved the connection) and the
    # owner used for sync eligibility; v4's ``configured_by`` does not exist.
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("integration_id", "target_id", name="uq_integration_connection_target"),
    )

    def __repr__(self) -> str:
        return (
            f"<IntegrationConnection(id={self.id}, integration='{self.integration_id}', "
            f"target='{self.target_id}', enabled={self.enabled})>"
        )


class DispatchArtistTask(TimestampMixin, Base):
    """A Dispatch artist task managed by one Ampy3 connection."""

    __tablename__ = "dispatch_artist_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(Integer, nullable=False)
    artist_key: Mapped[str] = mapped_column(String(255), nullable=False)
    artist_display: Mapped[str] = mapped_column(String(255), nullable=False)
    episode: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    dispatch_task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    dispatch_task_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_status_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_status_category: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_task_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    listed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        # At most one live task per artist/project: terminal and abandoned
        # episodes are excluded so a new episode can start after cooldown.
        Index(
            "uq_dispatch_artist_task_active",
            "connection_id",
            "project_id",
            "artist_key",
            unique=True,
            postgresql_where=text("state IN ('active', 'failed', 'operator_owned')"),
            sqlite_where=text("state IN ('active', 'failed', 'operator_owned')"),
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<DispatchArtistTask(id={self.id}, artist='{self.artist_key}', "
            f"state='{self.state}', episode={self.episode})>"
        )


class DispatchTrackPointer(TimestampMixin, Base):
    """Per-track reconcile state for one connection and source sync row."""

    __tablename__ = "dispatch_track_pointer"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    sync_id: Mapped[int] = mapped_column(Integer, nullable=False)
    track_key: Mapped[str] = mapped_column(String(128), nullable=False)
    artist_key: Mapped[str] = mapped_column(String(255), nullable=False)
    artist_display: Mapped[str] = mapped_column(String(255), nullable=False)
    track_metadata: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    unmatched_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    parent_artist_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("dispatch_artist_task.id", ondelete="SET NULL"), nullable=True
    )
    dispatch_subtask_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subtask_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    subtask_decision_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        UniqueConstraint("connection_id", "sync_id", "track_key", name="uq_dispatch_track_pointer"),
    )

    def __repr__(self) -> str:
        return (
            f"<DispatchTrackPointer(id={self.id}, track='{self.track_key}', state='{self.state}')>"
        )


class DispatchDelivery(TimestampMixin, Base):
    """Durable outbox row for one reconcile/manual-push unit of work."""

    __tablename__ = "dispatch_delivery"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # Ids only: never tokens, headers or free-form peer payloads.
    payload: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_dispatch_delivery_dedupe_key"),)

    def __repr__(self) -> str:
        return f"<DispatchDelivery(id={self.id}, kind='{self.kind}', state='{self.state}')>"


# ─── Lidarr integration ──────────────────────────────────────────
# Global-server integration tracking. Never holds secrets (the API key lives
# in ``integration_connection.secrets``) and never mirrors Lidarr's library:
# only local add-run bookkeeping keyed by MusicBrainz artist id.


class LidarrArtistAdd(TimestampMixin, Base):
    """Local idempotency/tracking row for one artist added to Lidarr."""

    __tablename__ = "lidarr_artist_add"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    artist_key: Mapped[str] = mapped_column(String(255), nullable=False)
    artist_display: Mapped[str] = mapped_column(String(255), nullable=False)
    foreign_artist_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # pending -> added | exists | failed | skipped
    state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "foreign_artist_id",
            name="uq_lidarr_artist_add_foreign_id",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<LidarrArtistAdd(id={self.id}, foreign_artist_id='{self.foreign_artist_id}', "
            f"state='{self.state}')>"
        )


class LidarrAddRun(TimestampMixin, Base):
    """Durable outbox row for one manual Lidarr artist-add run."""

    __tablename__ = "lidarr_add_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # pending | in_flight | done | failed | dead
    state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    # Ids and display labels only; never credentials or provider payloads.
    payload: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    counts: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    skipped: Mapped[dict[str, Any]] = mapped_column(JsonB, default=dict, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_lidarr_add_run_connection_state", "connection_id", "state"),
        Index(
            "uq_lidarr_add_run_open_connection",
            "connection_id",
            unique=True,
            postgresql_where=text("state IN ('pending', 'in_flight')"),
            sqlite_where=text("state IN ('pending', 'in_flight')"),
        ),
    )

    def __repr__(self) -> str:
        return f"<LidarrAddRun(id={self.id}, state='{self.state}', attempts={self.attempts})>"


class LidarrAddAttempt(Base):
    """Transactional ledger of outbound Lidarr artist-add attempts (daily cap)."""

    __tablename__ = "lidarr_add_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("integration_connection.id", ondelete="CASCADE"), nullable=False
    )
    foreign_artist_id: Mapped[str] = mapped_column(String(64), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index(
            "ix_lidarr_add_attempt_connection_time",
            "connection_id",
            "attempted_at",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<LidarrAddAttempt(id={self.id}, foreign_artist_id='{self.foreign_artist_id}', "
            f"attempted_at={self.attempted_at!r})>"
        )
