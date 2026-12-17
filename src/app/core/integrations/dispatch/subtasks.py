"""Per-track subtask decision, identity and content builders.

Subtasks are opt-in, bounded and never drive parent resolution. This module
is pure: the reconcile engine calls :func:`decide_subtask` for every unique
listed track and uses the builders/keys here for Dispatch writes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from src.app.core.integrations.dispatch.managed_block import (
    canonical_link,
    clean_text,
    description_hash,
    document_node,
    link_node,
    paragraph_node,
    text_node,
)

SUBTASK_MARKER_PREFIX = "<!-- ampy3:subtask:v1:"
SUBTASK_MARKER_SUFFIX = " -->"

REASON_MODE_OFF = "mode_off"
REASON_BELOW_PERSISTENCE = "below_persistence"
REASON_CAP_REACHED = "cap_reached"
REASON_EXISTS = "exists"
REASON_OPERATOR_OWNED = "operator_owned"

SUBTASK_REASONS = frozenset(
    {
        REASON_MODE_OFF,
        REASON_BELOW_PERSISTENCE,
        REASON_CAP_REACHED,
        REASON_EXISTS,
        REASON_OPERATOR_OWNED,
    }
)

MAX_SUBTASK_TITLE = 500
MAX_LINK_TEXT = 500


@dataclass(frozen=True, slots=True)
class SubtaskDecision:
    """Whether to create a subtask now, and the reason to record on the pointer."""

    create: bool
    reason: str | None


def subtask_marker(track_key: str) -> str:
    return f"{SUBTASK_MARKER_PREFIX}{track_key}{SUBTASK_MARKER_SUFFIX}"


def decide_subtask(
    *,
    mode: str,
    unmatched_run_count: int,
    subtask_after_runs: int,
    managed_subtask_count: int,
    max_track_subtasks: int,
    has_subtask: bool,
    operator_owned: bool,
) -> SubtaskDecision:
    """Apply the off/auto/always policy, cap and ownership rules."""
    if mode not in ("off", "auto", "always"):
        raise ValueError(f"unknown track_subtask_mode: {mode!r}")
    if operator_owned:
        return SubtaskDecision(False, REASON_OPERATOR_OWNED)
    if mode == "off":
        return SubtaskDecision(False, REASON_MODE_OFF)
    if has_subtask:
        return SubtaskDecision(False, REASON_EXISTS)
    if mode == "auto" and unmatched_run_count < subtask_after_runs:
        return SubtaskDecision(False, REASON_BELOW_PERSISTENCE)
    if max_track_subtasks <= 0 or managed_subtask_count >= max_track_subtasks:
        return SubtaskDecision(False, REASON_CAP_REACHED)
    return SubtaskDecision(True, None)


def subtask_idempotency_key(
    *, connection_id: int, artist_key: str, episode: int, track_key: str
) -> str:
    """Deterministic Idempotency-Key from (connection, artist_key, episode, track_key)."""
    material = f"{connection_id}|{artist_key}|{episode}|{track_key}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return f"ampy3:subtask:v1:{digest}"


def subtask_title(title: str | None, album: str | None) -> str:
    base_title = clean_text(title or "", 300) or "Untitled track"
    album_text = clean_text(album or "", 150)
    combined = f"{base_title} — {album_text}" if album_text else base_title
    return combined[:MAX_SUBTASK_TITLE]


def subtask_custom_fields(
    *,
    connection_id: int,
    target_id: str,
    artist_key: str,
    artist_display: str,
    episode: int,
    track_key: str,
    canonical_url: str,
    parent_task_id: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source": "ampy3",
        "kind": "subtask",
        "connection_id": connection_id,
        "target_id": target_id,
        "artist_key": artist_key,
        "artist_display": artist_display,
        "episode": episode,
        "track_key": track_key,
        "canonical_url": canonical_url,
    }
    if parent_task_id is not None:
        payload["parent_task_id"] = parent_task_id
    return {"ampy3": payload}


def build_subtask_description(
    *,
    track_key: str,
    title: str | None,
    artist: str | None,
    album: str | None,
    playlist_name: str | None,
    sync_id: int,
    target_id: str,
    app_url: str,
    duration_ms: int | None = None,
) -> dict[str, Any]:
    """Subtask description with link, source metadata and the v1 marker."""
    link = canonical_link(app_url, sync_id, target_id)
    link_text = link[:MAX_LINK_TEXT]
    nodes = [
        paragraph_node(subtask_marker(track_key)),
        paragraph_node(text_node("Open in Ampy3: "), link_node(link_text, link_text)),
        paragraph_node(f"Title: {clean_text(title, 120)}"),
        paragraph_node(f"Artist: {clean_text(artist, 120)}"),
        paragraph_node(f"Album: {clean_text(album, 80)}"),
        paragraph_node(f"Playlist: {clean_text(playlist_name, 60)}"),
    ]
    if duration_ms is not None:
        nodes.append(paragraph_node(f"Duration: {int(duration_ms)} ms"))
    return document_node(*nodes)


def subtask_content_hash(description: dict[str, Any]) -> str:
    return description_hash(description)
