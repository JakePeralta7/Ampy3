"""Transport-neutral domain objects returned by the integration service.

The API layer maps these to HTTP schemas
(:mod:`app.api.presenters.integrations`); services import no schemas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

PreviewSortField = Literal["artist", "tracks", "playlists"]
PreviewSortOrder = Literal["asc", "desc"]


@dataclass(slots=True)
class IntegrationMetadata:
    """One registered integration and its metadata-driven settings surface."""

    id: str
    display_name: str
    capabilities: list[str]
    config_fields: list[dict[str, Any]]
    scope: str = "target"


@dataclass(slots=True)
class LastReconcileView:
    """Summary of the most recent delivery attempt for one connection."""

    delivery_id: int | None = None
    kind: str | None = None
    state: str | None = None
    attempts: int = 0
    error_code: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    counts: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class LastAddRunView:
    """Summary of the most recent Lidarr artist-add run for one connection."""

    run_id: int | None = None
    state: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class ConnectionView:
    """Secret-free view of one target's connection (configured or not)."""

    integration_id: str
    target_id: str
    target_name: str
    configured: bool
    enabled: bool
    auto_push: bool
    state: str
    revision: int
    config: dict[str, Any] = field(default_factory=dict)
    base_url: str | None = None
    project_id: int | None = None
    project_name: str | None = None
    resolve_status_id: int | None = None
    resolve_status_name: str | None = None
    # Per-key configured flags for the integration's declared sensitive keys.
    secrets_set: dict[str, bool] = field(default_factory=dict)
    # Legacy Dispatch token projection retained for compatibility; equals
    # ``secrets_set.get("token", False)``.
    token_set: bool = False
    include_ad_hoc: bool | None = None
    allow_private_network: bool | None = None
    allow_insecure_http: bool | None = None
    min_unique_tracks_per_artist: int | None = None
    track_subtask_mode: str | None = None
    subtask_after_runs: int | None = None
    max_track_subtasks: int | None = None
    history_retention_days: int | None = None
    created_by: str | None = None
    last_used_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error_code: str | None = None
    last_error_summary: str | None = None
    managed_task_counts: dict[str, int] = field(default_factory=dict)
    last_reconcile: LastReconcileView | None = None
    last_add_run: LastAddRunView | None = None


@dataclass(slots=True)
class TestResultView:
    """Draft connection-test result: metadata on success, safe error otherwise."""

    ok: bool
    project_id: int | None = None
    project_name: str | None = None
    resolve_status: dict[str, Any] | None = None
    statuses: list[dict[str, Any]] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    server_version: str | None = None
    instance_name: str | None = None
    root_folders: list[dict[str, Any]] = field(default_factory=list)
    quality_profiles: list[dict[str, Any]] = field(default_factory=list)
    metadata_profiles: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class PreviewCandidateView:
    """One Lidarr artist candidate returned by a lookup."""

    foreign_artist_id: str
    artist_name: str
    disambiguation: str | None = None
    in_lidarr: bool = False


@dataclass(slots=True)
class PreviewExampleView:
    """Bounded source evidence for one unmatched artist."""

    track_title: str | None = None
    playlist_name: str | None = None
    sync_id: int | None = None


@dataclass(slots=True)
class PreviewArtistView:
    """One unmatched local artist with its Lidarr match classification."""

    artist_key: str
    artist_display: str
    track_count: int
    match_state: str
    playlist_count: int = 0
    candidates: list[PreviewCandidateView] = field(default_factory=list)
    message: str | None = None
    examples: list[PreviewExampleView] = field(default_factory=list)


@dataclass(slots=True)
class PreviewResultView:
    """Read-only Lidarr listing page: unmatched artists and match options."""

    items: list[PreviewArtistView] = field(default_factory=list)
    unmatched_count: int = 0
    filtered_unmatched_count: int = 0
    already_in_lidarr_count: int = 0
    truncated: bool = False
    offset: int = 0
    page_size: int = 20
    q: str | None = None


@dataclass(slots=True)
class PushAccepted:
    """Accepted manual-push delivery."""

    delivery_id: int
    correlation_id: str


@dataclass(slots=True)
class RetryReset:
    """How many dead deliveries were reset for another attempt."""

    reset: int


@dataclass(slots=True)
class ArtistSelection:
    """Operator-approved Lidarr artist to add (transport-free request item)."""

    artist_key: str
    foreign_artist_id: str


@dataclass(slots=True)
class ConnectionUpdateCommand:
    """Caller-supplied connection update (the API request, transport-free)."""

    enabled: bool | None = None
    auto_push: bool | None = None
    expected_revision: int | None = None
    confirm_abandon: bool = False
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResolveResultView:
    """Read-only manual-resolve result for one local artist."""

    artist_key: str
    candidates: list[PreviewCandidateView] = field(default_factory=list)
