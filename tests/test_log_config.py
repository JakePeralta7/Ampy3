"""Unit tests for the shared logging configuration (app/log_config.py).

The JSON vocabulary assertions follow the fleet-shared field set
(T65d): RFC 3339 UTC ``timestamp``, ``level``, ``logger``,
``service`` = "ampy3", ``version``, ``message``, plus Ampy3's preserved
worker-context fields, ``exc_info``, and ``request_id`` only when
bound. The formatter/filter/contextvar now build on exact-pinned
``quoin-web`` primitives; the host subclass keeps the exact field
vocabulary/order and the scoped setup-token bootstrap exemption is pinned
in both directions.
"""

import io
import json
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from app import __version__
from app.log_config import (
    CONSOLE_FORMAT,
    SERVICE,
    JsonFormatter,
    RedactionFilter,
    RequestIdFilter,
    TaskContextFilter,
    TaskContextFormatter,
    redact_text,
    request_id_var,
    setup_logging,
    task_context,
)

CONTEXT_FIELDS = ("task_id", "task_name", "sync_id", "target_id")

SHARED_FIELDS = {"timestamp", "level", "logger", "service", "version", "message"}
RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

# The exact first-run bootstrap template (app/startup.py
# get_or_create_setup_token) whose %s arg is the per-boot setup token the
# operator retrieves from the logs.
BOOTSTRAP_TEMPLATE = (
    "Ampy3 setup token for this boot: %s "
    "(valid until setup completes, the attempt budget is exhausted, "
    "or the process restarts; keep it secret)"
)
BOOTSTRAP_LOGGER = "app.startup"


def _root() -> logging.Logger:
    return logging.getLogger()


def _handler() -> logging.StreamHandler:
    handler = _root().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    return handler


def _record(msg: str = "hello") -> logging.LogRecord:
    return logging.LogRecord("test.log", logging.INFO, "test_file.py", 1, msg, (), None)


def _context_values(record: logging.LogRecord) -> dict[str, str]:
    return {key: str(getattr(record, key, "")) for key in CONTEXT_FIELDS}


def _run_task_filter(handler: logging.StreamHandler, record: logging.LogRecord) -> None:
    for flt in handler.filters:
        if isinstance(flt, TaskContextFilter):
            flt.filter(record)


def _run_handler_filters(handler: logging.StreamHandler, record: logging.LogRecord) -> None:
    for flt in handler.filters:
        flt.filter(record)


@contextmanager
def _captured(logger_name: str) -> Iterator[io.StringIO]:
    """Capture one logger's emitted JSON lines through the real filters."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(TaskContextFilter())
    handler.addFilter(RequestIdFilter())
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger(logger_name)
    old_level, old_propagate = logger.level, logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate


def _payloads(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_setup_logging_configures_root_logger():
    setup_logging(level="info", log_format="json")

    assert _root().level == logging.INFO
    assert isinstance(_handler().formatter, JsonFormatter)


def test_json_format_outputs_expected_fields():
    setup_logging(level="info", log_format="json")
    handler = _handler()

    record = _record()
    _run_task_filter(handler, record)
    assert handler.formatter is not None
    payload = json.loads(handler.formatter.format(record))

    assert payload["message"] == "hello"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "test.log"
    assert payload["task_id"] == "-"
    assert payload["sync_id"] == "-"
    assert payload["target_id"] == "-"
    # Intentional T65d vocabulary change: python-json-logger's local-time
    # "time" field is gone, replaced by RFC 3339 UTC "timestamp", and the
    # shared "service"/"version" fields are added. Exact emitted set:
    assert "time" not in payload
    assert RFC3339_UTC.fullmatch(payload["timestamp"])
    assert payload["service"] == "ampy3"
    assert payload["service"] == SERVICE
    assert payload["version"] == __version__
    assert payload["exc_info"] is None
    assert set(payload) == SHARED_FIELDS | set(CONTEXT_FIELDS) | {"exc_info"}
    assert list(payload) == [
        "timestamp",
        "level",
        "logger",
        "service",
        "version",
        "message",
        "task_id",
        "task_name",
        "sync_id",
        "target_id",
        "exc_info",
    ]


def test_task_context_filter_injects_defaults():
    record = _record()
    assert TaskContextFilter().filter(record) is True
    assert _context_values(record) == {
        "task_id": "-",
        "task_name": "-",
        "sync_id": "-",
        "target_id": "-",
    }


def test_task_context_filter_reads_contextvar():
    token = task_context.set(
        {"task_id": "t-1", "task_name": "sync_playlists_task", "sync_id": "7", "target_id": "Plex"}
    )
    try:
        record = _record()
        assert TaskContextFilter().filter(record) is True
        assert _context_values(record) == {
            "task_id": "t-1",
            "task_name": "sync_playlists_task",
            "sync_id": "7",
            "target_id": "Plex",
        }
    finally:
        task_context.reset(token)


@pytest.mark.parametrize("level", ["bogus", ""])
def test_invalid_level_rejected(level):
    with pytest.raises(ValueError):
        setup_logging(level=level)


@pytest.mark.parametrize("log_format", ["xml", "yaml"])
def test_invalid_log_format_rejected(log_format):
    with pytest.raises(ValueError):
        setup_logging(log_format=log_format)


def test_noisy_loggers_silenced():
    setup_logging(level="info", log_format="json")

    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
    assert logging.getLogger("urllib3").level == logging.WARNING
    assert logging.getLogger("aiohttp").level == logging.WARNING
    assert logging.getLogger("alembic").level == logging.WARNING
    assert logging.getLogger("celery.app.trace").level == logging.WARNING
    assert logging.getLogger("celery.worker.strategy").level == logging.WARNING


def test_console_format_still_configurable():
    setup_logging(level="warning", log_format="console")

    handler = _handler()
    assert _root().level == logging.WARNING
    assert isinstance(handler.formatter, TaskContextFormatter)

    record = _record()
    _run_task_filter(handler, record)
    rendered = handler.formatter.format(record)
    # No task context on the API side -> no dead context bracket.
    assert "[" not in rendered
    assert "hello" in rendered


def test_task_context_formatter_renders_bracket_when_active():
    formatter = TaskContextFormatter(fmt=CONSOLE_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    record = _record()

    token = task_context.set({"task_id": "t-1", "sync_id": "7", "target_id": "Plex"})
    try:
        rendered = formatter.format(record)
    finally:
        task_context.reset(token)

    assert "hello [t-1 | sync=7 | target=Plex]" in rendered
    assert rendered.startswith("2026") or rendered.startswith("2025")


def test_timestamp_is_rfc3339_utc_on_known_epochs():
    formatter = JsonFormatter()

    record = _record()
    record.created = 0.0
    epoch = json.loads(formatter.format(record))["timestamp"]
    assert epoch == "1970-01-01T00:00:00.000Z"
    assert RFC3339_UTC.fullmatch(epoch)

    created = datetime(2026, 12, 15, 1, 2, 3, 456000, tzinfo=UTC).timestamp()
    record = _record()
    record.created = created
    timestamp = json.loads(formatter.format(record))["timestamp"]
    assert timestamp == "2026-12-15T01:02:03.456Z"
    parsed = datetime.fromisoformat(timestamp)
    assert parsed.tzinfo == UTC
    assert parsed == datetime(2026, 12, 15, 1, 2, 3, 456000, tzinfo=UTC)


def test_request_id_present_only_when_bound():
    setup_logging(level="info", log_format="json")
    handler = _handler()

    token = request_id_var.set("corr-456")
    try:
        record = _record()
        _run_handler_filters(handler, record)
        assert handler.formatter is not None
        inside = json.loads(handler.formatter.format(record))
    finally:
        request_id_var.reset(token)

    assert inside["request_id"] == "corr-456"
    assert set(inside) == SHARED_FIELDS | set(CONTEXT_FIELDS) | {"exc_info", "request_id"}

    outside_record = _record()
    _run_handler_filters(handler, outside_record)
    assert handler.formatter is not None
    outside = json.loads(handler.formatter.format(outside_record))
    assert "request_id" not in outside


def test_extras_exception_and_stack_are_preserved():
    try:
        raise ValueError("boom")
    except ValueError:
        record = _record()
        record.levelno = logging.ERROR
        record.levelname = "ERROR"
        record.exc_info = sys.exc_info()
        record.stack_info = "Stack (most recent call last):\n  <stack frame>"
    record.event_id = "evt-1"
    payload = json.loads(JsonFormatter().format(record))

    assert payload["level"] == "ERROR"
    assert payload["event_id"] == "evt-1"
    assert "Traceback (most recent call last)" in payload["exc_info"]
    assert "ValueError: boom" in payload["exc_info"]
    assert payload["stack"] == "Stack (most recent call last):\n  <stack frame>"
    # No filters ran: task context still defaults to "-" (never null).
    assert payload["task_id"] == "-"
    assert payload["task_name"] == "-"
    assert set(payload) == (SHARED_FIELDS | set(CONTEXT_FIELDS) | {"event_id", "exc_info", "stack"})


def test_extra_fields_from_real_logger_call_are_preserved():
    with _captured("tests.log_config") as stream:
        logging.getLogger("tests.log_config").info(
            "handled", extra={"sync_run_id": 17, "target_id": "Plex"}
        )
    (payload,) = _payloads(stream)
    assert payload["sync_run_id"] == 17
    # target_id is a context field: the filter's "-" default wins over the
    # caller extra (context fields are not caller-overridable extras).
    assert payload["target_id"] == "-"
    assert set(payload) == SHARED_FIELDS | set(CONTEXT_FIELDS) | {"exc_info", "sync_run_id"}


def test_custom_core_keys_collection_is_honored_by_formatter():
    record = _record()
    record.trace_key = "should-not-emit"

    default_payload = json.loads(JsonFormatter().format(record))
    assert default_payload["trace_key"] == "should-not-emit"

    custom_payload = json.loads(JsonFormatter(core_keys={"trace_key"}).format(record))
    assert "trace_key" not in custom_payload
    assert custom_payload["message"] == "hello"


def test_core_keys_cannot_be_overwritten_by_extra():
    with _captured("tests.log_config") as stream:
        logging.getLogger("tests.log_config").info(
            "probe",
            extra={
                "service": "evil",
                "version": "0.0.0",
                "timestamp": "1970-01-01T00:00:00Z",
                "level": "BOGUS",
                "logger": "bogus.logger",
                "request_id": "spoofed-outside-request",
            },
        )
    (payload,) = _payloads(stream)
    assert payload["service"] == "ampy3"
    assert payload["version"] == __version__
    assert payload["level"] == "INFO"
    assert payload["logger"] == "tests.log_config"
    assert RFC3339_UTC.fullmatch(payload["timestamp"])
    assert payload["timestamp"] != "1970-01-01T00:00:00Z"
    # Not bound to a request: a caller-supplied request_id never emits.
    assert "request_id" not in payload


def test_bound_request_id_overwrites_spoofed_extra():
    token = request_id_var.set("corr-bound")
    try:
        with _captured("tests.log_config") as stream:
            logging.getLogger("tests.log_config").info("probe", extra={"request_id": "spoofed"})
    finally:
        request_id_var.reset(token)
    (payload,) = _payloads(stream)
    assert payload["request_id"] == "corr-bound"


def test_redaction_covers_message_extras_exception_and_urls():
    logger = logging.getLogger("tests.log_config")
    with _captured("tests.log_config") as stream:
        logger.info("login failed password=planted-secret-1 for user alice")
        logger.info(
            "plain",
            extra={
                "api_key": "planted-secret-2",
                "note": "token=planted-secret-3 for user alice",
            },
        )
        logger.info("postgres://ampy3:planted-secret-6@db:5432/ampy3 refused")
        try:
            raise ValueError("db password=planted-secret-4 refused")
        except ValueError:
            logger.exception("boom Bearer planted-secret-5")
        logger.info("auth header: Authorization=planted-secret-7 done")

    output = stream.getvalue()
    for planted in (
        "planted-secret-1",
        "planted-secret-2",
        "planted-secret-3",
        "planted-secret-4",
        "planted-secret-5",
        "planted-secret-6",
        "planted-secret-7",
    ):
        assert planted not in output
    assert "[REDACTED]" in output
    # Non-secret text survives intact.
    assert "login failed" in output
    assert "user alice" in output
    payloads = _payloads(stream)
    exception_payload = next(p for p in payloads if p["exc_info"])
    assert "Traceback (most recent call last)" in exception_payload["exc_info"]
    assert "Bearer [REDACTED]" in exception_payload["message"]
    note_payload = next(p for p in payloads if p["message"] == "plain")
    assert note_payload["api_key"] == "[REDACTED]"
    assert note_payload["note"] == "token=[REDACTED] for user alice"


def test_redact_text_quoted_and_url_patterns():
    assert redact_text("connect postgres://user:hunter2@db/app") == (
        "connect postgres://user:[REDACTED]@db/app"
    )
    assert "hunter2" not in redact_text('value "my token is hunter2" end')
    assert redact_text("short 'identifier' stays") == "short 'identifier' stays"
    assert redact_text("user=alice region=eu-west") == "user=alice region=eu-west"


def test_setup_token_exemption_is_scoped_to_the_bootstrap_emission():
    # Scoped exemption: ONLY the real bootstrap emission (logger
    # app.startup + the exact get_or_create_setup_token template,
    # the single call site in app/startup.py) survives redaction,
    # because the operator retrieves the per-boot setup token by grepping
    # the logs and the token dies once setup completes.
    with _captured(BOOTSTRAP_LOGGER) as stream:
        logging.getLogger(BOOTSTRAP_LOGGER).warning(BOOTSTRAP_TEMPLATE, "tok-bootstrap-1")
    assert "Ampy3 setup token for this boot: tok-bootstrap-1" in stream.getvalue()

    # The exemption is load-bearing even for a secret-shaped arg value:
    # the same value through the bootstrap emission survives verbatim.
    with _captured(BOOTSTRAP_LOGGER) as stream:
        logging.getLogger(BOOTSTRAP_LOGGER).warning(
            BOOTSTRAP_TEMPLATE, "setup_token=tok-bootstrap-2"
        )
    assert "boot: setup_token=tok-bootstrap-2 (" in stream.getvalue()

    # Same template from any other logger: redacts (no token= gap).
    with _captured("tests.log_config") as stream:
        logging.getLogger("tests.log_config").warning(
            BOOTSTRAP_TEMPLATE, "setup_token=tok-bootstrap-2"
        )
    assert "tok-bootstrap-2" not in stream.getvalue()
    assert "setup_token=[REDACTED]" in stream.getvalue()

    # Bootstrap logger but a different template riding token=: redacts.
    with _captured(BOOTSTRAP_LOGGER) as stream:
        logging.getLogger(BOOTSTRAP_LOGGER).warning("setup_token=%s other_token=%s", "tok1", "tok2")
    output = stream.getvalue()
    assert "tok1" not in output
    assert "tok2" not in output
    assert "other_token=[REDACTED]" in output


def test_bootstrap_exemption_still_redacts_extras_and_exception_text():
    with _captured(BOOTSTRAP_LOGGER) as stream:
        logging.getLogger(BOOTSTRAP_LOGGER).warning(
            BOOTSTRAP_TEMPLATE,
            "tok-bootstrap-extra",
            extra={"api_key": "planted-bootstrap-extra-secret"},
        )
        try:
            raise ValueError("bootstrap failure password=planted-bootstrap-exc-secret")
        except ValueError:
            logging.getLogger(BOOTSTRAP_LOGGER).exception(
                BOOTSTRAP_TEMPLATE,
                "tok-bootstrap-exception",
            )

    payloads = _payloads(stream)
    bootstrap_payload = next(
        payload for payload in payloads if "tok-bootstrap-extra" in payload["message"]
    )
    assert bootstrap_payload["api_key"] == "[REDACTED]"
    assert "planted-bootstrap-extra-secret" not in stream.getvalue()
    exception_payload = next(
        payload for payload in payloads if "tok-bootstrap-exception" in payload["message"]
    )
    assert "planted-bootstrap-exc-secret" not in str(exception_payload["exc_info"])
    assert "password=[REDACTED]" in str(exception_payload["exc_info"])


def test_console_formatter_redacts_like_json_except_bootstrap():
    formatter = TaskContextFormatter(fmt=CONSOLE_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")

    record = _record("login failed password=planted-secret-9")
    assert "planted-secret-9" not in formatter.format(record)
    assert "login failed" in formatter.format(record)

    bootstrap = logging.LogRecord(
        BOOTSTRAP_LOGGER,
        logging.WARNING,
        "startup.py",
        1,
        BOOTSTRAP_TEMPLATE,
        ("tok-bootstrap-3",),
        None,
    )
    assert "tok-bootstrap-3" in formatter.format(bootstrap)
