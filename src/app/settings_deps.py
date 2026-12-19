"""FastAPI dependency for the app-owned settings snapshot (EAB-43)."""

from fastapi import Request

from src.app.settings import SettingsSnapshot


def get_settings(request: Request) -> SettingsSnapshot:
    """Return the immutable settings snapshot owned by the serving app.

    Handlers resolve settings from ``app.state`` instead of importing the
    mutable process singleton, so tests can substitute via
    ``dependency_overrides`` and every consumer sees one versioned view.
    """
    return request.app.state.settings
