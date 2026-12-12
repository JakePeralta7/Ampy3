"""Plex library sections operations."""

import logging
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from src.app.core.targets.plex.client import PlexClient
from src.app.core.targets.plex_errors import categorize_plex_error
from src.app.core.targets.retry import call_with_retry, is_not_found, to_upstream_error

logger = logging.getLogger(__name__)


class PlexSectionsManager:
    """Handles library sections operations for Plex."""

    def __init__(self, client: PlexClient) -> None:
        self._client = client

    async def get_sections(self) -> list[dict[str, Any]]:
        """Lists all library sections available in Plex.

        Transport/5xx failures raise upstream-unavailable rather than
        reporting an empty section list.
        """

        async def _fetch():
            resp = await self._client.client.get("/library/sections")
            resp.raise_for_status()
            return resp

        try:
            response = await call_with_retry(
                _fetch,
                is_transient=lambda e: categorize_plex_error(e).is_transient,
            )
            root = ET.fromstring(response.text)
            sections = []
            for dir_elem in root.findall(".//Directory"):
                sections.append(
                    {
                        "key": dir_elem.get("key"),
                        "title": dir_elem.get("title"),
                        "type": dir_elem.get("type"),
                        "agent": dir_elem.get("agent"),
                    }
                )
            return sections
        except httpx.HTTPStatusError as e:
            if is_not_found(e):
                return []
            self._client._log_plex_error("get_sections", e)
            raise to_upstream_error("Plex sections", e) from e
        except (httpx.HTTPError, ET.ParseError) as e:
            self._client._log_plex_error("get_sections", e)
            logger.error("Failed to list Plex sections: %s", e)
            raise to_upstream_error("Plex sections", e) from e
