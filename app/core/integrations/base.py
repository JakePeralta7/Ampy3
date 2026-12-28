"""Generic integration framework: capabilities and the adapter contract.

An *integration* is an optional external system Ampy3 can talk to (Dispatch
today, anything else later). Adapters live in subpackages of this package and
self-register with :func:`register_integration` at import time, mirroring the
sync-target and playlist-source domains.

Import discipline: this module imports only the stdlib and pydantic so the
registry can be imported (and its metadata projected into API schemas)
without booting any service singleton.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any, ClassVar, Literal, get_args, get_origin

from pydantic import BaseModel


class Capability(StrEnum):
    """What an integration adapter can do; drives the generic settings UI."""

    TEST_CONNECTION = "test_connection"
    RECONCILE_AFTER_SYNC = "reconcile_after_sync"
    MANUAL_PUSH = "manual_push"
    PREVIEW_PUSH = "preview_push"
    TRACK_TASKS = "track_tasks"


#: Reserved connection target id for global-scope integrations (one server-wide
#: connection, not one per sync target).
GLOBAL_TARGET_ID = "__global__"
GLOBAL_TARGET_NAME = "All sync targets"


def _unwrap(annotation: Any) -> tuple[Any, ...]:
    """Return the non-``None`` members of a (possibly optional) annotation."""
    members = get_args(annotation)
    if not members:
        return (annotation,)
    return tuple(member for member in members if member is not type(None))


def _field_type(key: str, annotation: Any, sensitive_keys: frozenset[str]) -> str:
    """Infer the presentation type of one config field from its annotation."""
    if key in sensitive_keys:
        return "password"
    if get_origin(annotation) is Literal:
        return "select"
    members = _unwrap(annotation)
    if any(member is bool for member in members):
        return "boolean"
    if any(member is int for member in members):
        return "integer"
    return "text"


def _field_bounds(field: Any) -> dict[str, Any]:
    """Extract ``min``/``max`` from pydantic constraint metadata.

    Constraints are duck-typed (``ge``/``gt``/``le``/``lt`` attributes) so this
    module keeps importing nothing beyond the stdlib and pydantic.
    """
    bounds: dict[str, Any] = {}
    for constraint in field.metadata:
        for attribute, name in (("ge", "min"), ("gt", "min"), ("le", "max"), ("lt", "max")):
            value = getattr(constraint, attribute, None)
            if value is not None:
                bounds[name] = value
    return bounds


class BaseIntegration(ABC):
    """Contract every integration adapter fulfils.

    Class-level metadata drives the generic settings API:
    :meth:`config_fields` is the only projection the frontend consumes, and it
    carries field *names* and presentation metadata -- never configured values.
    """

    integration_id: ClassVar[str]
    """Unique identifier, bound by :func:`register_integration`."""

    display_name: ClassVar[str]
    """Human-readable name shown in Settings."""

    scope: ClassVar[Literal["target", "global"]] = "target"
    """Whether the connection is per sync target or one server-wide row."""

    config_model: ClassVar[type[BaseModel]]
    """Pydantic model validating one connection's configuration."""

    sensitive_keys: ClassVar[frozenset[str]] = frozenset()
    """Config keys that are write-only secrets (encrypted at rest)."""

    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    """What the adapter implements; the API surfaces this to the frontend."""

    test_event: ClassVar[str] = "tested"
    """Audit event suffix emitted after a draft connection test."""

    @classmethod
    def config_fields(cls) -> list[dict[str, Any]]:
        """Project ``config_model`` into frontend field metadata.

        Each entry is ``{key, label, type, secret, required}`` plus any of
        ``placeholder``/``hint``/``min``/``max``/``options``/
        ``confirm_on_change``/``options_source`` that applies. Presentation
        overrides are read from an optional ``FIELD_METADATA`` mapping on the
        config model; bounds and literal options are inferred from the
        pydantic field when not declared.
        """
        presentation = getattr(cls.config_model, "FIELD_METADATA", {}) or {}
        fields: list[dict[str, Any]] = []
        for key, field in cls.config_model.model_fields.items():
            meta = presentation.get(key, {})
            if meta.get("internal"):
                # Model-internal defaults (for example Lidarr's monitored=True)
                # still validate and persist but are not settings UI fields.
                continue
            annotation = field.annotation
            options = meta.get("options")
            if options is None and get_origin(annotation) is Literal:
                options = [str(option) for option in get_args(annotation)]

            entry: dict[str, Any] = {
                "key": key,
                "label": meta.get("label") or key.replace("_", " ").title(),
                "type": meta.get("type") or _field_type(key, annotation, cls.sensitive_keys),
                "secret": key in cls.sensitive_keys,
                "required": field.is_required(),
            }
            placeholder = meta.get("placeholder")
            if placeholder:
                entry["placeholder"] = placeholder
            hint = meta.get("hint")
            if hint:
                entry["hint"] = hint
            bounds = _field_bounds(field)
            for name in ("min", "max"):
                if name in meta:
                    bounds[name] = meta[name]
            for name in ("min", "max"):
                if name in bounds:
                    entry[name] = bounds[name]
            if options is not None:
                entry["options"] = list(options)
            option_labels = meta.get("option_labels")
            if option_labels:
                entry["option_labels"] = {
                    str(option): str(label) for option, label in dict(option_labels).items()
                }
            if meta.get("confirm_on_change"):
                entry["confirm_on_change"] = True
            options_source = meta.get("options_source")
            if options_source:
                entry["options_source"] = str(options_source)
            fields.append(entry)
        return fields

    @classmethod
    def validate_test_draft(cls, merged: dict[str, Any]) -> BaseModel:
        """Validate the merged draft config used by a connection test.

        Adapters whose full config requires values discovered *by* the test
        (for example Lidarr's profile/root-folder selections) can override
        this to accept the testable subset while the saved model stays strict.
        """
        return cls.config_model.model_validate(merged)

    @classmethod
    @abstractmethod
    async def test_connection(cls, draft: Any) -> dict[str, Any]:
        """Probe the peer with *draft* values and persist nothing.

        Returns a secret-free result: on success the peer's project/status
        metadata, on failure ``{ok: False, error_code, error_message}``.
        """

    @classmethod
    async def after_sync(cls, connection: Any, run: Any, session: Any) -> None:
        """React to a completed sync run. Default: nothing to do.

        Called from the worker with Ampy3's **sync** session; adapters that
        need writes must use it rather than mixing session factories.
        """
        return None

    @classmethod
    async def reconcile(cls, connection: Any, session: Any) -> None:
        """Reconcile the peer's managed tasks for one connection.

        Default: nothing to do. Called from the worker with Ampy3's **sync**
        session.
        """
        return None
