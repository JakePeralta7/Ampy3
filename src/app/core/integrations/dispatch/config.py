"""Dispatch connection configuration: validated, persisted settings shape.

``token`` is write-only. It exists on this model so draft validation and the
client factory share one shape, but it is never persisted in
``integration_connection.config`` (the encrypted value lives in
``integration_connection.secrets``) and never returned by the API.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from dispatch_client import ConfigurationError as DispatchConfigurationError
from dispatch_client import normalize_base_url
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class DispatchConnectionConfig(BaseModel):
    """One Dispatch connection's settings.

    ``base_url`` is validated with ``dispatch-client``'s public base-URL
    validator: absolute http(s), no userinfo/query/fragment, and plain http
    only with ``allow_insecure_http``. Private-network blocking is enforced
    when a client is built, honouring ``allow_private_network``.
    """

    # extra="forbid" makes an unknown (e.g. undeclared secret) key a validation
    # error instead of silently persisting; hide_input_in_errors keeps a
    # submitted token out of validation error text.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    base_url: str = Field(description="Dispatch base URL (https unless opted in)")
    project_id: int = Field(gt=0, description="Dispatch project receiving managed tasks")
    resolve_status_id: int | None = Field(default=None, gt=0)
    include_ad_hoc: bool = False
    allow_private_network: bool = False
    allow_insecure_http: bool = False
    min_unique_tracks_per_artist: int = Field(default=1, ge=1, le=10)
    track_subtask_mode: Literal["off", "auto", "always"] = "off"
    subtask_after_runs: int = Field(default=2, ge=1)
    max_track_subtasks: int = Field(default=20, ge=0)
    history_retention_days: int = Field(default=365, ge=1)
    token: SecretStr | None = Field(default=None, max_length=4096)

    FIELD_METADATA: ClassVar[dict[str, dict[str, Any]]] = {
        "base_url": {
            "label": "Dispatch URL",
            "type": "url",
            "placeholder": "https://dispatch.example.com",
            "hint": "Base URL of your Dispatch instance.",
        },
        "project_id": {
            "label": "Project ID",
            "hint": "Dispatch project that receives Ampy3's managed artist tasks.",
            "confirm_on_change": True,
        },
        "resolve_status_id": {
            "label": "Resolve status ID",
            "hint": "Done-category status used when an artist is fully matched.",
            "options_source": "draft_test_statuses",
        },
        "include_ad_hoc": {
            "label": "Include ad-hoc syncs",
            "hint": "Reconcile one-off syncs too, not only scheduled ones.",
        },
        "allow_private_network": {
            "label": "Allow private network",
            "hint": "Warning: allows loopback/private addresses for a local Dispatch.",
        },
        "allow_insecure_http": {
            "label": "Allow plain HTTP",
            "hint": "Warning: sends the token over unencrypted HTTP.",
        },
        "min_unique_tracks_per_artist": {
            "label": "Minimum unique tracks per artist",
            "hint": "Create an artist task only when this many unique tracks are unmatched.",
        },
        "track_subtask_mode": {
            "label": "Track subtasks",
            "hint": "off: never; auto: after persistence; always: every unique track.",
        },
        "subtask_after_runs": {
            "label": "Subtask after runs",
            "hint": "Consecutive unmatched runs before auto subtasks are created.",
        },
        "max_track_subtasks": {
            "label": "Maximum track subtasks",
            "hint": "0 disables the cap.",
        },
        "history_retention_days": {
            "label": "History retention (days)",
            "hint": "How long resolved pointers and deliveries are kept.",
        },
        "token": {
            "label": "API token",
            "placeholder": "Dispatch API token",
            "hint": "Write-only: stored encrypted and never shown again.",
        },
    }

    @model_validator(mode="after")
    def _validate_base_url(self) -> DispatchConnectionConfig:
        try:
            normalize_base_url(self.base_url, allow_insecure_http=self.allow_insecure_http)
        except DispatchConfigurationError as exc:
            raise ValueError(str(exc)) from exc
        return self
