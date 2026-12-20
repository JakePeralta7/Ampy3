"""Read-only enforcement at the client seam.

Registration already hides write tools in read-only mode; this proxy is the
second seam: even a write helper reached directly (a test, a future refactor,
a bug) cannot send an unsafe request while the process is read-only. The API
server's scope enforcement remains the authorization boundary (ADR 0022).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ampy3_client import OperationRegistry, OperationResult, default_registry
from ampy3_client.registry import SAFE_METHODS

if TYPE_CHECKING:
    from ampy3_client import Ampy3Client

__all__ = ["ReadOnlyGuard"]


class ReadOnlyGuard:
    """Client proxy that refuses unsafe operations while the process is read-only."""

    def __init__(self, client: Ampy3Client, *, registry: OperationRegistry | None = None) -> None:
        self._client = client
        self._registry = registry if registry is not None else default_registry()

    @property
    def wrapped(self) -> Ampy3Client:
        """The guarded client (tests inspect it; tools never need it)."""
        return self._client

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        request_id: str | None = None,
    ) -> OperationResult:
        """Refuse writes while read-only, then delegate to the client."""
        # Local import: runtime owns the error type and the read-only flag, and
        # guards must not import runtime at module load (runtime imports this).
        from ampy3_mcp import runtime

        try:
            operation = self._registry.get(operation_id)
        except KeyError:
            raise runtime.Ampy3McpError(
                "CONFIG_ERROR", f"unknown operation id: {operation_id!r}"
            ) from None
        if runtime.is_read_only() and operation.method not in SAFE_METHODS:
            raise runtime.Ampy3McpError(
                "READ_ONLY",
                f"{operation_id} is a write operation; set AMPY3_READ_ONLY=false to enable writes",
            )
        return self._client.execute(
            operation_id,
            path_params=path_params,
            query=query,
            body=body,
            request_id=request_id,
        )
