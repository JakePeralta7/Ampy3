"""Build Dispatch clients: async for API routes, sync for the worker."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import SecretStr

if TYPE_CHECKING:
    from dispatch_client import AsyncDispatchClient, DispatchClient

    from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
    from src.app.models import IntegrationConnection


def _client_kwargs(config: DispatchConnectionConfig, token: str) -> dict[str, Any]:
    """Constructor arguments shared by both facades.

    The audit plugin is imported here (not at module scope) so building the
    registry never pulls the plugin layer in before a client is needed.
    """
    from src.app.core.integrations.dispatch.audit_plugin import (
        Ampy3CorrelationPlugin,
        AuditPlugin,
    )

    return {
        "base_url": config.base_url,
        "token": SecretStr(token),
        "plugins": [Ampy3CorrelationPlugin(), AuditPlugin()],
        "allow_private_network": config.allow_private_network,
        "allow_insecure_http": config.allow_insecure_http,
    }


def _build(
    config: DispatchConnectionConfig, token: str, *, async_: bool
) -> AsyncDispatchClient | DispatchClient:
    from dispatch_client import AsyncDispatchClient, DispatchClient

    kwargs = _client_kwargs(config, token)
    if async_:
        return AsyncDispatchClient(**kwargs)
    return DispatchClient(**kwargs)


def build_client(
    connection: IntegrationConnection, *, async_: bool
) -> AsyncDispatchClient | DispatchClient:
    """Build a client for a persisted connection.

    Validates the stored config and decrypts the write-only token; the
    plaintext never leaves the caller's process.
    """
    from src.app.core.integrations.dispatch.config import DispatchConnectionConfig
    from src.app.services.crypto import decrypt_token

    config = DispatchConnectionConfig.model_validate(dict(connection.config or {}))
    stored_token = (connection.secrets or {}).get("token") or ""
    if not stored_token:
        raise ValueError("Dispatch connection has no token; save one in Settings first.")
    return _build(config, decrypt_token(stored_token), async_=async_)


def build_draft_client(
    config: DispatchConnectionConfig, *, async_: bool
) -> AsyncDispatchClient | DispatchClient:
    """Build a client from validated draft values (token taken from the draft)."""
    if config.token is None or not config.token.get_secret_value():
        raise ValueError("a Dispatch token is required")
    return _build(config, config.token.get_secret_value(), async_=async_)
