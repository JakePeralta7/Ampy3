"""Python client for the Ampy3 sync API.

The client speaks bearer-token auth over Ampy3's existing ``/api/v1`` surface
plus ``GET /api/auth/me``. The base URL is the server origin; operations carry
their full path. Generated wire models live in :mod:`ampy3_client.models`,
typed resources are exposed by :class:`Ampy3Client` and
:class:`AsyncAmpy3Client`, and every operation is also reachable through
``client.execute("<operation id>", ...)``.
"""

from . import models
from ._version import __version__
from .client import Ampy3Client, AsyncAmpy3Client
from .errors import (
    Ampy3ClientError,
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ProblemError,
    ProtocolError,
    RateLimitedError,
    ServerError,
    TransportError,
    ValidationFailedError,
)
from .executor import OperationResult
from .operations import OPERATIONS, default_registry
from .pagination import Page, aiter_all, iter_all
from .registry import Operation, OperationRegistry, PaginationKind, Scope
from .resources import Resources
from .retry import RetryDecision, RetryPolicy
from .transport import (
    MAX_TIMEOUT_SECONDS,
    AsyncTransport,
    HttpxAsyncTransport,
    HttpxSyncTransport,
    PreparedRequest,
    RawResponse,
    SyncTransport,
    Timeout,
    normalize_base_url,
)

__all__ = [
    "MAX_TIMEOUT_SECONDS",
    "OPERATIONS",
    "Ampy3Client",
    "Ampy3ClientError",
    "AsyncAmpy3Client",
    "AsyncTransport",
    "AuthenticationError",
    "ConfigurationError",
    "ConflictError",
    "HttpxAsyncTransport",
    "HttpxSyncTransport",
    "NotFoundError",
    "Operation",
    "OperationRegistry",
    "OperationResult",
    "Page",
    "PaginationKind",
    "PermissionDeniedError",
    "PreparedRequest",
    "ProblemError",
    "ProtocolError",
    "RateLimitedError",
    "RawResponse",
    "Resources",
    "RetryDecision",
    "RetryPolicy",
    "Scope",
    "ServerError",
    "SyncTransport",
    "Timeout",
    "TransportError",
    "ValidationFailedError",
    "__version__",
    "aiter_all",
    "default_registry",
    "iter_all",
    "models",
    "normalize_base_url",
]
