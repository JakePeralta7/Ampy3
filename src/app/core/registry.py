"""Generic adapter registry and package auto-loader.

Shared by every plugin domain in ``src.app.core`` — sync targets, playlist
sources, Explore providers, and match-rule nodes.

Each domain follows the same three-layer shape:

* **base** — an ABC in ``base.py`` declaring the contract and class-level
  metadata (``target_id``, ``display_name``, ...).
* **registry** — a :class:`TypeRegistry` subclass mapping id to adapter class.
* **modules** — one module (or package) per adapter that registers itself with
  a class decorator at import time.

Registration is an import-time side effect, so a registry is empty until its
modules are imported; :func:`autoload` is what guarantees that happens.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import ItemsView, Iterable
from typing import Any, ClassVar

logger = logging.getLogger(__name__)


class TypeRegistry[T]:
    """Id-keyed registry of adapter classes.

    Every concrete subclass gets its own storage: ``__init_subclass__``
    installs a fresh dict, so two registries can never share state (the bug
    inherited mutable class attributes produce).

    ``label`` customises the error text, e.g. ``"Unknown target 'Plex'.
    Available: Jellyfin"``.
    """

    label: ClassVar[str] = "adapter"
    """Noun used in :meth:`get` errors, e.g. ``"target"`` or ``"node type"``."""

    _items: ClassVar[dict[str, type[T]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._items = {}

    @classmethod
    def register(cls, key: str, adapter: type[T]) -> None:
        """Register *adapter* under *key*.

        Re-registering the same class (a double import, say) is silent;
        replacing it with a different class logs a warning.
        """
        existing = cls._items.get(key)
        if existing is not None and existing is not adapter:
            logger.warning(
                "Overwriting %s '%s': %s -> %s",
                cls.label,
                key,
                existing.__name__,
                adapter.__name__,
            )
        cls._items[key] = adapter
        logger.debug("Registered %s '%s' -> %s", cls.label, key, adapter.__name__)

    @classmethod
    def get(cls, key: str) -> type[T]:
        """Return the adapter class registered under *key*.

        Raises:
            KeyError: if *key* is not registered; the message lists the ids
                that are.
        """
        try:
            return cls._items[key]
        except KeyError:
            available = ", ".join(sorted(cls._items)) or "(none)"
            raise KeyError(f"Unknown {cls.label} '{key}'. Available: {available}") from None

    @classmethod
    def ids(cls) -> list[str]:
        """Return the registered keys, sorted."""
        return sorted(cls._items)

    @classmethod
    def classes(cls) -> list[type[T]]:
        """Return the registered adapter classes, in registration order."""
        return list(cls._items.values())

    @classmethod
    def items(cls) -> ItemsView[str, type[T]]:
        """Return a ``key -> class`` view, in registration order."""
        return cls._items.items()

    @classmethod
    def clear(cls) -> None:
        """Remove every registration (for test isolation)."""
        cls._items.clear()


def bind_id[T](adapter: type[T], key: str, attr: str) -> type[T]:
    """Set the identifier attribute on *adapter*, rejecting contradictions.

    The decorator already knows the key, so a class body declaring a different
    value would leave the adapter readable under two ids depending on which one
    a caller consults. Fail at import instead, naming both values.
    """
    declared = adapter.__dict__.get(attr)
    if declared is not None and declared != key:
        raise ValueError(
            f"{adapter.__name__}.{attr}={declared!r} does not match registration key {key!r}"
        )
    setattr(adapter, attr, key)
    return adapter


def autoload(package_path: Iterable[str], package_name: str) -> int:
    """Import every submodule of *package_name*, recursively.

    Registration decorators fire at import time, so a domain registry stays
    empty until its modules are imported. ``walk_packages`` recurses into
    subpackages, which matters because adapters are often packages
    (``targets/plex/``, ``targets/jellyfin/``); filtering those out silently
    leaves the registry empty.

    Returns:
        The number of modules imported.
    """
    imported = 0
    for _importer, name, _is_pkg in pkgutil.walk_packages(package_path, prefix=f"{package_name}."):
        importlib.import_module(name)
        imported += 1
    logger.debug("Auto-loaded %d module(s) from %s", imported, package_name)
    return imported
