"""Context-scoped settings provider (EAB-43).

The process singleton in :mod:`src.app.settings` stays the bootstrap
source: it is built from the environment before any database is reachable.
Request handlers, Celery task executions and tests bind an immutable
:class:`~src.app.settings.SettingsSnapshot` for their own scope through this
module, so consumers read the settings of the context they run in instead of
importing the mutable process object.

Outside any bound scope ``current_settings()`` falls back to the process
snapshot, preserving the pre-EAB-43 behaviour for bootstrap code and for
callers that never bind (CLI entry points, background threads in the web
process -- where the process object *is* the runtime settings).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

from src.app.settings import Settings, SettingsSnapshot, settings_snapshot

_current: ContextVar[SettingsSnapshot | None] = ContextVar("ampy3_current_settings", default=None)


def _as_snapshot(source: Settings | SettingsSnapshot | None) -> SettingsSnapshot:
    # No explicit source: inherit the surrounding scope, or fall back to the
    # process view at the top level (a nested scope never widens the context).
    if source is None:
        return current_settings()
    if isinstance(source, SettingsSnapshot):
        return source
    return SettingsSnapshot(source)


def current_settings() -> SettingsSnapshot:
    """Return the settings view bound to the current context."""
    snapshot = _current.get()
    return settings_snapshot() if snapshot is None else snapshot


def settings_source() -> Settings:
    """Return the mutable settings object of the current context.

    Reserved for the settings owner (:class:`SettingsService`) that applies
    updates; everything else reads ``current_settings()``.

    The fallback goes through ``settings_snapshot()`` instead of importing the
    process object by value, so monkeypatching ``src.app.settings.settings``
    (tests, embedded apps) is visible immediately.
    """
    snapshot = _current.get()
    return settings_snapshot().source if snapshot is None else snapshot.source


def bind_settings(
    source: Settings | SettingsSnapshot | None = None,
) -> Token[SettingsSnapshot | None]:
    """Bind *source* (default: the process snapshot) to the current context."""
    return _current.set(_as_snapshot(source))


def reset_settings(token: Token[SettingsSnapshot | None]) -> None:
    """Undo a :func:`bind_settings` call."""
    _current.reset(token)


@contextmanager
def settings_scope(
    source: Settings | SettingsSnapshot | None = None,
) -> Iterator[SettingsSnapshot]:
    """Run the block with *source* as the current settings view."""
    token = bind_settings(source)
    try:
        yield current_settings()
    finally:
        reset_settings(token)


def app_settings(app: Any) -> SettingsSnapshot:
    """Return the settings snapshot owned by *app* (or the process view)."""
    snapshot = getattr(getattr(app, "state", None), "settings", None)
    return snapshot if snapshot is not None else settings_snapshot()
