"""Sync target registry with plugin-style registration."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar

from src.app.core.registry import TypeRegistry, bind_id

if TYPE_CHECKING:
    from src.app.core.targets.base import BaseTarget


class TargetRegistry(TypeRegistry["BaseTarget"]):
    """Central registry of sync target adapters.

    Targets self-register via the ``@register_target`` decorator.  An optional
    async factory callable can be registered to construct a fully-initialised
    target instance from DB config.
    """

    label = "target"

    _factories: ClassVar[dict[str, Callable[..., Any]]] = {}
    """Bound factory callables (``await factory()`` builds the target)."""

    # The metadata-bearing factory class (REQUIRED_KEYS, SENSITIVE_KEYS,
    # target_class). ``_factories`` holds the *bound* ``create`` callable, which
    # has none of those attributes; treating one as the other used to make
    # ``/targets/configured`` raise AttributeError.
    _factory_classes: ClassVar[dict[str, type]] = {}

    @classmethod
    def register(
        cls,
        target_id: str,
        target_class: type[BaseTarget],
        factory: Callable[..., Any] | None = None,
        factory_class: type | None = None,
    ) -> None:
        """Register a target adapter class under *target_id*."""
        super().register(target_id, target_class)
        if factory is not None:
            cls._factories[target_id] = factory
        if factory_class is not None:
            cls._factory_classes[target_id] = factory_class

    @classmethod
    def get_factory(cls, target_id: str) -> Callable[..., Any]:
        """Return the async factory callable for *target_id*.

        The callable builds an instance (``await factory()``). Use
        :meth:`get_factory_class` for the factory's configuration metadata.
        """
        try:
            return cls._factories[target_id]
        except KeyError:
            available = ", ".join(sorted(cls._factories)) or "(none)"
            raise KeyError(f"No factory for target '{target_id}'. Available: {available}") from None

    @classmethod
    def get_factory_class(cls, target_id: str) -> type | None:
        """Return the factory class behind *target_id*, or ``None``.

        ``None`` means the target was registered with a bare callable, which
        carries no configuration metadata (required keys, target class).
        """
        return cls._factory_classes.get(target_id)

    @classmethod
    def factory_ids(cls) -> list[str]:
        """Return the ids that have a registered factory, sorted."""
        return sorted(cls._factories)

    @classmethod
    def clear(cls) -> None:
        """Remove every registration, including factories (for test isolation)."""
        super().clear()
        cls._factories.clear()
        cls._factory_classes.clear()

    @classmethod
    def list_targets(cls) -> list[dict[str, str]]:
        """Return metadata for all registered targets."""
        return [
            {
                "id": target_class.target_id,
                "name": target_class.display_name,
            }
            for target_class in cls.classes()
        ]


def register_target(
    target_id: str,
    factory: Callable[..., Any] | None = None,
) -> Callable[[type[BaseTarget]], type[BaseTarget]]:
    """Decorator to register a sync target adapter class.

    Usage::

        @register_target("Plex", factory=PlexTargetFactory.create)
        class PlexTarget(BaseTarget):
            target_id = "Plex"
            display_name = "Plex Media Server"
            ...
    """

    def decorator(cls: type[BaseTarget]) -> type[BaseTarget]:
        bind_id(cls, target_id, "target_id")
        TargetRegistry.register(target_id, cls, factory=factory)
        return cls

    return decorator
