"""Request preparation, result mapping, error mapping and retries."""

from __future__ import annotations

import json
import logging
import traceback

import pytest
from pydantic import SecretStr

from ampy3_client.errors import (
    ConfigurationError,
    NotFoundError,
    ProtocolError,
    ServerError,
    TransportError,
    ValidationFailedError,
)
from ampy3_client.executor import AsyncExecutor, SyncExecutor
from ampy3_client.models import SyncTriggerRequest, VersionResponse
from ampy3_client.operations import default_registry
from ampy3_client.registry import Operation, OperationRegistry, Scope
from ampy3_client.retry import RetryPolicy
from ampy3_client.testing import AsyncFakeTransport, FakeTransport, make_problem, make_response

BASE_URL = "https://ampy3.example.test"
VERSION_BODY = {
    "version": "0.1.35",
    "repository_url": "https://github.com/JakePeralta7/Ampy3",
}


def _executor(
    transport: FakeTransport,
    *,
    registry: OperationRegistry | None = None,
    retry: RetryPolicy | None = None,
    sleep=None,
    clock=None,
    token: SecretStr | None = None,
) -> SyncExecutor:
    return SyncExecutor(
        transport,
        registry=registry if registry is not None else default_registry(),
        base_url=BASE_URL,
        token=token or SecretStr("amp_fake-token"),
        retry=retry,
        sleep=sleep or (lambda seconds: None),
        clock=clock or (lambda: 0.0),
    )


def _custom_registry(**overrides) -> OperationRegistry:
    values = {
        "id": "test.get",
        "method": "GET",
        "path": "/api/v1/things/{thing_id}",
        "resource": "test",
        "required_scope": Scope.READ,
        "request_model": None,
        "response_model": None,
        "path_params": ("thing_id",),
    }
    values.update(overrides)
    return OperationRegistry([Operation(**values)])


def test_success_validates_the_typed_model_and_sets_auth() -> None:
    transport = FakeTransport([make_response(200, VERSION_BODY, headers={"x-request-id": "rid-1"})])
    result = _executor(transport).execute("system.version")
    assert isinstance(result.data, VersionResponse)
    assert result.data.version == "0.1.35"
    assert result.status == 200
    assert result.request_id == "rid-1"
    assert result.attempts == 1
    request = transport.requests[0]
    assert request.url == f"{BASE_URL}/api/v1/system/version"
    assert request.headers["Authorization"] == "Bearer amp_fake-token"
    assert request.headers["Accept"] == "application/json"


def test_path_and_query_are_rendered_and_encoded() -> None:
    transport = FakeTransport([make_response(200, {"ok": True})])
    _executor(transport, registry=_custom_registry()).execute(
        "test.get",
        path_params={"thing_id": "a b/c"},
        query={"q": "x y", "n": 2, "flag": True, "skip": None, "many": [1, 2]},
    )
    assert (
        transport.requests[0].url
        == f"{BASE_URL}/api/v1/things/a%20b%2Fc?q=x+y&n=2&flag=true&many=1&many=2"
    )


def test_request_id_header_is_set_when_supplied() -> None:
    transport = FakeTransport([make_response(200, {"ok": True})])
    _executor(transport, registry=_custom_registry()).execute(
        "test.get", path_params={"thing_id": "1"}, request_id="corr-9"
    )
    assert transport.requests[0].headers["X-Request-ID"] == "corr-9"


def test_pydantic_body_is_serialized_without_unset_defaults() -> None:
    registry = _custom_registry(
        id="test.post",
        method="POST",
        required_scope=Scope.WRITE,
        path="/api/v1/things",
        path_params=(),
    )
    transport = FakeTransport([make_response(200, {"ok": True})])
    body = SyncTriggerRequest(playlist_url="https://music.example.test/playlist/1")
    _executor(transport, registry=registry).execute("test.post", body=body)
    request = transport.requests[0]
    assert json.loads(request.content) == {"playlist_url": "https://music.example.test/playlist/1"}
    assert request.headers["Content-Type"] == "application/json"


def test_mapping_body_is_serialized() -> None:
    registry = _custom_registry(
        id="test.post",
        method="POST",
        required_scope=Scope.WRITE,
        path="/api/v1/things",
        path_params=(),
    )
    transport = FakeTransport([make_response(200, {"ok": True})])
    _executor(transport, registry=registry).execute("test.post", body={"a": 1})
    assert transport.requests[0].content == b'{"a": 1}'


def test_no_content_success_returns_none() -> None:
    registry = _custom_registry(id="test.delete", method="DELETE", required_scope=Scope.WRITE)
    transport = FakeTransport([make_response(204)])
    result = _executor(transport, registry=registry).execute(
        "test.delete", path_params={"thing_id": "1"}
    )
    assert result.status == 204
    assert result.data is None


def test_no_content_with_a_body_is_a_protocol_error() -> None:
    registry = _custom_registry(id="test.delete", method="DELETE", required_scope=Scope.WRITE)
    transport = FakeTransport([make_response(204, {"unexpected": True})])
    with pytest.raises(ProtocolError):
        _executor(transport, registry=registry).execute(
            "test.delete", path_params={"thing_id": "1"}
        )


def test_empty_body_for_a_typed_response_is_a_protocol_error() -> None:
    transport = FakeTransport([make_response(200)])
    with pytest.raises(ProtocolError, match="empty body"):
        _executor(transport).execute("system.version")


def test_invalid_json_is_a_protocol_error() -> None:
    from ampy3_client.transport import RawResponse

    transport = FakeTransport(
        [RawResponse(status_code=200, headers={}, content=b"not json", request_id=None)]
    )
    with pytest.raises(ProtocolError, match="not valid JSON"):
        _executor(transport).execute("system.version")


def test_schema_mismatch_is_a_protocol_error() -> None:
    transport = FakeTransport([make_response(200, {"version": 1})])
    with pytest.raises(ProtocolError, match="did not match"):
        _executor(transport).execute("system.version")


def test_problem_response_maps_to_the_typed_error() -> None:
    transport = FakeTransport(
        [
            make_problem(
                404,
                code="not_found",
                detail="Playlist not found",
                request_id="rid-404",
                errors=[{"field": "sync_id", "code": "missing", "detail": "no such sync"}],
            )
        ]
    )
    with pytest.raises(NotFoundError) as info:
        _executor(transport).execute("schedules.get", path_params={"sync_id": 7})
    error = info.value
    assert error.code == "not_found"
    assert error.detail == "Playlist not found"
    assert error.request_id == "rid-404"
    assert error.fields == {"sync_id": ["no such sync"]}


def test_transient_5xx_is_retried_then_succeeds(sleep_recorder) -> None:
    transport = FakeTransport(
        [
            make_problem(503, code="service_unavailable", detail="try later"),
            make_response(200, VERSION_BODY),
        ]
    )
    result = _executor(transport, sleep=sleep_recorder).execute("system.version")
    assert result.attempts == 2
    assert len(transport.requests) == 2
    assert len(sleep_recorder.calls) == 1
    assert sleep_recorder.calls[0] > 0


def test_429_honours_retry_after(sleep_recorder) -> None:
    transport = FakeTransport(
        [
            make_problem(
                429, code="rate_limited", detail="slow down", headers={"Retry-After": "7"}
            ),
            make_response(200, VERSION_BODY),
        ]
    )
    result = _executor(transport, sleep=sleep_recorder).execute("system.version")
    assert result.attempts == 2
    assert sleep_recorder.calls == [7.0]


def test_post_is_never_retried() -> None:
    registry = _custom_registry(
        id="test.post",
        method="POST",
        required_scope=Scope.WRITE,
        path="/api/v1/things",
        path_params=(),
    )
    transport = FakeTransport([make_problem(503, code="service_unavailable", detail="down")])
    with pytest.raises(ServerError):
        _executor(transport, registry=registry).execute("test.post")
    assert len(transport.requests) == 1


def test_transport_failure_is_retried_for_a_safe_method() -> None:
    transport = FakeTransport([RuntimeError("connection reset"), make_response(200, VERSION_BODY)])
    result = _executor(transport).execute("system.version")
    assert result.attempts == 2


def test_transport_failure_is_not_hidden_for_post() -> None:
    registry = _custom_registry(
        id="test.post",
        method="POST",
        required_scope=Scope.WRITE,
        path="/api/v1/things",
        path_params=(),
    )
    transport = FakeTransport([RuntimeError("connection reset")])
    with pytest.raises(TransportError, match="connection reset"):
        _executor(transport, registry=registry).execute("test.post")


def test_transport_errors_never_leak_the_token() -> None:
    secret = "amp_super-secret-value"
    transport = FakeTransport([RuntimeError(f"failed while sending {secret}")])
    with pytest.raises(TransportError) as info:
        _executor(transport, token=SecretStr(secret), retry=RetryPolicy(max_attempts=1)).execute(
            "system.version"
        )
    assert secret not in str(info.value)
    assert "[REDACTED]" in str(info.value)


def test_unknown_operation_id_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="unknown operation id"):
        _executor(FakeTransport()).execute("nope.nope")


def test_path_parameter_validation() -> None:
    with pytest.raises(ConfigurationError, match="missing path parameter"):
        _executor(FakeTransport()).execute("schedules.get")
    with pytest.raises(ConfigurationError, match="unexpected path parameter"):
        _executor(FakeTransport()).execute("schedules.get", path_params={"sync_id": 1, "extra": 2})


def test_operation_timeout_overrides_the_read_timeout() -> None:
    registry = _custom_registry(timeout_seconds=1.5)
    transport = FakeTransport([make_response(200, {"ok": True})])
    _executor(transport, registry=registry).execute("test.get", path_params={"thing_id": "1"})
    assert transport.requests[0].timeout.read == 1.5


def test_retry_policy_is_bounded() -> None:
    transport = FakeTransport(
        [make_problem(503, code="service_unavailable", detail="down") for _ in range(5)]
    )
    policy = RetryPolicy(max_attempts=2)
    with pytest.raises(ServerError):
        _executor(transport, retry=policy).execute("system.version")
    assert len(transport.requests) == 2


def _token_problem(status: int, token: str):
    return make_problem(
        status,
        code=f"code_{token}",
        detail=f"detail {token}",
        title=f"title {token}",
        request_id=f"rid-{token}",
        errors=[
            {
                "field": f"field_{token}",
                "code": f"error_code_{token}",
                "detail": f"error detail {token}",
            }
        ],
    )


def _assert_clean(token: str, *values: object) -> None:
    for value in values:
        assert token not in repr(value)
        assert token not in str(value)


def test_problem_redaction_covers_every_string_attribute_and_traceback() -> None:
    token = "amp_super-secret-value"
    transport = FakeTransport([_token_problem(422, token)])
    with pytest.raises(ValidationFailedError) as info:
        _executor(transport, token=SecretStr(token)).execute("system.version")
    error = info.value
    formatted = "".join(traceback.format_exception(error))
    _assert_clean(
        token,
        error,
        vars(error),
        error.args,
        error.fields,
        [entry.field for entry in error.errors],
        [entry.code for entry in error.errors],
        [entry.detail for entry in error.errors],
        formatted,
    )
    assert error.title is not None and "[REDACTED]" in error.title
    assert error.detail.startswith("detail [REDACTED]")
    assert all(
        "[REDACTED]" in message for messages in error.fields.values() for message in messages
    )


def test_transport_error_redacts_the_cause_and_context_chain() -> None:
    token = "amp_super-secret-value"
    try:
        try:
            raise ValueError(f"inner failure {token}")
        except ValueError as inner:
            raise RuntimeError(f"outer failure {token}") from inner
    except RuntimeError as failure:
        failure.add_note(f"note {token}")
        cause = failure
    transport = FakeTransport([cause])
    with pytest.raises(TransportError) as info:
        _executor(transport, token=SecretStr(token), retry=RetryPolicy(max_attempts=1)).execute(
            "system.version"
        )
    error = info.value
    assert error.__cause__ is cause
    formatted = "".join(traceback.format_exception(error))
    _assert_clean(
        token,
        error,
        vars(error),
        cause,
        vars(cause),
        cause.args,
        cause.__notes__,
        cause.__cause__,
        vars(cause.__cause__),
        cause.__cause__.args,
        cause.__context__,
        formatted,
    )


def test_a_logged_traceback_never_contains_the_token(caplog) -> None:
    token = "amp_super-secret-value"
    transport = FakeTransport([_token_problem(500, token)])
    logger = logging.getLogger("ampy3_client.test")
    with caplog.at_level(logging.ERROR, logger=logger.name):
        try:
            _executor(transport, token=SecretStr(token)).execute("system.version")
        except ServerError:
            logger.exception("request failed")
    assert token not in caplog.text
    assert "[REDACTED]" in caplog.text


async def test_async_problem_redaction_matches_the_sync_executor() -> None:
    token = "amp_super-secret-value"
    transport = AsyncFakeTransport([_token_problem(404, token)])
    executor = AsyncExecutor(
        transport,
        registry=default_registry(),
        base_url=BASE_URL,
        token=SecretStr(token),
    )
    with pytest.raises(NotFoundError) as info:
        await executor.execute("schedules.get", path_params={"sync_id": 1})
    error = info.value
    formatted = "".join(traceback.format_exception(error))
    _assert_clean(token, error, vars(error), error.fields, formatted)


def test_a_validation_cause_is_replaced_with_a_redacted_stand_in() -> None:
    token = "amp_super-secret-value"
    transport = FakeTransport(
        [make_response(200, {"version": [token], "repository_url": "https://example.test"})]
    )
    with pytest.raises(ProtocolError) as info:
        _executor(transport, token=SecretStr(token)).execute("system.version")
    error = info.value
    formatted = "".join(traceback.format_exception(error))
    _assert_clean(token, error, vars(error), error.__cause__, vars(error.__cause__), formatted)
    assert error.__context__ is None


def test_executor_rejects_an_empty_token() -> None:
    with pytest.raises(ConfigurationError, match="must not be empty"):
        SyncExecutor(
            FakeTransport(),
            registry=default_registry(),
            base_url=BASE_URL,
            token=SecretStr("   "),
        )


def test_response_too_large_maps_to_non_retryable_protocol_error() -> None:
    from quoin_client.errors import ResponseTooLargeError

    transport = FakeTransport([ResponseTooLargeError("response body exceeded 16 bytes limit")])
    with pytest.raises(ProtocolError) as info:
        _executor(transport).execute("system.version")
    error = info.value
    assert error.retryable is False
    assert "exceeded the size limit" in error.detail
    assert len(transport.requests) == 1


async def test_async_response_too_large_maps_to_non_retryable_protocol_error() -> None:
    from quoin_client.errors import ResponseTooLargeError

    transport = AsyncFakeTransport([ResponseTooLargeError("response body exceeded 16 bytes limit")])
    executor = AsyncExecutor(
        transport,
        registry=default_registry(),
        base_url=BASE_URL,
        token=SecretStr("amp_fake-token"),
        retry=RetryPolicy(),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(ProtocolError) as info:
        await executor.execute("system.version")
    error = info.value
    assert error.retryable is False
    assert "exceeded the size limit" in error.detail
    assert len(transport.requests) == 1
