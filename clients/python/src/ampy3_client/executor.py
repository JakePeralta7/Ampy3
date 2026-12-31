"""Operation execution: request preparation, retries and result mapping.

The executor is the single owner of retries and the only place that turns a raw
response into a typed result or an :class:`~ampy3_client.errors.Ampy3ClientError`.
It never branches on an operation id: method, path, retry safety, timeout,
pagination and models all come from the registry metadata.

Two thin executors share :class:`_ExecutorCore`: :class:`SyncExecutor` sends
through a ``SyncTransport`` and :class:`AsyncExecutor` awaits an
``AsyncTransport``. Everything else -- path rendering, header construction,
retry decisions and error mapping -- is identical and covered by the parity
test.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, NoReturn, cast
from urllib.parse import quote, urlencode

from pydantic import BaseModel, SecretStr, ValidationError
from quoin_client.errors import ResponseTooLargeError as _QuoinResponseTooLargeError

from ._version import __version__
from .errors import (
    Ampy3ClientError,
    ConfigurationError,
    ProblemError,
    ProtocolError,
    RateLimitedError,
    TransportError,
    error_from_response,
)
from .registry import Operation, OperationRegistry, path_placeholders
from .retry import RetryPolicy
from .transport import (
    DEFAULT_TIMEOUT,
    AsyncTransport,
    PreparedRequest,
    RawResponse,
    SyncTransport,
    Timeout,
)

__all__ = [
    "AsyncExecutor",
    "OperationResult",
    "SyncExecutor",
]

Clock = Callable[[], float]
Sleep = Callable[[float], None]
AsyncSleep = Callable[[float], Awaitable[None]]

#: A scalar a caller may put in the query string.
type QueryScalar = str | int | float | bool
#: A value a caller may put in the query string.
type QueryValue = QueryScalar | None | Sequence[QueryScalar]
#: A value a caller may put in the request body.
type BodyValue = BaseModel | Mapping[str, Any] | bytes | None
#: A decoded successful response body.
type ResponseData = BaseModel | Mapping[str, Any] | list[Any] | None

_REDACTED = "[REDACTED]"
_CHAIN_ATTRIBUTES = frozenset({"args", "__cause__", "__context__", "__notes__", "__traceback__"})
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*")
_AUTH_HEADER_RE = re.compile(r"(?i)\b(proxy-authorization|authorization)\s*[:=]\s*[^\r\n]+")
_TOKEN_PAIR_RE = re.compile(
    r"(?i)\b(access[_-]?token|api[_-]?key|password|passwd|refresh[_-]?token|secret|token)"
    r"\s*[:=]\s*[^\s,;&]+"
)


@dataclass(frozen=True, slots=True)
class OperationResult:
    """The typed outcome of one successful logical call."""

    operation_id: str
    status: int
    data: ResponseData
    headers: Mapping[str, str]
    request_id: str | None
    attempts: int


class _ExecutorCore:
    """Transport-independent half of both executors."""

    def __init__(
        self,
        *,
        registry: OperationRegistry,
        base_url: str,
        token: SecretStr,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        if not isinstance(token, SecretStr):
            raise ConfigurationError("the bearer token must be a pydantic SecretStr")
        if not token.get_secret_value().strip():
            raise ConfigurationError("the bearer token must not be empty")
        self._registry = registry
        self._base_url = base_url
        self._token = token
        self._retry = retry if retry is not None else RetryPolicy()
        self._timeout = timeout if timeout is not None else DEFAULT_TIMEOUT
        self._clock = clock

    def _resolve(self, operation_id: str) -> Operation:
        try:
            return self._registry.get(operation_id)
        except KeyError:
            raise ConfigurationError(f"unknown operation id: {operation_id!r}") from None

    @staticmethod
    def _render_path(operation: Operation, path_params: Mapping[str, object] | None) -> str:
        params = dict(path_params or {})
        placeholders = path_placeholders(operation.path)
        unknown = sorted(set(params) - set(placeholders))
        if unknown:
            raise ConfigurationError(
                f"{operation.id}: unexpected path parameter(s): {', '.join(unknown)}"
            )
        missing = [name for name in placeholders if name not in params]
        if missing:
            raise ConfigurationError(
                f"{operation.id}: missing path parameter(s): {', '.join(missing)}"
            )
        path = operation.path
        for name in placeholders:
            path = path.replace("{" + name + "}", quote(str(params[name]), safe=""))
        return path

    def _prepare(
        self,
        operation: Operation,
        *,
        path_params: Mapping[str, object] | None,
        query: Mapping[str, QueryValue] | None,
        body: BodyValue,
        request_id: str | None,
    ) -> PreparedRequest:
        path = self._render_path(operation, path_params)
        url = f"{self._base_url}{path}"
        encoded = _encode_query(query)
        if encoded:
            url = f"{url}?{encoded}"
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token.get_secret_value()}",
            "User-Agent": f"ampy3-client/{__version__}",
        }
        if request_id:
            headers["X-Request-ID"] = request_id
        content = _content(body)
        if content is not None:
            headers["Content-Type"] = "application/json"
        timeout = self._timeout
        if operation.timeout_seconds is not None:
            timeout = replace(timeout, read=operation.timeout_seconds)
        return PreparedRequest(
            method=operation.method,
            url=url,
            headers=headers,
            content=content,
            timeout=timeout,
        )

    def _retry_decision(
        self,
        operation: Operation,
        *,
        attempts: int,
        elapsed: float,
        status: int | None = None,
        transport_error: bool = False,
        retry_after: float | None = None,
    ):
        return self._retry.decide(
            method=operation.method,
            retry_safe=operation.retry_safe,
            attempts=attempts,
            elapsed=elapsed,
            status=status,
            transport_error=transport_error,
            retry_after=retry_after,
        )

    def _map_success(self, operation: Operation, response: RawResponse) -> ResponseData:
        if response.status_code in (204, 205):
            if response.content:
                raise ProtocolError(
                    f"{operation.id} returned {response.status_code} with a body.",
                    status=response.status_code,
                    request_id=response.request_id,
                )
            return None
        if not response.content:
            if operation.response_model is None:
                return None
            raise ProtocolError(
                f"{operation.id} returned an empty body; expected"
                f" {operation.response_model.__name__}.",
                status=response.status_code,
                request_id=response.request_id,
            )
        try:
            payload = json.loads(response.content)
        except (UnicodeDecodeError, ValueError) as exc:
            self._redact_exception(exc)
            raise ProtocolError(
                f"{operation.id} returned a body that is not valid JSON.",
                status=response.status_code,
                request_id=response.request_id,
            ) from exc
        if operation.response_model is None:
            if isinstance(payload, (dict, list)):
                return payload
            raise ProtocolError(
                f"{operation.id} returned a scalar body but declares no model.",
                status=response.status_code,
                request_id=response.request_id,
            )
        try:
            return operation.response_model.model_validate(payload)
        except ValidationError as exc:
            message = (
                f"{operation.id} response did not match"
                f" {operation.response_model.__name__} ({exc.error_count()} error(s))."
            )
            # ValidationError keeps its input inside pydantic-core and cannot be
            # rewritten in place, so chain a redacted stand-in instead and drop
            # the implicit context (the raise happens after the except block).
            cause = RuntimeError(self._redact(str(exc)))
            error = ProtocolError(
                message,
                status=response.status_code,
                request_id=response.request_id,
            )
            error.__cause__ = cause
            error.__suppress_context__ = True
        raise error

    def _redact(self, text: str) -> str:
        return _redact(text, self._token.get_secret_value())

    def _redact_exception(self, exc: BaseException | None, seen: set[int] | None = None) -> None:
        """Redact the bearer token in place from exc and its cause/context chain.

        Every string attribute (problem envelope fields, args, notes and
        arbitrary instance attributes) is rewritten, so str, repr, vars and
        traceback.format_exception cannot leak the token.
        """
        if exc is None:
            return
        if seen is None:
            seen = set()
        if id(exc) in seen:
            return
        seen.add(id(exc))
        secret = self._token.get_secret_value()
        if isinstance(exc, Ampy3ClientError):
            exc.code = _redact(exc.code, secret)
            exc.detail = _redact(exc.detail, secret)
            if exc.title is not None:
                exc.title = _redact(exc.title, secret)
            if exc.problem_type is not None:
                exc.problem_type = _redact(exc.problem_type, secret)
            if exc.instance is not None:
                exc.instance = _redact(exc.instance, secret)
            if exc.request_id is not None:
                exc.request_id = _redact(exc.request_id, secret)
            exc.errors = tuple(
                ProblemError(
                    field=_redact(entry.field, secret),
                    code=_redact(entry.code, secret),
                    detail=_redact(entry.detail, secret),
                )
                for entry in exc.errors
            )
            exc.args = (exc.detail,)
        else:
            try:
                exc.args = _redact_value(exc.args, secret)
            except Exception:
                pass
        notes = getattr(exc, "__notes__", None)
        if notes:
            try:
                exc.__notes__ = _redact_value(notes, secret)
            except Exception:
                pass
        for attribute, value in list(vars(exc).items()):
            if attribute in _CHAIN_ATTRIBUTES:
                continue
            redacted = _redact_value(value, secret)
            if redacted is not value:
                try:
                    setattr(exc, attribute, redacted)
                except Exception:
                    pass
        self._redact_exception(exc.__cause__, seen)
        self._redact_exception(exc.__context__, seen)

    def _transport_error(
        self, operation: Operation, exc: Exception, request_id: str | None
    ) -> Ampy3ClientError:
        if isinstance(exc, _QuoinResponseTooLargeError):
            return ProtocolError(
                f"{operation.method} {operation.path} returned a response that exceeded"
                f" the size limit: {exc}",
                status=None,
                request_id=request_id,
                retryable=False,
            )
        message = self._redact(
            f"{operation.method} {operation.path} failed before a response:"
            f" {type(exc).__name__}: {exc}"
        )
        return TransportError(message, request_id=request_id, retryable=True)


class SyncExecutor(_ExecutorCore):
    """Blocking executor over a :class:`SyncTransport`."""

    def __init__(
        self,
        transport: SyncTransport,
        *,
        registry: OperationRegistry,
        base_url: str,
        token: SecretStr,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = time.sleep,
    ) -> None:
        super().__init__(
            registry=registry,
            base_url=base_url,
            token=token,
            retry=retry,
            timeout=timeout,
            clock=clock,
        )
        self._transport = transport
        self._sleep = sleep

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation, retrying only when policy allows."""
        operation = self._resolve(operation_id)
        prepared = self._prepare(
            operation,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )
        started = self._clock()
        attempts = 0
        while True:
            attempts += 1
            try:
                response = self._transport.send(prepared)
            except Exception as exc:
                elapsed = self._clock() - started
                if not isinstance(exc, _QuoinResponseTooLargeError):
                    decision = self._retry_decision(
                        operation, attempts=attempts, elapsed=elapsed, transport_error=True
                    )
                    if decision.retry:
                        self._sleep(decision.delay or 0.0)
                        continue
                transport_error = self._transport_error(operation, exc, request_id)
                self._redact_exception(exc)
                raise transport_error from exc
            elapsed = self._clock() - started
            if 200 <= response.status_code < 300:
                data = self._map_success(operation, response)
                return OperationResult(
                    operation_id=operation.id,
                    status=response.status_code,
                    data=data,
                    headers=dict(response.headers),
                    request_id=response.request_id,
                    attempts=attempts,
                )
            error = error_from_response(
                status=response.status_code,
                content=response.content,
                headers=response.headers,
                request_id=response.request_id,
            )
            decision = self._retry_decision(
                operation,
                attempts=attempts,
                elapsed=elapsed,
                status=response.status_code,
                retry_after=error.retry_after if isinstance(error, RateLimitedError) else None,
            )
            if decision.retry:
                self._sleep(decision.delay or 0.0)
                continue
            self._raise_error(error)

    def _raise_error(self, error: Ampy3ClientError) -> NoReturn:
        self._redact_exception(error)
        raise error


class AsyncExecutor(_ExecutorCore):
    """Awaitable executor over an :class:`AsyncTransport`; mirrors ``SyncExecutor``."""

    def __init__(
        self,
        transport: AsyncTransport,
        *,
        registry: OperationRegistry,
        base_url: str,
        token: SecretStr,
        retry: RetryPolicy | None = None,
        timeout: Timeout | None = None,
        clock: Clock = time.monotonic,
        sleep: AsyncSleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            registry=registry,
            base_url=base_url,
            token=token,
            retry=retry,
            timeout=timeout,
            clock=clock,
        )
        self._transport = transport
        self._sleep = sleep

    async def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation, retrying only when policy allows."""
        operation = self._resolve(operation_id)
        prepared = self._prepare(
            operation,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )
        started = self._clock()
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await self._transport.send(prepared)
            except Exception as exc:
                elapsed = self._clock() - started
                if not isinstance(exc, _QuoinResponseTooLargeError):
                    decision = self._retry_decision(
                        operation, attempts=attempts, elapsed=elapsed, transport_error=True
                    )
                    if decision.retry:
                        await self._sleep(decision.delay or 0.0)
                        continue
                transport_error = self._transport_error(operation, exc, request_id)
                self._redact_exception(exc)
                raise transport_error from exc
            elapsed = self._clock() - started
            if 200 <= response.status_code < 300:
                data = self._map_success(operation, response)
                return OperationResult(
                    operation_id=operation.id,
                    status=response.status_code,
                    data=data,
                    headers=dict(response.headers),
                    request_id=response.request_id,
                    attempts=attempts,
                )
            error = error_from_response(
                status=response.status_code,
                content=response.content,
                headers=response.headers,
                request_id=response.request_id,
            )
            decision = self._retry_decision(
                operation,
                attempts=attempts,
                elapsed=elapsed,
                status=response.status_code,
                retry_after=error.retry_after if isinstance(error, RateLimitedError) else None,
            )
            if decision.retry:
                await self._sleep(decision.delay or 0.0)
                continue
            self._raise_error(error)

    def _raise_error(self, error: Ampy3ClientError) -> NoReturn:
        self._redact_exception(error)
        raise error


def _encode_query(query: Mapping[str, QueryValue] | None) -> str:
    pairs: list[tuple[str, str]] = []
    for name, value in (query or {}).items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            pairs.extend((name, _scalar(item)) for item in value)
        else:
            pairs.append((name, _scalar(cast("QueryScalar", value))))
    return urlencode(pairs) if pairs else ""


def _scalar(value: QueryScalar) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _content(body: BodyValue) -> bytes | None:
    if body is None:
        return None
    if isinstance(body, BaseModel):
        return body.model_dump_json(exclude_unset=True).encode("utf-8")
    if isinstance(body, Mapping):
        return json.dumps(dict(body)).encode("utf-8")
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    raise ConfigurationError(
        f"request body must be a BaseModel, a mapping or bytes, got {type(body).__name__}"
    )


def _redact_value(value: Any, secret: str) -> Any:
    """Redact every string nested in an exception attribute value."""
    if isinstance(value, str):
        return _redact(value, secret)
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", "replace")
        return _redact(text, secret).encode("utf-8")
    if isinstance(value, tuple):
        return tuple(_redact_value(item, secret) for item in value)
    if isinstance(value, list):
        return [_redact_value(item, secret) for item in value]
    if isinstance(value, dict):
        return {
            _redact_value(key, secret): _redact_value(item, secret) for key, item in value.items()
        }
    return value


def _redact(text: str, secret: str) -> str:
    result = text
    if secret:
        result = result.replace(secret, _REDACTED)
    result = _BEARER_RE.sub(f"Bearer {_REDACTED}", result)
    result = _AUTH_HEADER_RE.sub(rf"\1: {_REDACTED}", result)
    return _TOKEN_PAIR_RE.sub(rf"\1={_REDACTED}", result)
