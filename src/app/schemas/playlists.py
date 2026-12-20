"""Playlist request/response schemas."""

from typing import Any

from pydantic import BaseModel


class PlaylistSearchResponse(BaseModel):
    """Response from playlist search."""

    message: str
    playlists: list[dict[str, Any]]


class PlaylistSummary(BaseModel):
    """One target playlist (Plex and Jellyfin share this shape)."""

    title: str
    rating_key: str | None = None
    playlist_id: str | None = None
    summary: str = ""
    track_count: int = 0


class PlaylistSourceSummary(BaseModel):
    """Registered music source metadata (id + display name)."""

    id: str
    name: str


class TrackSource(BaseModel):
    """Source track metadata."""

    source_id: str
    item_id: str | None = None
    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration_ms: int | None = None


class TrackTarget(BaseModel):
    """Matched track in a target media library."""

    target_id: str
    item_id: str
    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration: int | None = None
    # Confidence of the winning match strategy (0..1); None when unknown.
    score: float | None = None


class TrackDetail(BaseModel):
    """Detailed track info with source and targets."""

    source: TrackSource | None = None
    targets: list[TrackTarget] = []
