"""Owner/auth persistence service for Plex SSO and OIDC sign-in.

The auth router stays an HTTP edge (cookies, redirects, rate limiting,
audit); this service owns the config-table reads/writes behind it:
the stable Plex client id, the single-owner record (Plex or OIDC), the
stored owner token, and the Plex target configuration written by setup.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.app.db import AsyncSessionLocal
from src.app.models import Config
from src.app.services.crypto import decrypt_token, encrypt_token

logger = logging.getLogger(__name__)


async def get_plex_client_id() -> str:
    """Return a stable Plex client identifier (persisted in the config table).

    Reads the config row on each call (no process cache) so an update through
    the Settings API takes effect live for the next Plex login/setup request.
    """
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(select(Config).where(Config.key == "plex_client_id"))
        ).scalar_one_or_none()

        if row and row.value:
            return row.value

        new_id = str(uuid.uuid4())
        if row is not None:
            row.value = new_id
        else:
            session.add(Config(key="plex_client_id", value=new_id))
        try:
            await session.commit()
        except IntegrityError:
            # A concurrent first login inserted the row first (mirrors
            # try_register_plex_owner): roll back and re-read the winning id
            # instead of failing with a 500.
            await session.rollback()
            row = (
                await session.execute(select(Config).where(Config.key == "plex_client_id"))
            ).scalar_one_or_none()
            if row is None or not row.value:
                raise
            return row.value
        return new_id


async def get_owner_id() -> str | None:
    """Return the stored owner plex_user_id, or ``None`` if unregistered."""
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(select(Config).where(Config.key == "owner_plex_user_id"))
        ).scalar_one_or_none()
        return row.value if row else None


async def try_register_plex_owner(plex_user_id: str, auth_token: str) -> bool:
    """Atomically claim the owner role; return False if another user won.

    ``config.key`` is a primary key, so two simultaneous first logins cannot
    both insert ``owner_plex_user_id``. The loser gets an IntegrityError and
    re-reads the stored owner instead of trusting its own read-then-write.
    """
    async with AsyncSessionLocal() as session:
        session.add(Config(key="owner_plex_user_id", value=plex_user_id))
        session.add(Config(key="owner_plex_token", value=encrypt_token(auth_token)))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def get_owner_oidc_binding() -> tuple[str | None, str | None]:
    """Return the stored OIDC owner (issuer, subject) pair, if present."""
    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(Config).where(
                        Config.key.in_(("owner_oidc_issuer", "owner_oidc_subject"))
                    )
                )
            )
            .scalars()
            .all()
        )
        values = {row.key: row.value for row in rows}
        return values.get("owner_oidc_issuer"), values.get("owner_oidc_subject")


async def try_register_oidc_owner(owner_id: str, issuer: str, subject: str) -> bool:
    """Atomically claim the owner role for an OIDC identity.

    Inserts the synthetic ``owner_plex_user_id`` key and the OIDC binding rows
    in one transaction. ``config.key`` is a primary key, so a concurrent
    first login (Plex or OIDC) that won the race yields IntegrityError; the
    rows roll back and the caller re-reads the stored owner instead.
    """
    async with AsyncSessionLocal() as session:
        session.add(Config(key="owner_plex_user_id", value=owner_id))
        session.add(Config(key="owner_oidc_issuer", value=issuer))
        session.add(Config(key="owner_oidc_subject", value=subject))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def get_owner_plex_token() -> str | None:
    """Return the owner's Plex token, or ``None`` if not stored."""
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(select(Config).where(Config.key == "owner_plex_token"))
        ).scalar_one_or_none()
        return decrypt_token(row.value) if row else None


async def get_plex_server_url() -> str | None:
    """Return the configured Plex Media Server URL, or ``None``."""
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(select(Config).where(Config.key == "plex_server_url"))
        ).scalar_one_or_none()
        return row.value if row else None


async def save_plex_target(server_url: str, access_token: str) -> None:
    """Persist the verified Plex target (host + encrypted token) and reset it."""
    async with AsyncSessionLocal() as session:
        for key, value in [
            ("plex_host", server_url),
            ("plex_token", encrypt_token(access_token)),
        ]:
            stmt = select(Config).where(Config.key == key)
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row:
                row.value = value
                row.updated_at = datetime.now(UTC)
            else:
                session.add(Config(key=key, value=value, updated_at=datetime.now(UTC)))
        await session.commit()

    from src.app.services.target import TargetService

    TargetService.reset()
