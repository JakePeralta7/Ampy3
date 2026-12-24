"""API presentation for settings responses."""

from __future__ import annotations

from app.schemas.settings import SettingsOut, build_settings_out_model
from app.services.settings_domain import SettingsSnapshot


def settings_out(snapshot: SettingsSnapshot) -> SettingsOut:
    """Build the dynamic HTTP settings model from a domain snapshot."""
    return build_settings_out_model(snapshot.target_metadata)(**snapshot.values)
