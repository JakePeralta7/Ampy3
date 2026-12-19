"""Transport-neutral domain objects returned by the integration service.

The API layer maps these to HTTP schemas
(:mod:`src.app.api.presenters.integrations`); services import no schemas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class IntegrationMetadata:
    """One registered integration and its metadata-driven settings surface."""

    id: str
    display_name: str
    capabilities: list[str]
    config_fields: list[dict[str, Any]]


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
    token_set: bool = False
    include_ad_hoc: bool = False
    allow_private_network: bool = False
    allow_insecure_http: bool = False
    min_unique_tracks_per_artist: int = 1
    track_subtask_mode: str = "off"
    subtask_after_runs: int = 2
    max_track_subtasks: int = 20
    history_retention_days: int = 365
    created_by: str | None = None
    last_used_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error_code: str | None = None
    last_error_summary: str | None = None
    managed_task_counts: dict[str, int] = field(default_factory=dict)
    last_reconcile: LastReconcileView | None = None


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
class ConnectionUpdateCommand:
    """Caller-supplied connection update (the API request, transport-free)."""

    enabled: bool | None = None
    auto_push: bool | None = None
    expected_revision: int | None = None
    confirm_abandon: bool = False
    config: dict[str, Any] = field(default_factory=dict)
