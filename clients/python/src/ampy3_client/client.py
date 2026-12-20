"""Public client facades: synchronous and asynchronous.

Both facades share the registry, the retry policy and the result/error mapping.
Only the transport call and the executor (``send`` vs ``await send``) differ,
which the parity test keeps honest.

The token is held as a :class:`~pydantic.SecretStr`; the only public token
state is :attr:`Ampy3Client.token_configured`. Resource methods are typed
facades over ``execute()``: on the synchronous client they return an
``OperationResult``; on the asynchronous client they return an awaitable.

Ampy3's base URL is the server origin (optionally with a deployment path
prefix), not ``/api/v1``: the operations carry their full ``/api/v1`` or
``/api/auth`` path.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Iterator, Mapping
from types import TracebackType
from typing import Any

from pydantic import SecretStr

from .errors import ConfigurationError
from .executor import (
    AsyncExecutor,
    BodyValue,
    OperationResult,
    QueryValue,
    SyncExecutor,
)
from .operations import default_registry
from .pagination import (
    DEFAULT_MAX_ROWS,
    DEFAULT_PAGE_SIZE,
)
from .pagination import aiter_all as _aiter_all
from .pagination import iter_all as _iter_all
from .registry import OperationRegistry, PaginationKind
from .resources import (
    AuditResource,
    AuthResource,
    ExploreResource,
    MatchRulesResource,
    PlaylistsResource,
    Resources,
    SchedulesResource,
    SourcesResource,
    SyncsResource,
    SystemResource,
    TargetsResource,
)
from .retry import RetryPolicy
from .transport import (
    AsyncTransport,
    HttpxAsyncTransport,
    HttpxSyncTransport,
    SyncTransport,
    Timeout,
    normalize_base_url,
)

__all__ = ["Ampy3Client", "AsyncAmpy3Client"]


def _require_token(token: SecretStr) -> SecretStr:
    if not isinstance(token, SecretStr):
        raise ConfigurationError("the bearer token must be a pydantic SecretStr")
    if not token.get_secret_value().strip():
        raise ConfigurationError("the bearer token must not be empty")
    return token


class Ampy3Client:
    """Synchronous Ampy3 API client.

    ``allow_insecure_http`` is only for an explicit operator opt-in (plain
    http base URL); TLS verification and redirect refusal are not configurable.
    """

    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        timeout: Timeout | None = None,
        retry: RetryPolicy | None = None,
        registry: OperationRegistry | None = None,
        transport: SyncTransport | None = None,
        allow_insecure_http: bool = False,
    ) -> None:
        self._token = _require_token(token)
        self._base_url = normalize_base_url(base_url, allow_insecure_http=allow_insecure_http)
        self._registry = registry if registry is not None else default_registry()
        self._registry.validate()
        self._transport = transport if transport is not None else HttpxSyncTransport()
        self._executor = SyncExecutor(
            self._transport,
            registry=self._registry,
            base_url=self._base_url,
            token=self._token,
            retry=retry,
            timeout=timeout,
        )
        self._resources: Resources[OperationResult] = Resources(self._executor.execute)

    @property
    def token_configured(self) -> bool:
        """Whether a non-empty bearer token is configured (never the token)."""
        return bool(self._token.get_secret_value())

    @property
    def base_url(self) -> str:
        """The normalized server origin (no trailing slash, no API path)."""
        return self._base_url

    @property
    def auth(self) -> AuthResource[OperationResult]:
        return self._resources.auth

    @property
    def audit(self) -> AuditResource[OperationResult]:
        return self._resources.audit

    @property
    def explore(self) -> ExploreResource[OperationResult]:
        return self._resources.explore

    @property
    def match_rules(self) -> MatchRulesResource[OperationResult]:
        return self._resources.match_rules

    @property
    def playlists(self) -> PlaylistsResource[OperationResult]:
        return self._resources.playlists

    @property
    def schedules(self) -> SchedulesResource[OperationResult]:
        return self._resources.schedules

    @property
    def sources(self) -> SourcesResource[OperationResult]:
        return self._resources.sources

    @property
    def syncs(self) -> SyncsResource[OperationResult]:
        return self._resources.syncs

    @property
    def system(self) -> SystemResource[OperationResult]:
        return self._resources.system

    @property
    def targets(self) -> TargetsResource[OperationResult]:
        return self._resources.targets

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation (the escape hatch behind every resource)."""
        return self._executor.execute(
            operation_id,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )

    def iter_all(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_rows: int = DEFAULT_MAX_ROWS,
    ) -> Iterator[Any]:
        """Iterate a limit/offset operation using its registry metadata.

        query holds the operation's other filters; limit and offset are added
        per page. Envelope field names come from the operation
        (items_field/total_field), so audit.logs and syncs.tracks normalize
        without caller hints.
        """
        operation = self._paginated(operation_id)
        base_query = dict(query or {})

        def fetch(offset: int, limit: int) -> OperationResult:
            merged = {**base_query, "offset": offset, "limit": limit}
            return self.execute(operation_id, path_params=path_params, query=merged)

        return _iter_all(
            fetch,
            page_size=page_size,
            max_rows=max_rows,
            items_field=operation.items_field,
            total_field=operation.total_field,
            page_size_cap=operation.page_size_cap,
        )

    def _paginated(self, operation_id: str):
        try:
            operation = self._registry.get(operation_id)
        except KeyError:
            raise ConfigurationError(f"unknown operation id: {operation_id!r}") from None
        if operation.pagination is not PaginationKind.LIMIT_OFFSET:
            raise ConfigurationError(f"{operation_id!r} is not a limit/offset operation")
        return operation

    def close(self) -> None:
        """Close the underlying transport."""
        self._transport.close()

    def __enter__(self) -> Ampy3Client:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r}, token=SecretStr('**********'))"


class AsyncAmpy3Client:
    """Asynchronous Ampy3 API client mirroring :class:`Ampy3Client`.

    Resource methods return awaitables: ``await client.playlists.list()``.
    """

    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        timeout: Timeout | None = None,
        retry: RetryPolicy | None = None,
        registry: OperationRegistry | None = None,
        transport: AsyncTransport | None = None,
        allow_insecure_http: bool = False,
    ) -> None:
        self._token = _require_token(token)
        self._base_url = normalize_base_url(base_url, allow_insecure_http=allow_insecure_http)
        self._registry = registry if registry is not None else default_registry()
        self._registry.validate()
        self._transport = transport if transport is not None else HttpxAsyncTransport()
        self._executor = AsyncExecutor(
            self._transport,
            registry=self._registry,
            base_url=self._base_url,
            token=self._token,
            retry=retry,
            timeout=timeout,
        )
        self._resources: Resources[Awaitable[OperationResult]] = Resources(self._executor.execute)

    @property
    def token_configured(self) -> bool:
        """Whether a non-empty bearer token is configured (never the token)."""
        return bool(self._token.get_secret_value())

    @property
    def base_url(self) -> str:
        """The normalized server origin (no trailing slash, no API path)."""
        return self._base_url

    @property
    def auth(self) -> AuthResource[Awaitable[OperationResult]]:
        return self._resources.auth

    @property
    def audit(self) -> AuditResource[Awaitable[OperationResult]]:
        return self._resources.audit

    @property
    def explore(self) -> ExploreResource[Awaitable[OperationResult]]:
        return self._resources.explore

    @property
    def match_rules(self) -> MatchRulesResource[Awaitable[OperationResult]]:
        return self._resources.match_rules

    @property
    def playlists(self) -> PlaylistsResource[Awaitable[OperationResult]]:
        return self._resources.playlists

    @property
    def schedules(self) -> SchedulesResource[Awaitable[OperationResult]]:
        return self._resources.schedules

    @property
    def sources(self) -> SourcesResource[Awaitable[OperationResult]]:
        return self._resources.sources

    @property
    def syncs(self) -> SyncsResource[Awaitable[OperationResult]]:
        return self._resources.syncs

    @property
    def system(self) -> SystemResource[Awaitable[OperationResult]]:
        return self._resources.system

    @property
    def targets(self) -> TargetsResource[Awaitable[OperationResult]]:
        return self._resources.targets

    async def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        body: BodyValue = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Run one registered operation (the escape hatch behind every resource)."""
        return await self._executor.execute(
            operation_id,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )

    def _paginated(self, operation_id: str):
        try:
            operation = self._registry.get(operation_id)
        except KeyError:
            raise ConfigurationError(f"unknown operation id: {operation_id!r}") from None
        if operation.pagination is not PaginationKind.LIMIT_OFFSET:
            raise ConfigurationError(f"{operation_id!r} is not a limit/offset operation")
        return operation

    def aiter_all(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, QueryValue] | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_rows: int = DEFAULT_MAX_ROWS,
    ) -> AsyncIterator[Any]:
        """Async variant of the synchronous iter_all method."""
        operation = self._paginated(operation_id)
        base_query = dict(query or {})

        async def fetch(offset: int, limit: int) -> OperationResult:
            merged = {**base_query, "offset": offset, "limit": limit}
            return await self.execute(operation_id, path_params=path_params, query=merged)

        return _aiter_all(
            fetch,
            page_size=page_size,
            max_rows=max_rows,
            items_field=operation.items_field,
            total_field=operation.total_field,
            page_size_cap=operation.page_size_cap,
        )

    async def aclose(self) -> None:
        """Close the underlying async transport."""
        await self._transport.aclose()

    async def __aenter__(self) -> AsyncAmpy3Client:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r}, token=SecretStr('**********'))"
