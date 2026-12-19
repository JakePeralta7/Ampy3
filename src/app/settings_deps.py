"""FastAPI dependency for the app-owned settings snapshot (EAB-43)."""

from fastapi import Request

from src.app.settings import SettingsSnapshot, settings_snapshot


def get_settings(request: Request) -> SettingsSnapshot:
    """Return the settings view owned by the serving app.

    Handlers resolve settings from ``app.state`` instead of importing the
    process singleton, so tests can substitute via ``dependency_overrides``
    and every consumer sees one versioned view. Bare apps and requests that
    arrive before the lifespan ran have no ``app.state.settings`` yet: fall
    back to the process view instead of raising 500.
    """
    snapshot = getattr(request.app.state, "settings", None)
    if snapshot is None:
        return settings_snapshot()
    return snapshot
