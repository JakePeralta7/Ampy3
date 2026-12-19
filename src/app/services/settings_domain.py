"""Transport-neutral settings read model.

The API layer maps this to the dynamically built HTTP response model
(:mod:`src.app.api.presenters.settings`); the service imports no schemas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class SettingsSnapshot:
    """Current settings values plus the target-field metadata for the shape.

    ``values`` holds every field of the eventual response (static keys and
    per-target fields, secrets only as ``<key>_set`` booleans);
    ``target_metadata`` is what the API needs to rebuild the dynamic model.
    """

    values: dict[str, Any]
    target_metadata: list[dict[str, Any]] = field(default_factory=list)
