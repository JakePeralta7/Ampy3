"""Central logging configuration shared by the API and Celery worker."""

import logging
import logging.config
from contextvars import ContextVar
from typing import Any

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

# NOTE: ``request_id`` is deliberately absent from JSON_FORMAT. The
# python-json-logger formatter fills format-string fields from the record
# with ``None`` for missing attributes, which would emit ``null`` outside
# requests; left out of the format, an attribute stamped by
# ``RequestIdFilter`` is merged in as an extra field only when bound.
JSON_FORMAT = (
    "%(asctime)s %(levelname)s %(name)s %(message)s "
    "%(exc_info)s %(task_id)s %(task_name)s %(sync_id)s %(target_id)s"
)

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
    request the attribute is left unset so the JSON formatter omits
    ``request_id`` entirely and Celery worker records stay unchanged.
    A ``None``-valued pre-existing attribute (e.g. stamped upstream) is
    dropped for the same reason; an explicit non-``None`` value is kept.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = request_id_var.get()
        if request_id is not None:
            record.request_id = request_id
        elif getattr(record, "request_id", None) is None:
            record.__dict__.pop("request_id", None)
        return True


class TaskContextFormatter(logging.Formatter):
    """Append the worker context bracket to console lines only when active.

    The API never populates ``task_context``, so its console output stays
    clean; the worker renders ``[task_id | sync=… | target=…]`` while a task
    runs. The JSON formatter uses the filter-injected ``-`` defaults instead.
    """

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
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
        log_format: ``json`` (python-json-logger) or ``console`` (human-readable).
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
            },
            "formatters": {
                "json": {
                    "()": "pythonjsonlogger.json.JsonFormatter",
                    "format": JSON_FORMAT,
                    "rename_fields": {
                        "asctime": "time",
                        "levelname": "level",
                        "name": "logger",
                    },
                },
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
                    "filters": ["task_context", "request_id"],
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
