"""Request/response schemas for the generic integration settings API.

Secrets are write-only: request bodies may carry them inside ``config``, but no
response model has a field for a secret value or ciphertext -- only derivations
like ``secrets_set`` (declared sensitive key -> configured flag) and the legacy
``token_set`` compatibility projection.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class IntegrationConfigFieldOut(BaseModel):
    """Presentation metadata for one config field (never its value)."""

    key: str
    label: str
    type: str
    secret: bool
    required: bool
    placeholder: str | None = None
    hint: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    options: list[str] | None = None
    option_labels: dict[str, str] | None = None
    confirm_on_change: bool = False
    options_source: str | None = None


class IntegrationOut(BaseModel):
    """One registered integration and its metadata-driven settings surface."""

    id: str
    display_name: str
    scope: Literal["target", "global"] = "target"
    capabilities: list[str]
    config_fields: list[IntegrationConfigFieldOut]


class IntegrationStatusOption(BaseModel):
    """A Dispatch project status, as returned by a draft test."""

    id: int
    name: str
    category: str
    is_default: bool = False


class IntegrationTestOption(BaseModel):
    """One selectable peer option (root folder or profile) from a draft test."""

    value: str
    label: str
    detail: str | None = None


class IntegrationTestResponse(BaseModel):
    """Draft connection-test result: metadata on success, safe error otherwise."""

    ok: bool
    project_id: int | None = None
    project_name: str | None = None
    resolve_status: IntegrationStatusOption | None = None
    statuses: list[IntegrationStatusOption] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    server_version: str | None = None
    instance_name: str | None = None
    root_folders: list[IntegrationTestOption] = Field(default_factory=list)
    quality_profiles: list[IntegrationTestOption] = Field(default_factory=list)
    metadata_profiles: list[IntegrationTestOption] = Field(default_factory=list)


class IntegrationLastReconcile(BaseModel):
    """Summary of the most recent delivery attempt for one connection.

    ``counts``/``skipped``/``warnings`` project the bounded reconcile summary
    stored in the delivery payload; older deliveries without one return empty
    mappings/lists.
    """

    delivery_id: int | None = None
    kind: str | None = None
    state: str | None = None
    attempts: int = 0
    error_code: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    skipped: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class IntegrationLastAddRun(BaseModel):
    """Summary of the most recent Lidarr artist-add run for one connection."""

    run_id: int | None = None
    state: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    skipped: dict[str, int] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class IntegrationConnectionOut(BaseModel):
    """Secret-free view of one target's connection (configured or not).

    ``project_name``/``resolve_status_name`` stay ``None``: nothing stores
    names and this endpoint never calls Dispatch. The draft test endpoint
    returns them for the Task 10 UI. ``config`` is the secret-free generic
    persisted config mapping (all stored non-secret values, future fields
    included); ``secrets_set`` maps every declared sensitive key to whether a
    value is stored, and the optional typed fields below are legacy Dispatch
    projections derived from it when present.
    """

    integration_id: str
    target_id: str
    target_name: str
    configured: bool
    enabled: bool
    auto_push: bool
    state: str
    revision: int
    config: dict[str, Any] = Field(default_factory=dict)
    base_url: str | None = None
    project_id: int | None = None
    project_name: str | None = None
    resolve_status_id: int | None = None
    resolve_status_name: str | None = None
    secrets_set: dict[str, bool] = Field(default_factory=dict)
    token_set: bool | None = None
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
    managed_task_counts: dict[str, int] = Field(default_factory=dict)
    last_reconcile: IntegrationLastReconcile | None = None
    last_add_run: IntegrationLastAddRun | None = None


class IntegrationConnectionUpdate(BaseModel):
    """PUT body: connection controls plus a partial config document.

    Secret semantics inside ``config``: omitted or empty keeps the stored
    value, a non-empty value replaces it, and an explicit ``null`` clears it.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: bool | None = None
    auto_push: bool | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    confirm_abandon: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


class IntegrationConnectionTestRequest(BaseModel):
    """Draft values for a connection test; anything omitted falls back to stored."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    config: dict[str, Any] = Field(default_factory=dict)


class IntegrationPushSelection(BaseModel):
    """One operator-selected Lidarr artist to add."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    artist_key: str = Field(min_length=1, max_length=255)
    foreign_artist_id: str = Field(min_length=1, max_length=64)


class IntegrationPushRequest(BaseModel):
    """Optional manual-push body; Dispatch ignores an empty selection."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    selection: list[IntegrationPushSelection] = Field(default_factory=list, max_length=20)


class IntegrationResolveRequest(BaseModel):
    """Manual resolve request: exactly one of MBID or search term."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    artist_key: str = Field(min_length=1, max_length=255)
    foreign_artist_id: str | None = Field(default=None, max_length=128)
    term: str | None = Field(default=None, max_length=120)


class IntegrationResolveResponse(BaseModel):
    """Bounded Lidarr candidates for one manually resolved local artist."""

    artist_key: str
    candidates: list[IntegrationPreviewCandidate] = Field(default_factory=list)


class IntegrationPushResponse(BaseModel):
    """Accepted manual-push delivery (202)."""

    delivery_id: int
    correlation_id: str


class IntegrationPreviewCandidate(BaseModel):
    """One Lidarr lookup candidate."""

    foreign_artist_id: str
    artist_name: str
    disambiguation: str | None = None
    in_lidarr: bool = False


class IntegrationPreviewExample(BaseModel):
    """Bounded source evidence for one unmatched artist."""

    track_title: str | None = None
    playlist_name: str | None = None
    sync_id: int | None = None


class IntegrationPreviewArtist(BaseModel):
    """One unmatched local artist with its Lidarr match classification."""

    artist_key: str
    artist_display: str
    track_count: int
    playlist_count: int = 0
    match_state: str
    candidates: list[IntegrationPreviewCandidate] = Field(default_factory=list)
    message: str | None = None
    examples: list[IntegrationPreviewExample] = Field(default_factory=list)


class IntegrationPreviewResponse(BaseModel):
    """Read-only page of unmatched artists classified against Lidarr."""

    items: list[IntegrationPreviewArtist] = Field(default_factory=list)
    unmatched_count: int = 0
    filtered_unmatched_count: int = 0
    already_in_lidarr_count: int = 0
    truncated: bool = False
    offset: int = 0
    page_size: int = 20
    q: str | None = None


class IntegrationRetryResponse(BaseModel):
    """How many dead deliveries were reset for another attempt."""

    reset: int


class IntegrationManagedTaskOut(BaseModel):
    """Operator-visible managed artist task."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    artist_key: str
    artist_display: str
    episode: int
    dispatch_task_id: int
    dispatch_task_key: str | None
    last_status_id: int | None
    last_status_category: str | None
    state: str
    listed_count: int
    correlation_id: str | None
    attempts: int
    created_at: datetime | None
    updated_at: datetime | None
