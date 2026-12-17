"""Build, parse and update the marker-delimited managed description block.

The managed block is a Lexical editor document (the shape Dispatch stores in
``task.description_json``). It is delimited by top-level marker paragraphs and
only the nodes strictly between those markers are rewritten; every node
outside them is preserved unchanged. No Dispatch code is imported.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from src.app.core.integrations.dispatch.grouping import GroupedTrack

INTRO_TEXT = "Managed by Ampy3. You can edit outside the markers; the block below is regenerated."
BEGIN_MARKER = "<!-- ampy3:managed:begin v1 -->"
END_MARKER = "<!-- ampy3:managed:end -->"

MAX_LINES = 50
MAX_TITLE = 120
MAX_ALBUM = 80
MAX_PLAYLIST = 60
MAX_URL = 500
MAX_TARGET_DISPLAY = 120

_BLOCK_TYPES = frozenset({"root", "paragraph", "heading", "quote", "list", "listitem", "code"})


class ManagedBlockError(ValueError):
    """A structural problem in a managed block document."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class ContentConflictError(ManagedBlockError):
    """Markers are missing, duplicated or malformed; the block must not be overwritten."""


@dataclass(frozen=True, slots=True)
class ManagedBlockSpan:
    """Root child indexes of the begin and end marker paragraphs."""

    begin_index: int
    end_index: int


@dataclass(frozen=True, slots=True)
class ManagedBlockContent:
    """Nodes between the markers plus metadata about the rendered list."""

    nodes: tuple[dict[str, Any], ...]
    listed_count: int
    total_count: int
    more_count: int
    content_hash: str


# ── Lexical node helpers ─────────────────────────────────────────


def text_node(text: str) -> dict[str, Any]:
    return {
        "detail": 0,
        "format": 0,
        "mode": "normal",
        "style": "",
        "text": text,
        "type": "text",
        "version": 1,
    }


def link_node(url: str, text: str | None = None) -> dict[str, Any]:
    return {
        "children": [text_node(url if text is None else text)],
        "direction": None,
        "format": "",
        "indent": 0,
        "rel": "noopener",
        "target": "_blank",
        "title": None,
        "type": "link",
        "url": url,
        "version": 1,
    }


def paragraph_node(*children: dict[str, Any] | str) -> dict[str, Any]:
    nodes = [text_node(child) if isinstance(child, str) else child for child in children]
    return {
        "children": nodes,
        "direction": None,
        "format": "",
        "indent": 0,
        "textFormat": 0,
        "textStyle": "",
        "type": "paragraph",
        "version": 1,
    }


def list_item_node(*children: dict[str, Any] | str, value: int) -> dict[str, Any]:
    nodes = [text_node(child) if isinstance(child, str) else child for child in children]
    return {
        "children": nodes,
        "direction": None,
        "format": "",
        "indent": 0,
        "type": "listitem",
        "value": value,
        "version": 1,
    }


def bullet_list_node(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "children": list(items),
        "direction": None,
        "format": "",
        "indent": 0,
        "listType": "bullet",
        "start": 1,
        "tag": "ul",
        "type": "list",
        "version": 1,
    }


def document_node(*children: dict[str, Any]) -> dict[str, Any]:
    return {
        "root": {
            "children": list(children),
            "direction": None,
            "format": "",
            "indent": 0,
            "type": "root",
            "version": 1,
        }
    }


def inline_text(node: Any) -> str:
    """Text of a node's inline descendants (block children are skipped)."""
    if not isinstance(node, dict):
        return ""
    node_type = node.get("type")
    if node_type == "text":
        text = node.get("text")
        return text if isinstance(text, str) else ""
    if node_type == "linebreak":
        return "\n"
    children = node.get("children")
    if not isinstance(children, list):
        return ""
    parts: list[str] = []
    for child in children:
        if isinstance(child, dict) and child.get("type") in _BLOCK_TYPES:
            continue
        parts.append(inline_text(child))
    return "".join(parts)


def _iter_nodes(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not isinstance(node, dict):
        return found
    found.append(node)
    children = node.get("children")
    if isinstance(children, list):
        for child in children:
            found.extend(_iter_nodes(child))
    return found


# ── Text / URL sanitising ────────────────────────────────────────


def clean_text(value: str | None, max_length: int) -> str:
    """Collapse line breaks/whitespace and truncate to ``max_length`` characters."""
    if not value:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:max_length]


def _bound_url(url: str) -> str:
    return url[:MAX_URL]


def canonical_link(app_url: str, sync_id: int, target_id: str) -> str:
    base = (app_url or "").rstrip("/")
    return _bound_url(f"{base}/syncs?sync={sync_id}&tab={target_id}")


def syncs_view_link(app_url: str, target_id: str) -> str:
    base = (app_url or "").rstrip("/")
    return _bound_url(f"{base}/syncs?tab={target_id}")


# ── Markers and updates ──────────────────────────────────────────


def _root_children(document: Any) -> list[Any]:
    if not isinstance(document, dict):
        raise ContentConflictError("document_invalid", "description is not an editor document")
    root = document.get("root")
    if not isinstance(root, dict):
        raise ContentConflictError("document_invalid", "description has no root object")
    children = root.get("children")
    if not isinstance(children, list):
        raise ContentConflictError("document_invalid", "description root has no children list")
    return children


def find_managed_block(document: Any) -> ManagedBlockSpan:
    """Locate the single top-level begin/end marker pair, or raise a conflict."""
    children = _root_children(document)
    begins: list[int] = []
    ends: list[int] = []
    marker_indexes: dict[int, str] = {}
    for index, node in enumerate(children):
        if not isinstance(node, dict) or node.get("type") != "paragraph":
            continue
        text = inline_text(node).strip()
        if text == BEGIN_MARKER:
            begins.append(index)
            marker_indexes[index] = BEGIN_MARKER
        elif text == END_MARKER:
            ends.append(index)
            marker_indexes[index] = END_MARKER

    # Marker-like text nested anywhere else is malformed too: only a single
    # top-level begin/end pair is valid.
    for index, node in enumerate(children):
        if index in marker_indexes:
            continue
        for descendant in _iter_nodes(node):
            if descendant.get("type") != "text":
                continue
            text = descendant.get("text")
            if isinstance(text, str) and (BEGIN_MARKER in text or END_MARKER in text):
                raise ContentConflictError(
                    "malformed_markers", "managed block markers must be top-level paragraphs"
                )

    if len(begins) > 1 or len(ends) > 1:
        raise ContentConflictError("duplicate_markers", "managed block markers are duplicated")
    if not begins or not ends:
        raise ContentConflictError("missing_markers", "managed block markers are missing")
    if begins[0] > ends[0]:
        raise ContentConflictError("malformed_markers", "managed block markers are out of order")
    return ManagedBlockSpan(begin_index=begins[0], end_index=ends[0])


def extract_managed_content(document: Any) -> tuple[dict[str, Any], ...]:
    """Return the nodes strictly between the marker paragraphs."""
    children = _root_children(document)
    span = find_managed_block(document)
    return tuple(
        node for node in children[span.begin_index + 1 : span.end_index] if isinstance(node, dict)
    )


def replace_managed_content(
    document: Any, content_nodes: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Return a copy of ``document`` with only the between-marker nodes replaced."""
    span = find_managed_block(document)
    if not isinstance(document, dict):
        raise ContentConflictError("document_invalid", "description is not an editor document")
    updated = copy.deepcopy(document)
    children = updated["root"]["children"]
    children[span.begin_index + 1 : span.end_index] = copy.deepcopy(list(content_nodes))
    return updated


def description_hash(document: Any) -> str:
    """Stable hash of a whole Lexical document (used for subtask metadata)."""
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def managed_block_hash(nodes: Sequence[dict[str, Any]]) -> str:
    canonical = json.dumps(list(nodes), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── Block construction ───────────────────────────────────────────


def order_tracks(tracks: Sequence[GroupedTrack]) -> list[GroupedTrack]:
    """Deterministic order: artist, title, album, sync id, track key."""
    return sorted(
        tracks,
        key=lambda track: (
            track.artist,
            track.title,
            track.album,
            track.sync_id,
            track.track_key,
        ),
    )


def _track_line(track: GroupedTrack, *, app_url: str, target_id: str) -> str:
    title = clean_text(track.title, MAX_TITLE)
    if track.reappeared:
        title = f"{title} (reappeared)"
    album = clean_text(track.album, MAX_ALBUM)
    playlist = clean_text(track.playlist_name, MAX_PLAYLIST)
    url = canonical_link(app_url, track.sync_id, target_id)
    line = f"{title} — {album} · {playlist} · {url}"
    if track.playlist_count > 1:
        line += f" (also in {track.playlist_count - 1} playlists)"
    return line


def build_managed_content(
    tracks: Sequence[GroupedTrack],
    *,
    target_display: str,
    app_url: str,
    target_id: str,
) -> ManagedBlockContent:
    """Build the nodes between markers for one artist task."""
    ordered = order_tracks(tracks)
    listed = ordered[:MAX_LINES]
    more_count = max(0, len(ordered) - len(listed))

    display = clean_text(target_display, MAX_TARGET_DISPLAY)
    nodes: list[dict[str, Any]] = [
        paragraph_node(f"Ampy3 could not match these tracks in {display}:"),
        paragraph_node(),
    ]
    if listed:
        items = [
            list_item_node(
                _track_line(track, app_url=app_url, target_id=target_id),
                value=index,
            )
            for index, track in enumerate(listed, start=1)
        ]
        nodes.append(bullet_list_node(items))
    if more_count:
        nodes.append(paragraph_node())
        nodes.append(
            paragraph_node(
                f"({more_count} more in ",
                link_node(syncs_view_link(app_url, target_id), "Ampy3"),
                ")",
            )
        )
    return ManagedBlockContent(
        nodes=tuple(nodes),
        listed_count=len(listed),
        total_count=len(ordered),
        more_count=more_count,
        content_hash=managed_block_hash(nodes),
    )


def build_initial_description(block: ManagedBlockContent) -> dict[str, Any]:
    """Full description document for a newly created task."""
    return document_node(
        paragraph_node(INTRO_TEXT),
        paragraph_node(BEGIN_MARKER),
        *copy.deepcopy(list(block.nodes)),
        paragraph_node(END_MARKER),
    )


def block_matches(document: Any, block: ManagedBlockContent) -> bool:
    """Whether the current between-marker nodes equal the desired content."""
    try:
        current = extract_managed_content(document)
    except ManagedBlockError:
        return False
    return list(current) == list(block.nodes)
