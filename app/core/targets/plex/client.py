"""Plex HTTP client management and connection handling."""

import logging
import uuid
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from app import __version__
from app.core.targets.plex_errors import PlexErrorInfo, categorize_plex_error
from app.core.targets.retry import call_with_retry, to_upstream_error
from app.core.tls import tls_verify
from app.core.urls import InvalidServerUrlError, validate_server_url

logger = logging.getLogger(__name__)

# Transport note: the Plex XML API is kept deliberately. The endpoints used
# here (hubs/search, library sections/allLeaves, playlists) are XML-first
# on Plex Media Server, and a JSON migration was explicitly out of scope
# for the integration-modernization pass — the XML parsers already handle
# pagination, Guid elements, and error shapes exercised by the test suite.


def parse_track_guids(track: ET.Element) -> dict[str, str]:
    """Parse a Track element's ``<Guid id="scheme://value"/>`` children.

    Returns ``{scheme: value}`` (e.g. ``{"mbid": "…", "local": "…"}``),
    keeping the first value per scheme. Guids are opportunistic metadata:
    many libraries have none (or only ``local://``), and matching must
    never depend on a MusicBrainz GUID existing.
    """
    guids: dict[str, str] = {}
    for guid_el in track.findall("Guid"):
        raw = (guid_el.get("id") or "").strip()
        if not raw:
            continue
        if "://" in raw:
            scheme, value = raw.split("://", 1)
            scheme = scheme.strip().lower()
            value = value.strip()
            if scheme and value and scheme not in guids:
                guids[scheme] = value
        elif "plex" not in guids:
            guids["plex"] = raw
    return guids


class PlexClient:
    """Manages the Plex HTTP client and connection state."""

    def __init__(self, token: str, base_url: str) -> None:
        try:
            validate_server_url(base_url, field="plex_host")
        except InvalidServerUrlError as exc:
            raise ValueError(f"Invalid plex_host: {exc}") from exc
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._client: httpx.AsyncClient | None = None
        self._machine_identifier: str | None = None
        # Stable per-credential client identifier: derived deterministically
        # (UUIDv5) from the server URL + token, so every Ampy3 instance
        # talking to the same server presents the same identifier across
        # restarts without persisting anything new. The token itself is
        # never sent — only its one-way hash as a UUID.
        self._client_identifier = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"ampy3-plex:{self._base_url}:{token}")
        )

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the lazily-created httpx.AsyncClient.

        The client is created once per target instance and reused for its
        lifetime. Safe because workers run on a single persistent event loop
        (see ``worker.session.run_async``) and FastAPI is single-loop.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, timeout=10.0, verify=tls_verify()
            )
            self._client.headers.update(
                {
                    "X-Plex-Token": self._token,
                    "X-Plex-Client-Identifier": self._client_identifier,
                    "X-Plex-Product": "Ampy3",
                    "X-Plex-Version": __version__,
                    "Content-Type": "application/json",
                }
            )
        return self._client

    @property
    def base_url(self) -> str:
        """Return the base URL."""
        return self._base_url

    @property
    def machine_identifier(self) -> str | None:
        """Return cached machine identifier."""
        return self._machine_identifier

    @property
    def client_identifier(self) -> str:
        """Return the stable X-Plex-Client-Identifier for this client."""
        return self._client_identifier

    @staticmethod
    def _is_transient(error: Exception) -> bool:
        return categorize_plex_error(error).is_transient

    async def _ensure_machine_id(self) -> str:
        """Lazily fetches and caches the Plex server machine identifier."""
        if self._machine_identifier:
            return self._machine_identifier

        async def _fetch_root():
            resp = await self.client.get("/")
            resp.raise_for_status()
            return resp

        try:
            response = await call_with_retry(_fetch_root, is_transient=self._is_transient)
        except (httpx.HTTPStatusError, httpx.RequestError) as e:
            self._log_plex_error("ensure_machine_id", e)
            raise to_upstream_error("Plex machine-id lookup", e) from e
        root = ET.fromstring(response.text)
        self._machine_identifier = root.get("machineIdentifier", "")
        if not self._machine_identifier:
            raise RuntimeError("Could not determine Plex server machine identifier")
        return self._machine_identifier

    def _rating_key(self, item_id: str) -> str:
        """Extracts the numeric rating_key from an item_id.

        Accepts either '/library/metadata/97300' or bare '97300'.
        """
        if item_id.startswith("/library/metadata/"):
            return item_id.split("/")[-1]
        if item_id.startswith("/"):
            return item_id.rsplit("/", 1)[-1]
        return item_id

    async def test_connection(self) -> None:
        """Verify connectivity with the Plex server.

        Failures are re-raised with the categorized reason so the caller (and
        the user running the connection test) sees *why* the call failed —
        a rejected token reads very differently from an unreachable server.
        """

        async def _fetch_sections():
            resp = await self.client.get("/library/sections")
            resp.raise_for_status()
            return resp

        try:
            await call_with_retry(_fetch_sections, is_transient=self._is_transient)
        except (httpx.HTTPStatusError, httpx.RequestError) as e:
            info = categorize_plex_error(e)
            raise RuntimeError(f"Plex connection failed ({info.error_type}): {info.message}") from e

    async def close(self) -> None:
        """Closes the underlying httpx client session."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def _log_plex_error(operation: str, error: Exception) -> PlexErrorInfo:
        """Log a failed Plex API call with its category and retry guidance."""
        info = categorize_plex_error(error)
        logger.log(
            logging.WARNING if info.is_transient else logging.ERROR,
            "Plex %s failed [%s, %s, max %d retries]: %s",
            operation,
            info.error_type,
            "transient" if info.is_transient else "permanent",
            info.max_retries,
            info.message,
        )
        return info
