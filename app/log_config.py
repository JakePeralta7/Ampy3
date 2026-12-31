"""Central logging configuration shared by the API and Celery worker.

Every JSON line carries the shared fleet vocabulary: ``timestamp``
(RFC 3339, UTC), ``level``, ``logger``, ``service`` (the single
``SERVICE`` constant), ``version`` (the single app-version source in
``app/__init__.py``), and ``message``. Ampy3's existing fields are
preserved on top of that core: the worker context fields
``task_id``/``task_name``/``sync_id``/``target_id`` (always present,
``-`` outside a task), ``exc_info`` (traceback text, ``null`` when
there is no exception -- the shape python-json-logger emitted before
this formatter replaced it), ``stack`` when stack info is present,
any caller ``extra=`` fields, and ``request_id`` only when one is
bound to the current request. Caller extras can never overwrite the
core vocabulary keys.

The fleet field set, timestamp formatting, JSON formatter base,
request-id filter/contextvar, redaction policy/filter and credential
scoping come from the exact-pinned ``quoin-web`` package (ADR 0030).
``quoin-web`` 0.1.0 has no extension hook for always-present host fields
(task context, ``exc_info: null``) or a console formatter for Celery's
logger routing, so this module keeps a thin host ``JsonFormatter``
subclass, ``TaskContextFilter``/``TaskContextFormatter`` and the
``dictConfig`` installer; redaction runs through the package filter with
Ampy3's host policy (see ``app/log_redaction.py``), whose one scoped
exemption is the first-run bootstrap emission itself (the setup-token
warning on logger ``app.startup``, ``app/startup.py:get_or_create_setup_token``):
the operator retrieves the per-boot setup token by grepping the logs and
the token dies once setup completes. The exemption matches that exact
logger+template pair only; every other token/secret shape is redacted.
Tests pin both directions.
"""

from __future__ import annotations

import json
import logging
import logging.config
from collections.abc import Collection
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from quoin_web import (
    CORE_KEYS as _PACKAGE_CORE_KEYS,
)
from quoin_web import (
    RESERVED as RESERVED,
)
from quoin_web import (
    JsonFormatter as _QuoinJsonFormatter,
)
from quoin_web import (
    RedactionPolicy,
)
from quoin_web import (
    RequestIdFilter as RequestIdFilter,
)
from quoin_web import (
    request_id_var as request_id_var,
)

from app import __version__
from app.log_redaction import (
    REDACTION_POLICY,
    RedactionFilter,
    redact_text,
    redact_value,
)

SERVICE = "ampy3"

LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

NOISY_LOGGERS = (
    "httpcore",
    "httpx",
    "urllib3",
    "aiohttp",
    "alembic",
    # Celery's per-task dispatch/completion lines embed (truncated) task
    # payloads; the app's own lifecycle logs carry the equivalent context.
    "celery.app.trace",
    "celery.worker.strategy",
)

# Core vocabulary keys an ``extra=`` field may never overwrite. This is
# quoin-web's fleet set plus Ampy3's preserved ``exc_info`` / ``exception``
# names (the host formatter emits exception text under ``exc_info``).
CORE_KEYS: frozenset[str] = frozenset(_PACKAGE_CORE_KEYS) | {"exc_info", "exception"}

#: Worker context fields attached by ``TaskContextFilter`` (``-`` when no
#: task context is active). Always present in JSON output.
CONTEXT_FIELDS = ("task_id", "task_name", "sync_id", "target_id")

#: Worker execution context (task/sync/target IDs). Populated by the Celery
#: worker via ``app/worker/log.py`` and attached to records by
#: ``TaskContextFilter``. Host-owned: quoin-web has no worker-task extension.
task_context: ContextVar[dict[str, str]] = ContextVar("task_context")

CONSOLE_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class TaskContextFilter(logging.Filter):
    """Attach worker task/sync/target IDs to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = task_context.get({})
        record.task_id = ctx.get("task_id", "-")
        record.task_name = ctx.get("task_name", "-")
        record.sync_id = ctx.get("sync_id", "-")
        record.target_id = ctx.get("target_id", "-")
        return True


class JsonFormatter(_QuoinJsonFormatter):
    """Render one JSON object per record in Ampy3's preserved fleet vocabulary.

    Thin host extension of ``quoin_web.JsonFormatter``: quoin-web renders its
    fixed field order with ``exception`` omitted when absent, while Ampy3's
    contract always carries the worker context fields with ``-`` defaults and
    ``exc_info`` as ``null`` when there is no exception. Redaction and message
    exemption still run through the injected quoin-web policy.
    """

    def __init__(
        self,
        *args: Any,
        service: str = SERVICE,
        version: str = __version__,
        policy: RedactionPolicy = REDACTION_POLICY,
        core_keys: Collection[str] = CORE_KEYS,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            *args,
            service=service,
            version=version,
            policy=policy,
            core_keys=core_keys,
            **kwargs,
        )

    def format(self, record: logging.LogRecord) -> str:
        timestamp = (
            datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        policy = self._policy
        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "service": self._service,
            "version": self._version,
            "message": policy.render_message(record),
        }
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            payload[field] = policy.redact_value(value, field) if value is not None else "-"
        for key, value in record.__dict__.items():
            if key == "request_id" or key in self._core_keys or key in CONTEXT_FIELDS:
                continue
            if key not in RESERVED and not key.startswith("_"):
                payload[key] = policy.redact_value(value, key)
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        if record.exc_info:
            payload["exc_info"] = policy.redact_text(self.formatException(record.exc_info))
        else:
            payload["exc_info"] = None
        if record.stack_info:
            payload["stack"] = policy.redact_text(self.formatStack(record.stack_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class TaskContextFormatter(logging.Formatter):
    """Append the worker context bracket to console lines only when active.

    The API never populates ``task_context``, so its console output stays
    clean; the worker renders ``[task_id | sync=... | target=...]`` while a
    task runs. The JSON formatter uses the filter-injected ``-`` defaults
    instead. Rendering is redacted through quoin-web's policy the same way
    JSON lines are (the scoped bootstrap emission exempted), so
    ``LOG_FORMAT=console`` leaks no more than JSON.
    """

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        style: str = "%",
        validate: bool = True,
        *,
        policy: RedactionPolicy = REDACTION_POLICY,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt, style=style, validate=validate)
        self._policy = policy

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if self._policy.marked_message(record) is None and not self._policy.is_exempt(record):
            message = self._policy.redact_text(message)
        ctx = task_context.get({})
        if ctx:
            message = (
                f"{message} [{ctx.get('task_id', '-')} | "
                f"sync={ctx.get('sync_id', '-')} | "
                f"target={ctx.get('target_id', '-')}]"
            )
        return message


def setup_logging(level: str = "info", log_format: str = "json") -> None:
    """Configure the root logger with a reusable formatter and level.

    Args:
        level: One of ``debug``/``info``/``warning``/``error``/``critical``.
        log_format: ``json`` (structured fleet vocabulary) or ``console``
            (human-readable).
    """
    if level not in LEVELS:
        raise ValueError(f"Unknown log level: {level!r}")
    if log_format not in ("json", "console"):
        raise ValueError(f"Unknown log format: {log_format!r}")

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {
                "task_context": {"()": TaskContextFilter},
                "request_id": {"()": RequestIdFilter},
                "redaction": {"()": RedactionFilter},
            },
            "formatters": {
                "json": {"()": JsonFormatter},
                "console": {
                    "()": TaskContextFormatter,
                    "format": CONSOLE_FORMAT,
                    "datefmt": "%Y-%m-%d %H:%M:%S",
                },
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": log_format,
                    "filters": ["task_context", "request_id", "redaction"],
                    "stream": "ext://sys.stdout",
                },
            },
            "root": {"handlers": ["console"], "level": LEVELS[level]},
            "loggers": {name: {"level": "WARNING"} for name in NOISY_LOGGERS}
            | {
                # uvicorn configures these before ``setup_logging`` runs; route
                # access lines through the console handler so they stay valid
                # JSON objects (one per line) instead of bare text.
                "uvicorn": {"handlers": ["console"], "level": "INFO", "propagate": False},
                "uvicorn.access": {"handlers": ["console"], "level": "INFO", "propagate": False},
                # Pre-empt Celery's plaintext stderr handler: ``setup_logging``
                # runs before ``Logging.setup``, so once this handler exists
                # ``setup_task_loggers`` leaves ``celery.task`` alone.
                "celery.task": {"handlers": ["console"], "level": "WARNING", "propagate": False},
            },
        }
    )
