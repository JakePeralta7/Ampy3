"""Shared runtime state for ampy3-mcp.

This module is the leaf dependency for tool helpers: it owns the single MCP
server instance, the injected client (wrapped by the read-only guard), the
per-call correlation ID, the tool annotations, the read-only gate and the
RFC 9457 error mapping. Keeping it separate from server.py avoids the import
cycle between the entrypoint and the helper modules.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from functools import wraps
from typing import Any

from ampy3_client import (
    Ampy3Client,
    Ampy3ClientError,
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ProtocolError,
    RateLimitedError,
    ServerError,
    TransportError,
    ValidationFailedError,
)
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ampy3_mcp._version import __version__
from ampy3_mcp.guards import ReadOnlyGuard
from ampy3_mcp.redaction import SENSITIVE_KEY, safe_message
from ampy3_mcp.results import UpstreamPayloadError

_NAME = "ampy3-mcp"
DEFAULT_MAX_ROWS = 100

logger = logging.getLogger(__name__)

mcp = MCPServer(
    _NAME,
    title="Ampy3",
    description=(
        "Ampy3 sync API over MCP: playlists, Explore, syncs, schedules, match "
        "rules, targets, sources, audit logs and system status."
    ),
    instructions=(
        "Ampy3 MCP. Read tools are always available. Write tools are registered "
        "only when AMPY3_READ_ONLY=false, and they need a token with write scope; "
        "destructive tools additionally require confirm=true. List tools return "
        "items, total_count, returned_count, has_more and next_page, capped by "
        "AMPY3_MAX_ROWS. Never invent ids: query them first."
    ),
    version=__version__,
)

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
WRITE_SAFE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
WRITE_DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)

#: Canonical HTTP status -> coded error table, pinned by the golden snapshot.
STATUS_CODES: dict[int, str] = {
    400: "INVALID_INPUT",
    401: "AUTH_FAILED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "INVALID_INPUT",
    429: "RATE_LIMITED",
}

correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

# Secure by default: read-only until server.main applies the setting.
READ_ONLY_MODE = True
MAX_ROWS = DEFAULT_MAX_ROWS

_guard: ReadOnlyGuard | None = None
_secrets: tuple[str, ...] = ()


class Ampy3McpError(ToolError):
    """An anticipated tool failure with a machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def set_client(client: Ampy3Client | None) -> None:
    """Inject the client; it is wrapped in the read-only guard."""
    global _guard
    _guard = None if client is None else ReadOnlyGuard(client)


def get_client() -> ReadOnlyGuard:
    """Return the guarded client, failing closed if none was wired."""
    if _guard is None:
        raise Ampy3McpError("CONFIG_ERROR", "Ampy3 client is not configured")
    return _guard


def set_api_token(token: str) -> None:
    """Remember the configured token so messages can redact it verbatim."""
    global _secrets
    _secrets = (token,) if token else ()


def set_read_only(value: bool) -> None:
    """Record whether the process is running read-only."""
    global READ_ONLY_MODE
    READ_ONLY_MODE = value


def is_read_only() -> bool:
    """Whether writes are currently refused."""
    return READ_ONLY_MODE


def ensure_writes_allowed() -> None:
    """Fail closed when a write reaches a read-only process."""
    if READ_ONLY_MODE:
        raise Ampy3McpError(
            "READ_ONLY",
            "write operations are disabled; set AMPY3_READ_ONLY=false to enable them",
        )


def set_max_rows(value: int) -> None:
    """Set the hard cap on rows returned by a paginated list tool."""
    global MAX_ROWS
    MAX_ROWS = value


def get_max_rows() -> int:
    """Return the configured row cap for paginated list tools."""
    return MAX_ROWS


def require_confirm(confirm: bool, action: str) -> None:
    """Require an explicit confirmation for a destructive operation."""
    if not confirm:
        raise Ampy3McpError(
            "CONFIRMATION_REQUIRED",
            f"{action}: pass confirm=true to proceed",
        )


def new_correlation_id() -> str:
    """Generate a short id used in logs and result envelopes."""
    return uuid.uuid4().hex[:12]


def get_correlation_id() -> str | None:
    """Return the correlation id for the current tool call, if any."""
    return correlation_id.get()


def current_query_id() -> str:
    """Return the current correlation id for result envelopes."""
    return get_correlation_id() or ""


class _CorrelationFilter(logging.Filter):
    """Give records from third-party libraries a correlation id."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = get_correlation_id() or "init"
        return True


_MAX_SAFE_ARG_TEXT = 200
_BULK_ARG_TYPES = (Mapping, list, tuple, set, frozenset)


def _safe_arg_text(value: Any) -> str:
    """Bound one argument's log text without rendering a huge payload."""
    if isinstance(value, (bytes, bytearray)):
        return f"<{type(value).__name__} len={len(value)}>"
    if isinstance(value, _BULK_ARG_TYPES):
        return f"<{type(value).__name__} len={len(value)}>"
    return str(value)[:_MAX_SAFE_ARG_TEXT]


def _safe_args(
    fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Build a log-safe argument summary; secrets and bulk data are hidden."""
    try:
        bound: dict[Any, Any] = inspect.signature(fn).bind_partial(*args, **kwargs).arguments
    except TypeError:
        bound = dict(enumerate(args)) | kwargs

    safe: dict[str, Any] = {}
    for key, value in bound.items():
        if key == "client":
            continue
        if SENSITIVE_KEY.search(str(key)):
            safe[str(key)] = "[REDACTED]"
        else:
            safe[str(key)] = _safe_arg_text(value)
    return safe


def code_for_status(status: int | None) -> str:
    """Map an HTTP status to the coded error table."""
    if status is None:
        return "HTTP_ERROR"
    if status in STATUS_CODES:
        return STATUS_CODES[status]
    if 500 <= status < 600:
        return "UPSTREAM_ERROR"
    return "HTTP_ERROR"


def _code_for_error(exc: Ampy3ClientError) -> str:
    checks: tuple[tuple[type[BaseException], str], ...] = (
        (AuthenticationError, "AUTH_FAILED"),
        (PermissionDeniedError, "FORBIDDEN"),
        (NotFoundError, "NOT_FOUND"),
        (ConflictError, "CONFLICT"),
        (ValidationFailedError, "INVALID_INPUT"),
        (RateLimitedError, "RATE_LIMITED"),
        (ServerError, "UPSTREAM_ERROR"),
        (TransportError, "UPSTREAM_ERROR"),
        (ProtocolError, "UPSTREAM_ERROR"),
        (ConfigurationError, "CONFIG_ERROR"),
    )
    for error_type, code in checks:
        if isinstance(exc, error_type):
            return code
    status = getattr(exc, "status", None)
    if isinstance(status, int) and not isinstance(status, bool):
        return code_for_status(status)
    return "HTTP_ERROR"


def _problem_detail(exc: Ampy3ClientError) -> str:
    """Render the RFC 9457 problem members without leaking credentials."""
    parts: list[str] = []
    status = getattr(exc, "status", None)
    if isinstance(status, int) and not isinstance(status, bool):
        parts.append(f"HTTP {status}")
    problem_code = getattr(exc, "code", None)
    if problem_code:
        parts.append(str(problem_code))
    detail = getattr(exc, "detail", None) or getattr(exc, "message", None)
    if not detail:
        detail = str(exc) or exc.__class__.__name__
    parts.append(str(detail))
    text = ": ".join(parts)
    errors = getattr(exc, "errors", None) or ()
    fields: list[str] = []
    for entry in errors:
        field = getattr(entry, "field", None)
        message = getattr(entry, "detail", None)
        if field and message:
            fields.append(f"{field}: {message}")
    if fields:
        text += " fields=[" + ", ".join(fields) + "]"
    request_id = getattr(exc, "request_id", None)
    if request_id:
        text += f" request_id={request_id}"
    return safe_message(text, secrets=_secrets)


def error_from_client_error(exc: Ampy3ClientError) -> Ampy3McpError:
    """Translate an ampy3-client error into a coded MCP tool error."""
    return Ampy3McpError(_code_for_error(exc), _problem_detail(exc))


def ampy3_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map helper failures to ToolError so the model sees a useful message."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        cid = new_correlation_id()
        token = correlation_id.set(cid)
        logger.debug(
            "tool_call_start",
            extra={
                "correlation_id": cid,
                "tool": fn.__name__,
                "safe_args": _safe_args(fn, args, kwargs),
            },
        )
        try:
            result = fn(*args, **kwargs)
        except Ampy3McpError, ToolError:
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__},
            )
            raise
        except Ampy3ClientError as exc:
            mapped = error_from_client_error(exc)
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__, "error": str(mapped)},
            )
            raise mapped from exc
        except UpstreamPayloadError as exc:
            message = safe_message(exc, secrets=_secrets)
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__, "error": message},
            )
            raise Ampy3McpError("UPSTREAM_ERROR", message) from exc
        except ValueError as exc:
            message = safe_message(exc, secrets=_secrets)
            logger.error(
                "tool_call_error",
                extra={"correlation_id": cid, "tool": fn.__name__, "error": message},
            )
            raise Ampy3McpError("INVALID_INPUT", message) from exc
        except Exception as exc:  # unexpected bug: keep details server-side only
            message = safe_message(exc, secrets=_secrets)
            logger.exception(
                "tool_call_crash",
                extra={"correlation_id": cid, "tool": fn.__name__},
            )
            raise Ampy3McpError("INTERNAL_ERROR", f"{exc.__class__.__name__}: {message}") from exc
        else:
            logger.debug(
                "tool_call_end",
                extra={"correlation_id": cid, "tool": fn.__name__, "success": True},
            )
            return result
        finally:
            correlation_id.reset(token)

    return wrapper


__all__ = [
    "DEFAULT_MAX_ROWS",
    "MAX_ROWS",
    "READ_ONLY",
    "READ_ONLY_MODE",
    "STATUS_CODES",
    "WRITE_DESTRUCTIVE",
    "WRITE_SAFE",
    "Ampy3McpError",
    "_CorrelationFilter",
    "ampy3_errors",
    "code_for_status",
    "current_query_id",
    "ensure_writes_allowed",
    "error_from_client_error",
    "get_client",
    "get_correlation_id",
    "get_max_rows",
    "is_read_only",
    "logger",
    "mcp",
    "new_correlation_id",
    "require_confirm",
    "safe_message",
    "set_api_token",
    "set_client",
    "set_max_rows",
    "set_read_only",
]
