"""Central logging configuration shared by the API and Celery worker.

Every JSON line carries the shared fleet vocabulary: ``timestamp``
(RFC 3339, UTC), ``level``, ``logger``, ``service`` (the single
``SERVICE`` constant), ``version`` (the single app-version source in
``src/app/__init__.py``), and ``message``. Ampy3's existing fields are
preserved on top of that core: the worker context fields
``task_id``/``task_name``/``sync_id``/``target_id`` (always present,
``-`` outside a task), ``exc_info`` (traceback text, ``null`` when
there is no exception -- the shape python-json-logger emitted before
this formatter replaced it), ``stack`` when stack info is present,
any caller ``extra=`` fields, and ``request_id`` only when one is
bound to the current request. Caller extras can never overwrite the
core vocabulary keys.

Redaction runs at the source (handler filter plus formatter, adapted
from the dispatch-mcp ``runtime.safe_message`` patterns via the
Dispatch logging config) so credential-shaped values in messages,
extras, and exception text never reach an emitted line. The one
scoped exemption is the first-run bootstrap emission itself (the
setup-token warning on logger ``src.app.startup``,
``app/startup.py:get_or_create_setup_token``): the operator
retrieves the per-boot setup token by grepping the logs and the token
dies once setup completes. The exemption matches that exact
logger+template pair only (see ``_is_bootstrap_emission``); every
other token/secret shape is redacted. Tests pin both directions.
"""

import json
import logging
import logging.config
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from src.app import __version__
from src.app.log_redaction import (
    RESERVED,
    RedactionFilter,
    _is_bootstrap_emission,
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

# Core vocabulary keys an ``extra=`` field may never overwrite.
CORE_KEYS = {
    "timestamp",
    "level",
    "logger",
    "service",
    "version",
    "message",
    "request_id",
    "exception",
    "exc_info",
    "stack",
}

#: Worker context fields attached by ``TaskContextFilter`` (``-`` when no
#: task context is active). Always present in JSON output.
CONTEXT_FIELDS = ("task_id", "task_name", "sync_id", "target_id")

#: Worker execution context (task/sync/target IDs). Populated by the Celery
#: worker via ``src/app/worker/log.py`` and attached to records by
#: ``TaskContextFilter``.
task_context: ContextVar[dict[str, str]] = ContextVar("task_context")

#: Correlation ID of the HTTP request currently being handled. Bound by
#: ``RequestIdMiddleware`` (``src/app/core/http_middleware.py``) for the
#: duration of one request and attached to records by ``RequestIdFilter``.
#: ``None`` outside a request (startup, Celery worker), in which case the
#: JSON field is omitted entirely.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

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


class RequestIdFilter(logging.Filter):
    """Attach the current request ID to a record, when one is bound.

    Unlike ``TaskContextFilter`` there is no ``-`` default: outside a
    request the attribute is dropped entirely so the JSON formatter omits
    ``request_id`` entirely and Celery worker records stay unchanged. Any
    caller-supplied value is overwritten with the actually-bound id (or
    dropped when none is bound), so the field can neither be spoofed via
    ``extra=`` nor leak in unbound.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = request_id_var.get()
        if request_id is not None:
            record.request_id = request_id
        else:
            record.__dict__.pop("request_id", None)
        return True


class JsonFormatter(logging.Formatter):
    """Render one JSON object per record in the shared fleet vocabulary."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = (
            datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        bootstrap = _is_bootstrap_emission(record)
        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "service": SERVICE,
            "version": __version__,
            "message": record.getMessage() if bootstrap else redact_text(record.getMessage()),
        }
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            payload[field] = redact_value(value, field) if value is not None else "-"
        for key, value in record.__dict__.items():
            if key == "request_id" or key in CORE_KEYS or key in CONTEXT_FIELDS:
                continue
            if key not in RESERVED and not key.startswith("_"):
                payload[key] = redact_value(value, key)
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        if record.exc_info:
            payload["exc_info"] = redact_text(self.formatException(record.exc_info))
        else:
            payload["exc_info"] = None
        if record.stack_info:
            payload["stack"] = redact_text(self.formatStack(record.stack_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class TaskContextFormatter(logging.Formatter):
    """Append the worker context bracket to console lines only when active.

    The API never populates ``task_context``, so its console output stays
    clean; the worker renders ``[task_id | sync=... | target=...]`` while a
    task runs. The JSON formatter uses the filter-injected ``-`` defaults
    instead. Rendering is redacted the same way JSON lines are (the
    bootstrap emission exempted), so ``LOG_FORMAT=console`` leaks no more
    than JSON.
    """

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not _is_bootstrap_emission(record):
            message = redact_text(message)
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
