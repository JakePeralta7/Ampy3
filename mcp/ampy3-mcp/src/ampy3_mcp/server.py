"""ampy3-mcp entrypoint: settings, wiring, logging and stdio startup.

Configuration comes exclusively from environment variables; a single HTTP
client serves the process. Read tools register at import; write tools register
only after settings load and only when the process is not read-only.
"""

from __future__ import annotations

import logging
import math
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from ampy3_client import MAX_TIMEOUT_SECONDS, Ampy3Client, Timeout
from pydantic import SecretStr

from ampy3_mcp import runtime
from ampy3_mcp._version import __version__

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_ROWS = runtime.DEFAULT_MAX_ROWS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """Validated process configuration."""

    url: str
    api_token: SecretStr = field(repr=False)
    timeout: float = _DEFAULT_TIMEOUT
    read_only: bool = True
    max_rows: int = _DEFAULT_MAX_ROWS


def env_bool(name: str, env: Mapping[str, str], default: bool) -> bool:
    """Parse a boolean environment variable, failing closed on bad input."""
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise RuntimeError(f"Invalid boolean for {name}: {raw!r} (use true/false/1/0/yes/no/off)")


def _env_int(name: str, raw: str, *, minimum: int) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"Invalid {name}: {raw!r}") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}: {value!r}")
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate settings from a mapping (defaults to os.environ)."""
    env = os.environ if env is None else env

    url = env.get("AMPY3_URL", "").strip()
    api_token = env.get("AMPY3_API_TOKEN", "").strip()
    if not url:
        raise RuntimeError("AMPY3_URL is required")
    if not api_token:
        raise RuntimeError("AMPY3_API_TOKEN is required")

    timeout_raw = env.get("AMPY3_TIMEOUT", "").strip()
    try:
        timeout = float(timeout_raw) if timeout_raw else _DEFAULT_TIMEOUT
    except ValueError:
        raise RuntimeError(f"Invalid AMPY3_TIMEOUT: {timeout_raw!r}") from None
    if not math.isfinite(timeout):
        raise RuntimeError(f"AMPY3_TIMEOUT must be finite: {timeout!r}")
    if timeout <= 0:
        raise RuntimeError(f"AMPY3_TIMEOUT must be positive: {timeout!r}")

    max_rows_raw = env.get("AMPY3_MAX_ROWS", "").strip()
    max_rows = (
        _env_int("AMPY3_MAX_ROWS", max_rows_raw, minimum=1) if max_rows_raw else _DEFAULT_MAX_ROWS
    )

    return Settings(
        url=url.rstrip("/"),
        api_token=SecretStr(api_token),
        timeout=timeout,
        # Secure by default: unset AMPY3_READ_ONLY means read-only; writes
        # require an explicit AMPY3_READ_ONLY=false.
        read_only=env_bool("AMPY3_READ_ONLY", env, True),
        max_rows=max_rows,
    )


def create_client(settings: Settings) -> Ampy3Client:
    """Build the production HTTP client from validated settings.

    Plain http is only accepted when the operator configured an http URL
    (for example a local instance); TLS verification and redirect refusal
    remain non-configurable inside the client.
    """
    return Ampy3Client(
        settings.url,
        settings.api_token,
        timeout=Timeout(read=min(settings.timeout, MAX_TIMEOUT_SECONDS)),
        allow_insecure_http=settings.url.lower().startswith("http://"),
    )


def register_helpers(read_only: bool) -> None:
    """Apply runtime flags and register write tools unless read-only.

    Read tools register when ampy3_mcp.tools is imported. This function is
    deliberately separate from module import so AMPY3_READ_ONLY takes effect
    before any write tool reaches the MCP registry.
    """
    runtime.set_read_only(read_only)
    if not read_only:
        from ampy3_mcp import tools

        tools.register_writes()


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(runtime._CorrelationFilter())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s",
        handlers=[handler],
    )


def main() -> None:
    """Wire the client and run the stdio MCP server."""
    settings = load_settings()
    runtime.set_read_only(settings.read_only)
    runtime.set_max_rows(settings.max_rows)
    runtime.set_api_token(settings.api_token.get_secret_value())
    _configure_logging()
    if not settings.read_only:
        # The token's scope cannot be attested at startup: GET /api/auth/me
        # returns identity only and there is no introspection endpoint. The
        # Ampy3 API's server-side scope check remains the boundary (hub
        # ADR 0022); see hub ADR 0033 for the Ampy3 access profile.
        logger.warning(
            "write tools enabled; token scope cannot be attested - "
            "the Ampy3 API enforces scope server-side",
            extra={"correlation_id": "init"},
        )

    runtime.set_client(create_client(settings))
    register_helpers(settings.read_only)

    logger.info(
        "server_start",
        extra={
            "correlation_id": "init",
            "version": __version__,
            "read_only": settings.read_only,
            "max_rows": settings.max_rows,
        },
    )
    runtime.mcp.run(transport="stdio")


# Importing the tool package registers every read tool (and defines the
# write-tool registration functions). It imports runtime, not this module, so
# there is no import cycle.
from ampy3_mcp import tools  # noqa: E402,F401

if __name__ == "__main__":
    main()
