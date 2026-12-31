"""X-Request-ID correlation: honor-or-generate, echo, and log binding.

The middleware is the pure-ASGI host wrapper ``RequestIdMiddleware`` in
``app/core/http_middleware.py`` (registered outermost in ``app/main.py``)
around the exact-pinned ``quoin-web`` ASGI middleware. The shared
``request_id_var``/``RequestIdFilter`` come from ``quoin-web`` via
``app/log_config.py`` next to the host-owned Celery ``task_context`` pair.
Real-app cases go through ``main.app`` (TestClient, no lifespan/DB --
``/health`` and the probe-shaped 404 need neither); middleware-unit
cases use the dummy-ASGI pattern from test_task11_security.py.
"""

import logging
import uuid
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app import main
from app.core.http_middleware import MAX_REQUEST_BODY_BYTES, RequestIdMiddleware
from app.log_config import RequestIdFilter, request_id_var, setup_logging, task_context
from app.settings import settings

LOG_LOGGER = "tests.request_id"


def _client() -> TestClient:
    return TestClient(main.app)


def _record() -> logging.LogRecord:
    return logging.LogRecord(LOG_LOGGER, logging.INFO, "test_file.py", 1, "hello", (), None)


class _CapturingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def _captured_logs(logger_name: str):
    """Attach a RequestIdFilter-stamping capture handler to one logger."""
    logger = logging.getLogger(logger_name)
    handler = _CapturingHandler()
    handler.addFilter(RequestIdFilter())
    old_level, old_propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate


async def _logging_app(scope, receive, send):
    await receive()
    logging.getLogger(LOG_LOGGER).info("handling request")
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": body})


# -- Header echo / generation on the real app --------------------------------


def test_request_id_is_outermost_user_middleware():
    # user_middleware[0] is first entered on the request path: binding
    # must happen before the body-limit/session rejection logs below it.
    assert main.app.user_middleware[0].cls is RequestIdMiddleware


def test_request_id_echoed_when_provided_on_real_app():
    response = _client().get("/health", headers={"X-Request-ID": "corr-echo-1"})
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "corr-echo-1"
    # Body untouched by the stamping.
    assert response.json() == {"status": "ok"}


def test_request_id_generated_when_absent_on_real_app():
    client = _client()
    first = client.get("/health")
    request_id = first.headers["x-request-id"]
    assert str(uuid.UUID(request_id)) == request_id
    second = client.get("/health")
    assert second.headers["x-request-id"] != request_id


def test_request_id_echoed_on_probe_shaped_404():
    response = _client().get("/healthz", headers={"X-Request-ID": "corr-404"})
    assert response.status_code == 404
    assert response.headers["x-request-id"] == "corr-404"
    assert response.headers["Content-Type"].startswith("application/problem+json")
    # Same canonical phrase as Starlette's unmatched-route 404 (and the
    # problem envelope title), so the assertion holds with or without a
    # built web/dist SPA mount.
    assert response.json()["detail"] == "Not Found"
    assert response.json()["code"] == "not_found"


def test_request_id_echoed_on_body_limit_413(monkeypatch):
    # The 413 is produced by RequestBodyLimitMiddleware, inside the
    # request-ID middleware: outermost placement still stamps it (and
    # the inner security headers still apply underneath it).
    monkeypatch.setattr(settings, "require_auth", False)
    response = _client().post(
        "/api/v1/syncs/",
        json={"x": "a" * (MAX_REQUEST_BODY_BYTES + 1)},
        headers={"X-Request-ID": "corr-413"},
    )
    assert response.status_code == 413
    assert response.headers["x-request-id"] == "corr-413"
    assert response.headers["Content-Security-Policy-Report-Only"]
    assert response.headers["Content-Type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 413
    assert body["code"] == "payload_too_large"
    assert body["detail"] == "Request body too large"
    assert body["instance"] == "/api/v1/syncs/"
    assert body["request_id"] == "corr-413"


def test_request_id_echoed_on_validation_422():
    class _Body(BaseModel):
        name: str

    api = FastAPI()

    @api.post("/items")
    def create(body: _Body):
        return {"name": body.name}

    response = TestClient(RequestIdMiddleware(api)).post(
        "/items", json={}, headers={"X-Request-ID": "corr-422"}
    )
    assert response.status_code == 422
    assert response.headers["x-request-id"] == "corr-422"


# -- Middleware unit behaviour -------------------------------------------------


def test_downstream_request_id_header_is_replaced_not_duplicated():
    async def downstream(scope, receive, send):
        await receive()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"x-request-id", b"downstream-value"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    response = TestClient(RequestIdMiddleware(downstream)).get(
        "/", headers={"X-Request-ID": "corr-wins"}
    )
    assert response.headers.get_list("x-request-id") == ["corr-wins"]


def test_blank_inbound_request_id_generates_uuid():
    response = TestClient(RequestIdMiddleware(_logging_app)).get(
        "/", headers={"X-Request-ID": "   "}
    )
    request_id = response.headers["x-request-id"]
    assert str(uuid.UUID(request_id)) == request_id


def test_unhandled_exception_500_carries_request_id():
    async def boom(scope, receive, send):
        await receive()
        raise RuntimeError("kaboom")

    client = TestClient(RequestIdMiddleware(boom), raise_server_exceptions=False)
    response = client.get("/", headers={"X-Request-ID": "corr-500"})
    assert response.status_code == 500
    assert response.headers["x-request-id"] == "corr-500"
    assert response.headers["Content-Type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 500
    assert body["code"] == "internal_error"
    assert body["detail"] == "Internal Server Error"
    assert body["instance"] == "/"
    assert body["request_id"] == "corr-500"


def test_unhandled_exception_still_propagates():
    async def boom(scope, receive, send):
        await receive()
        raise RuntimeError("kaboom")

    client = TestClient(RequestIdMiddleware(boom), raise_server_exceptions=True)
    with pytest.raises(RuntimeError, match="kaboom"):
        client.get("/", headers={"X-Request-ID": "corr-raise"})


async def test_non_http_scope_passes_through_unbound():
    seen = {}

    async def downstream(scope, receive, send):
        seen["request_id"] = request_id_var.get()
        await send({"type": "websocket.accept"})

    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "websocket", "headers": [(b"x-request-id", b"corr-ws")]}
    await RequestIdMiddleware(downstream)(scope, receive, send)
    assert seen["request_id"] is None
    assert sent == [{"type": "websocket.accept"}]


@pytest.mark.parametrize(
    "inbound",
    [b"bad id", b"x" * 129, b"\xff", b"bad/id", b"corr@id", b"+leading"],
)
async def test_invalid_inbound_request_id_is_replaced_with_uuid(inbound: bytes):
    sent: list[dict] = []

    async def downstream(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"x-request-id", inbound)],
    }
    await RequestIdMiddleware(downstream)(scope, receive, send)
    header = dict(sent[0]["headers"])[b"x-request-id"].decode("latin-1")
    assert str(uuid.UUID(header)) == header


async def test_inbound_request_id_is_trimmed_before_echo():
    sent: list[dict] = []

    async def downstream(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"x-request-id", b"  corr-trim  ")],
    }
    await RequestIdMiddleware(downstream)(scope, receive, send)
    assert sent[0]["headers"] == [(b"x-request-id", b"corr-trim")]


# -- Log binding ----------------------------------------------------------------


def test_request_id_in_log_record_during_request():
    with _captured_logs(LOG_LOGGER) as records:
        response = TestClient(RequestIdMiddleware(_logging_app)).get(
            "/", headers={"X-Request-ID": "corr-log-1"}
        )
    assert response.headers["x-request-id"] == "corr-log-1"
    assert records
    assert all(record.request_id == "corr-log-1" for record in records)


def test_request_id_does_not_leak_between_or_after_requests():
    client = TestClient(RequestIdMiddleware(_logging_app))
    logger = logging.getLogger(LOG_LOGGER)
    with _captured_logs(LOG_LOGGER) as records:
        client.get("/", headers={"X-Request-ID": "corr-first"})
        logger.info("outside any request")  # emitted after the reset
        client.get("/", headers={"X-Request-ID": "corr-second"})
        logger.info("outside any request again")

    assert [getattr(record, "request_id", None) for record in records] == [
        "corr-first",
        None,
        "corr-second",
        None,
    ]
    # Absent means the attribute is not stamped at all (the JSON
    # formatter omits the field), not merely None-valued.
    assert "request_id" not in records[1].__dict__
    assert "request_id" not in records[3].__dict__


def test_access_log_record_at_response_start_carries_request_id():
    # Uvicorn emits its access line inside send() at response-start,
    # i.e. while this middleware is still inside its try and the ID is
    # bound. Emit at exactly that point in the downstream app.
    async def access_app(scope, receive, send):
        await receive()
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/", "1.1", 200
        )
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    with _captured_logs("uvicorn.access") as records:
        TestClient(RequestIdMiddleware(access_app)).get(
            "/", headers={"X-Request-ID": "corr-access"}
        )
    assert records
    assert all(record.request_id == "corr-access" for record in records)


def test_request_id_filter_stamp_reset_and_none_drop():
    token = request_id_var.set("corr-unit")
    try:
        record = _record()
        assert RequestIdFilter().filter(record) is True
        assert record.request_id == "corr-unit"
    finally:
        request_id_var.reset(token)

    # After reset the filter stamps nothing (no leak into the next
    # context), and a None-valued pre-existing attribute is dropped
    # so the JSON formatter cannot emit "request_id": null.
    after = _record()
    after.request_id = None
    assert RequestIdFilter().filter(after) is True
    assert "request_id" not in after.__dict__


def test_json_formatter_includes_request_id_only_when_bound():
    import json

    setup_logging(level="info", log_format="json")
    handler = logging.getLogger().handlers[0]
    assert any(isinstance(flt, RequestIdFilter) for flt in handler.filters)
    assert handler.formatter is not None

    def render(record: logging.LogRecord) -> dict:
        for flt in handler.filters:
            flt.filter(record)
        return json.loads(handler.formatter.format(record))

    token = request_id_var.set("corr-json")
    try:
        payload = render(_record())
    finally:
        request_id_var.reset(token)
    assert payload["request_id"] == "corr-json"

    # Worker-shaped record (task context set, no request): task fields
    # keep their "-" defaults and request_id is omitted entirely.
    task_token = task_context.set({"task_id": "t-9"})
    try:
        outside = render(_record())
    finally:
        task_context.reset(task_token)
    assert "request_id" not in outside
    assert outside["task_id"] == "t-9"
