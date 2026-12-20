"""Domain modules and the write-tool registration entry point.

Importing this package registers every read tool. Write tools are registered by
`register_writes()`, which server.main calls only after settings load and only
when the process is not read-only: that is the registration seam. The client
seam (`ampy3_mcp.guards.ReadOnlyGuard`) refuses writes even if a helper is
reached directly.
"""

from __future__ import annotations

from ampy3_mcp import runtime
from ampy3_mcp.tools import (
    audit,
    auth,
    explore,
    match_rules,
    playlists,
    schedules,
    sources,
    syncs,
    system,
    targets,
)

__all__ = ["register_writes", "writes_registered"]

_MODULES = (
    audit,
    auth,
    explore,
    match_rules,
    playlists,
    schedules,
    sources,
    syncs,
    system,
    targets,
)

#: The domains that own write tools; only these are wired by register_writes().
_WRITE_MODULES = (match_rules, schedules, syncs)

_writes_registered = False


def register_writes() -> None:
    """Register every domain's write tools exactly once.

    Raises `READ_ONLY` when the process is read-only: write registration is
    never allowed to happen implicitly.
    """
    global _writes_registered
    if _writes_registered:
        return
    if runtime.is_read_only():
        raise runtime.Ampy3McpError("READ_ONLY", "write tools cannot be registered while read-only")
    for module in _WRITE_MODULES:
        module.register_writes()
    _writes_registered = True


def writes_registered() -> bool:
    """Report whether write registration ran in this process."""
    return _writes_registered
