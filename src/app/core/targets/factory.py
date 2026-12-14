"""Target factory base class and registration decorator."""

from __future__ import annotations

from abc import ABC
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from src.app.core.targets.base import BaseTarget
    from src.app.models import Config

from src.app.core.errors import TargetNotConfiguredError
from src.app.core.registry import bind_id
from src.app.core.targets.registry import TargetRegistry


class TargetFactory(ABC):
    """Base class for sync target factories.

    Encapsulates the pattern of loading configuration from the database,
    decrypting sensitive values, and constructing a fully-initialized
    target instance. Subclasses declare required config keys and how
    to map them to target constructor arguments.
    """

    REQUIRED_KEYS: ClassVar[list[str]] = []
    """Config keys required to construct this target."""

    SENSITIVE_KEYS: ClassVar[set[str]] = set()
    """Subset of REQUIRED_KEYS that are encrypted in the database."""

    CONFIG_FIELDS: ClassVar[list[dict[str, Any]]] = []
    """Optional per-key presentation metadata keyed by config key.

    Each entry declares ``key`` plus any of ``label``, ``type`` (``text`` /
    ``password`` / ``url``), ``placeholder``, ``hint`` and ``required``.
    Keys not declared here are still projected (see
    :meth:`config_fields_metadata`), so a factory that only declares
    ``REQUIRED_KEYS``/``SENSITIVE_KEYS`` gains a full settings surface.
    """

    target_class: ClassVar[type[BaseTarget]]
    """The BaseTarget subclass this factory produces."""

    target_id: ClassVar[str]
    """Unique target identifier (e.g., 'Plex', 'Jellyfin')."""

    display_name: ClassVar[str]
    """Human-readable target name."""

    @classmethod
    async def create(cls) -> BaseTarget:
        """Create a fully-initialized target instance from DB config.

        Returns:
            An instance of target_class ready for use.

        Raises:
            TargetNotConfiguredError: If required config is missing, empty,
                or cannot be decrypted.  Validation runs *before*
                ``_build_kwargs`` so a missing key surfaces as the domain
                409, never as a bare ``KeyError`` from the kwargs mapping
                (which callers would misread as "unknown target").
        """
        config = await cls._load_config()
        cls._validate_config(config)
        return cls.target_class(**cls._build_kwargs(config))

    @classmethod
    async def _load_config(cls, overrides: dict[str, str] | None = None) -> dict[str, str]:
        """Load required config from the DB, decrypting sensitive values.

        This is the single shared loader behind ``create()``, the
        configured-targets check, and connection tests, so decryption
        failures map uniformly everywhere: a stored value that cannot be
        decrypted (rotated ``SECRET_KEY`` / wrong wrap key) becomes
        :class:`TargetNotConfiguredError` instead of leaking a raw
        ``DecryptionError`` as a 500.

        ``overrides`` (e.g. a connection-test form submission) win over DB
        values; a non-empty override also skips decryption of that key's
        stored row, since the supplied plaintext is what will be used.
        """
        from src.app.db import AsyncSessionLocal

        # Imported here, not at module scope: importing the crypto service
        # at module scope pulls in the services package (and through it the
        # DB/settings singletons), which made ``import src.app.core.targets``
        # unusable as a first import and blocked settings from deriving
        # its fields from factory metadata at import time.
        from src.app.services.crypto import decrypt_token

        overrides = overrides or {}
        async with AsyncSessionLocal() as session:
            from sqlalchemy import select

            from src.app.models import Config

            stmt = select(Config).where(Config.key.in_(cls.REQUIRED_KEYS))
            result = await session.execute(stmt)
            config: dict[str, str] = {}
            for row in result.scalars().all():
                if row.key in cls.SENSITIVE_KEYS and not (overrides.get(row.key) or "").strip():
                    try:
                        config[row.key] = decrypt_token(row.value)
                    except Exception as exc:
                        raise TargetNotConfiguredError(
                            f"{cls.display_name} target not configured: stored "
                            f"'{row.key}' cannot be decrypted (SECRET_KEY rotation?). "
                            "Re-enter the credential in Settings."
                        ) from exc
                else:
                    config[row.key] = row.value
            for key in cls.REQUIRED_KEYS:
                override = (overrides.get(key) or "").strip()
                if override:
                    config[key] = overrides[key]
            return config

    @classmethod
    async def load_config(cls, overrides: dict[str, str] | None = None) -> dict[str, str]:
        """Public shared loader (see :meth:`_load_config`)."""
        return await cls._load_config(overrides)

    @classmethod
    def config_fields_metadata(cls) -> list[dict[str, Any]]:
        """Project ``REQUIRED_KEYS`` into settings/frontend field metadata.

        One entry per required key, in declaration order. Presentation
        details come from ``CONFIG_FIELDS`` when the subclass declares
        them; otherwise they are synthesized (password type for sensitive
        keys, a label derived from the key name), so any factory gains a
        settings surface with no further code changes. Values are never
        included — only key names and metadata.
        """
        declared = {
            str(entry.get("key")): entry
            for entry in cls.CONFIG_FIELDS
            if isinstance(entry, dict) and entry.get("key")
        }
        prefix = f"{cls.target_id.lower()}_" if getattr(cls, "target_id", "") else ""
        fields: list[dict[str, Any]] = []
        for key in cls.REQUIRED_KEYS:
            meta = declared.get(key, {})
            sensitive = key in cls.SENSITIVE_KEYS
            label = meta.get("label")
            if not label:
                stem = key[len(prefix) :] if prefix and key.startswith(prefix) else key
                label = stem.replace("_", " ").title()
            fields.append(
                {
                    "key": key,
                    "label": label,
                    "type": meta.get("type") or ("password" if sensitive else "text"),
                    "placeholder": meta.get("placeholder", ""),
                    "hint": meta.get("hint", ""),
                    "sensitive": sensitive,
                    "required": bool(meta.get("required", True)),
                }
            )
        return fields

    @classmethod
    async def is_configured(cls) -> bool:
        """Whether this target's required config loads and validates.

        Decryption failures count as *not configured* — the same uniform
        mapping ``create()`` applies, without raising.
        """
        try:
            config = await cls._load_config()
            cls._validate_config(config)
        except TargetNotConfiguredError:
            return False
        return True

    @classmethod
    def _build_kwargs(cls, config: dict[str, str]) -> dict[str, Any]:
        """Map config dict to target constructor keyword arguments.

        Override in subclasses to customize the mapping.
        """
        return config

    @classmethod
    def _validate_config(cls, config: dict[str, str]) -> None:
        """Validate that all required config is present.

        Raises:
            TargetNotConfiguredError: If any required key is missing or empty.
        """
        missing = [k for k in cls.REQUIRED_KEYS if not config.get(k, "").strip()]
        if missing:
            raise TargetNotConfiguredError(
                f"{cls.display_name} target not configured. "
                f"Missing: {', '.join(missing)}. Set up in Settings."
            )


def target_factory(
    target_id: str, display_name: str | None = None
) -> Callable[[type[TargetFactory]], type[TargetFactory]]:
    """Decorator to register a target factory.

    Usage:
        @target_factory("plex", "Plex Media Server")
        class PlexTargetFactory(TargetFactory):
            REQUIRED_KEYS = ["plex_host", "plex_token"]
            SENSITIVE_KEYS = {"plex_token"}
            target_class = PlexTarget
            ...
    """

    def decorator(cls: type[TargetFactory]) -> type[TargetFactory]:
        cls.target_id = target_id
        cls.display_name = display_name or target_id
        # Reject a target_class whose declared id disagrees with the
        # registration key, matching @register_target (see bind_id).
        bind_id(cls.target_class, target_id, "target_id")
        TargetRegistry.register(target_id, cls.target_class, factory=cls.create, factory_class=cls)
        return cls

    return decorator
