"""Typed resource facades and the container the clients expose.

Every resource is generic over the executor's return type ``T``:
``Resources[OperationResult]`` for the synchronous client and
``Resources[Awaitable[OperationResult]]`` for the asynchronous one. Each
resource method is tagged with the registry operation id it invokes;
:func:`typed_operation_ids` collects those tags so the contract check can prove
every registered operation has a typed method.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .audit import AuditResource
from .auth import AuthResource
from .base import F, Resource, operation
from .explore import ExploreResource
from .match_rules import MatchRulesResource
from .playlists import PlaylistsResource
from .schedules import SchedulesResource
from .sources import SourcesResource
from .syncs import SyncsResource
from .system import SystemResource
from .targets import TargetsResource

__all__ = [
    "AuditResource",
    "AuthResource",
    "ExploreResource",
    "F",
    "MatchRulesResource",
    "PlaylistsResource",
    "Resource",
    "Resources",
    "SchedulesResource",
    "SourcesResource",
    "SyncsResource",
    "SystemResource",
    "TargetsResource",
    "operation",
    "typed_operation_ids",
]

_RESOURCE_CLASSES: tuple[type[Any], ...] = (
    AuditResource,
    AuthResource,
    ExploreResource,
    MatchRulesResource,
    PlaylistsResource,
    SchedulesResource,
    SourcesResource,
    SyncsResource,
    SystemResource,
    TargetsResource,
)


class Resources[T]:
    """The full set of resource facades bound to one executor callable."""

    auth: AuthResource[T]
    audit: AuditResource[T]
    explore: ExploreResource[T]
    match_rules: MatchRulesResource[T]
    playlists: PlaylistsResource[T]
    schedules: SchedulesResource[T]
    sources: SourcesResource[T]
    syncs: SyncsResource[T]
    system: SystemResource[T]
    targets: TargetsResource[T]

    def __init__(self, execute: Callable[..., T]) -> None:
        self.auth = AuthResource(execute)
        self.audit = AuditResource(execute)
        self.explore = ExploreResource(execute)
        self.match_rules = MatchRulesResource(execute)
        self.playlists = PlaylistsResource(execute)
        self.schedules = SchedulesResource(execute)
        self.sources = SourcesResource(execute)
        self.syncs = SyncsResource(execute)
        self.system = SystemResource(execute)
        self.targets = TargetsResource(execute)


def typed_operation_ids() -> frozenset[str]:
    """Every operation id a typed resource method invokes."""
    ids: set[str] = set()
    for resource_class in _RESOURCE_CLASSES:
        for name in dir(resource_class):
            operation_id = getattr(getattr(resource_class, name), "__ampy3_operation__", None)
            if isinstance(operation_id, str):
                ids.add(operation_id)
    return frozenset(ids)
