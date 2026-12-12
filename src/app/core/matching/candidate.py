"""Type-safe track candidate model for matching."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class TrackCandidate:
    """Type-safe candidate track from a target library.

    Used throughout the matching pipeline to ensure consistent
    data shape between search strategies, match strategies, and nodes.
    """

    item_id: str
    title: str
    artist_name: str
    album_name: str = ""
    duration_ms: int | None = None
    score: float | None = None
    # Exact-recording identifiers carried by the target's search payload
    # (Jellyfin ``ProviderIds``, Plex ``<Guid>`` elements). Optional: many
    # library entries have none, in which case matching stays fuzzy.
    provider_ids: dict[str, str] = field(default_factory=dict)
    isrc: str | None = None
    guids: dict[str, str] = field(default_factory=dict)
    raw_data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization/legacy compatibility."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrackCandidate | None:
        """Create from dictionary (e.g., legacy target search results).

        Returns None if item_id is missing or empty, as a candidate
        without an identifier is not useful for matching.
        """
        item_id = data.get("item_id") or data.get("id", "")
        if not item_id:
            return None

        known_fields = {
            "item_id",
            "title",
            "artist_name",
            "album_name",
            "duration_ms",
            "score",
            "provider_ids",
            "isrc",
            "guids",
        }
        raw = {k: v for k, v in data.items() if k not in known_fields}

        def _str_dict(value: Any) -> dict[str, str]:
            if not isinstance(value, dict):
                return {}
            return {str(k): str(v) for k, v in value.items() if v not in (None, "")}

        provider_ids = _str_dict(data.get("provider_ids"))
        isrc_value = data.get("isrc")
        isrc = str(isrc_value) if isrc_value else None
        if isrc is None:
            # Jellyfin payloads carry the ISRC inside ProviderIds rather
            # than as a top-level field; surface it as the typed field too.
            for key, value in provider_ids.items():
                if key.lower() == "isrc":
                    isrc = value
                    break
        return cls(
            item_id=item_id,
            title=data.get("title", ""),
            artist_name=data.get("artist_name", ""),
            album_name=data.get("album_name", ""),
            duration_ms=data.get("duration_ms"),
            score=data.get("score"),
            provider_ids=provider_ids,
            isrc=isrc,
            guids=_str_dict(data.get("guids")),
            raw_data=raw,
        )
