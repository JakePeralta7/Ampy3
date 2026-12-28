"""Minimal Plex auth/API client (raw plex.tv HTTP).

Owns every raw Plex HTTP call the auth router needs: PIN creation and
exchange, user profile, resource discovery, and server identity probing.
The router keeps orchestration, cookies, rate limiting and persistence.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.tls import tls_verify

logger = logging.getLogger(__name__)

PLEX_TV_API = "https://plex.tv/api/v2"
PLEX_AUTH_URL = "https://app.plex.tv/auth"


class PlexAuthClient:
    """Thin async wrapper around the Plex.tv endpoints used by SSO."""

    def __init__(self, timeout: float = 10.0) -> None:
        self._timeout = timeout

    async def create_pin(self, client_id: str) -> dict[str, Any]:
        """Create a strong Plex PIN for *client_id*."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{PLEX_TV_API}/pins",
                params={"strong": "true"},
                headers={
                    "Accept": "application/json",
                    "X-Plex-Client-Identifier": client_id,
                    "X-Plex-Product": "Ampy3",
                },
            )
            resp.raise_for_status()
            return resp.json()

    async def exchange_pin(self, client_id: str, pin_id: int, pin_code: str) -> dict[str, Any]:
        """Exchange a verified PIN for the user's access token payload."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{PLEX_TV_API}/pins/{pin_id}",
                params={"code": pin_code},
                headers={
                    "Accept": "application/json",
                    "X-Plex-Client-Identifier": client_id,
                    "X-Plex-Product": "Ampy3",
                },
            )
            resp.raise_for_status()
            return resp.json()

    async def get_user(self, auth_token: str) -> dict[str, Any]:
        """Fetch the Plex user profile for *auth_token*."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{PLEX_TV_API}/user",
                headers={
                    "Accept": "application/json",
                    "X-Plex-Token": auth_token,
                },
            )
            resp.raise_for_status()
            return resp.json()

    async def get_resources(self, plex_token: str, client_id: str) -> list[dict[str, Any]]:
        """List the Plex resources (servers) visible to *plex_token*."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{PLEX_TV_API}/resources",
                headers={
                    "Accept": "application/json",
                    "X-Plex-Token": plex_token,
                    "X-Plex-Client-Identifier": client_id,
                },
            )
            resp.raise_for_status()
            return resp.json() or []

    async def fetch_machine_identifier(
        self, server_url: str, access_token: str
    ) -> tuple[str | None, str | None]:
        """Return the Plex ``machineIdentifier`` at *server_url*, and error reason if any.

        Calls GET / on the Plex server and parses the XML root element.
        Requires the access_token to authenticate the request.

        Returns: (machine_id, error_reason) where machine_id is None if unreachable/failed.
        """
        url = server_url.rstrip("/")
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return None, "invalid server URL"
            origin = (parsed.scheme, parsed.hostname.lower(), parsed.port)

            # Follow redirects manually: httpx would attach X-Plex-Token to every
            # hop, including redirects to a different origin.
            async with httpx.AsyncClient(
                timeout=15.0, follow_redirects=False, verify=tls_verify()
            ) as client:
                for _ in range(6):
                    resp = await client.get(url, headers={"X-Plex-Token": access_token})
                    location = resp.headers.get("location")
                    if resp.status_code in (301, 302, 303, 307, 308) and location:
                        next_url = urljoin(url, location)
                        next_parsed = urlsplit(next_url)
                        next_origin = (
                            next_parsed.scheme,
                            (next_parsed.hostname or "").lower(),
                            next_parsed.port,
                        )
                        if next_parsed.scheme not in ("http", "https") or next_origin != origin:
                            return None, "cross-origin redirect blocked"
                        url = next_url
                        continue

                    resp.raise_for_status()
                    root = ET.fromstring(resp.text)
                    machine_id = root.get("machineIdentifier", "")
                    return (machine_id or None, None)
            return None, "too many redirects"
        except Exception as exc:
            exc_name = type(exc).__name__
            return (None, f"{exc_name}: {str(exc)}")
