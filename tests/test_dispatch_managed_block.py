"""Managed description block builder, parser and update protocol."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.app.core.integrations.dispatch.grouping import GroupedTrack
from src.app.core.integrations.dispatch.managed_block import (
    BEGIN_MARKER,
    END_MARKER,
    INTRO_TEXT,
    MAX_ALBUM,
    MAX_LINES,
    MAX_PLAYLIST,
    MAX_TITLE,
    MAX_URL,
    ContentConflictError,
    block_matches,
    build_initial_description,
    build_managed_content,
    canonical_link,
    description_hash,
    document_node,
    extract_managed_content,
    find_managed_block,
    inline_text,
    managed_block_hash,
    paragraph_node,
    replace_managed_content,
    syncs_view_link,
    text_node,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "dispatch_lexical_managed_block.json"
APP_URL = "https://ampy3.example"


def _track(
    title: str,
    *,
    artist: str = "Example Artist",
    album: str = "First Record",
    playlist: str = "Morning Mix",
    sync_id: int = 42,
    track_key: str = "ampy3-track:v1:alpha",
    playlist_count: int = 1,
    reappeared: bool = False,
) -> GroupedTrack:
    return GroupedTrack(
        track_key=track_key,
        artist_key="ampy3-artist:v1:example",
        artist=artist,
        title=title,
        album=album,
        duration_ms=180_000,
        sync_id=sync_id,
        playlist_name=playlist,
        playlist_count=playlist_count,
        occurrences=(),
        reappeared=reappeared,
    )


def _fixture_tracks() -> list[GroupedTrack]:
    return [
        _track("Alpha", track_key="ampy3-track:v1:alpha"),
        _track(
            "Beta",
            album="Second Record",
            playlist="Evening Mix",
            sync_id=43,
            track_key="ampy3-track:v1:beta",
            playlist_count=2,
        ),
    ]


# ── Lexical fixture validation ──────────────────────────────────


def test_managed_document_matches_dispatch_editor_fixture() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    provenance = payload["provenance"]
    assert provenance["source"].startswith("Dispatch rich-text editor")
    assert provenance["lexical_version"] == "0.54.0"
    assert len(provenance["dispatch_commit"]) == 40

    fixture_doc = payload["document"]
    children = fixture_doc["root"]["children"]
    assert fixture_doc["root"]["type"] == "root"
    # Root-level paragraphs carry the markers.
    marker_paragraphs = [
        node
        for node in children
        if node["type"] == "paragraph" and inline_text(node) in (BEGIN_MARKER, END_MARKER)
    ]
    assert [inline_text(node) for node in marker_paragraphs] == [BEGIN_MARKER, END_MARKER]
    # Bullet list with one listitem per track line (no checkbox affordance).
    lists = [node for node in children if node["type"] == "list"]
    assert len(lists) == 1
    assert lists[0]["listType"] == "bullet"
    assert lists[0]["tag"] == "ul"
    assert [item["type"] for item in lists[0]["children"]] == ["listitem", "listitem"]
    assert all(
        child["type"] == "text" for item in lists[0]["children"] for child in item["children"]
    )
    assert inline_text(lists[0]["children"][0]) == (
        "Alpha — First Record · Morning Mix · https://ampy3.example/syncs?sync=42&tab=Plex"
    )
    assert inline_text(lists[0]["children"][1]) == (
        "Beta — Second Record · Evening Mix · "
        "https://ampy3.example/syncs?sync=43&tab=Plex (also in 1 playlists)"
    )

    # Ampy3's builder produces the same document structurally and textually.
    block = build_managed_content(
        _fixture_tracks(), target_display="Plex", app_url=APP_URL, target_id="Plex"
    )
    built = build_initial_description(block)
    assert built == fixture_doc
    assert extract_managed_content(built) == block.nodes
    assert [inline_text(node) for node in built["root"]["children"]] == [
        inline_text(node) for node in fixture_doc["root"]["children"]
    ]


def test_constants_match_brief_exactly() -> None:
    assert INTRO_TEXT == (
        "Managed by Ampy3. You can edit outside the markers; the block below is regenerated."
    )
    assert BEGIN_MARKER == "<!-- ampy3:managed:begin v1 -->"
    assert END_MARKER == "<!-- ampy3:managed:end -->"
    assert MAX_LINES == 50
    assert (MAX_TITLE, MAX_ALBUM, MAX_PLAYLIST) == (120, 80, 60)


# ── Content construction ────────────────────────────────────────


def test_lines_truncate_fields_and_bound_urls() -> None:
    track = _track(
        "T" * 200,
        album="A" * 200,
        playlist="P" * 200,
        sync_id=7,
        track_key="ampy3-track:v1:long",
    )
    block = build_managed_content(
        [track],
        target_display="Plex",
        app_url="https://ampy3.example/" + ("x" * 700),
        target_id="Plex",
    )
    items = [node for node in block.nodes if node["type"] == "list"][0]["children"]
    line = inline_text(items[0])
    assert "T" * MAX_TITLE in line
    assert "T" * (MAX_TITLE + 1) not in line
    assert "A" * MAX_ALBUM in line
    assert "A" * (MAX_ALBUM + 1) not in line
    assert "P" * MAX_PLAYLIST in line
    assert "P" * (MAX_PLAYLIST + 1) not in line
    # URL is bounded.
    assert len(line.split(" · ")[-1]) <= MAX_URL


def test_canonical_link_shape_and_trailing_slash() -> None:
    assert canonical_link("https://ampy3.example/", 42, "Plex") == (
        "https://ampy3.example/syncs?sync=42&tab=Plex"
    )
    assert syncs_view_link("https://ampy3.example/", "Plex") == (
        "https://ampy3.example/syncs?tab=Plex"
    )


def test_reappeared_marker_and_playlist_count_suffix() -> None:
    track = _track("Song", playlist_count=3, reappeared=True, track_key="ampy3-track:v1:r")
    block = build_managed_content([track], target_display="Plex", app_url=APP_URL, target_id="Plex")
    list_node = next(node for node in block.nodes if node["type"] == "list")
    line = inline_text(list_node["children"][0])
    assert line.startswith("Song (reappeared) — First Record · Morning Mix · ")
    assert line.endswith(" (also in 2 playlists)")


def test_no_checkboxes_or_false_affordances() -> None:
    block = build_managed_content(
        _fixture_tracks(), target_display="Plex", app_url=APP_URL, target_id="Plex"
    )
    dumped = json.dumps(block.nodes)
    assert "checkbox" not in dumped.lower()
    list_nodes = [node for node in block.nodes if node["type"] == "list"]
    assert all(node["listType"] == "bullet" for node in list_nodes)


def test_caps_at_fifty_lines_and_adds_more_link() -> None:
    tracks = [
        _track(f"Song {index:03d}", track_key=f"ampy3-track:v1:{index:03d}", sync_id=index)
        for index in range(60)
    ]
    block = build_managed_content(tracks, target_display="Plex", app_url=APP_URL, target_id="Plex")
    assert block.listed_count == 50
    assert block.total_count == 60
    assert block.more_count == 10
    list_node = next(node for node in block.nodes if node["type"] == "list")
    assert len(list_node["children"]) == 50
    more = block.nodes[-1]
    assert inline_text(more) == "(10 more in Ampy3)"
    link = next(node for node in more["children"] if node["type"] == "link")
    assert link["url"] == "https://ampy3.example/syncs?tab=Plex"


def test_fifty_lines_exactly_has_no_more_line() -> None:
    tracks = [
        _track(f"Song {index:03d}", track_key=f"ampy3-track:v1:{index:03d}", sync_id=index)
        for index in range(50)
    ]
    block = build_managed_content(tracks, target_display="Plex", app_url=APP_URL, target_id="Plex")
    assert block.more_count == 0
    assert not any("more in Ampy3" in inline_text(node) for node in block.nodes)


def test_deterministic_order_independent_of_input_order() -> None:
    tracks = [
        _track("Beta", track_key="k2", sync_id=2),
        _track("Alpha", track_key="k1", sync_id=1),
    ]
    first = build_managed_content(tracks, target_display="Plex", app_url=APP_URL, target_id="Plex")
    second = build_managed_content(
        list(reversed(tracks)), target_display="Plex", app_url=APP_URL, target_id="Plex"
    )
    assert first.nodes == second.nodes
    assert first.content_hash == second.content_hash


def test_initial_description_has_intro_outside_markers() -> None:
    block = build_managed_content(
        _fixture_tracks()[:1], target_display="Plex", app_url=APP_URL, target_id="Plex"
    )
    doc = build_initial_description(block)
    children = doc["root"]["children"]
    assert inline_text(children[0]) == INTRO_TEXT
    assert inline_text(children[1]) == BEGIN_MARKER
    assert inline_text(children[-1]) == END_MARKER
    assert block_matches(doc, block)


# ── Update protocol and preservation ────────────────────────────


def _doc_with_outside_notes(content_nodes: list[dict]) -> dict:
    return document_node(
        paragraph_node("Human note before the block"),
        paragraph_node(BEGIN_MARKER),
        *content_nodes,
        paragraph_node(END_MARKER),
        paragraph_node("Human note after the block"),
    )


def test_replace_only_between_markers_and_copy_outside_unchanged() -> None:
    old_block = build_managed_content(
        [_track("Old", track_key="k-old")],
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    original = _doc_with_outside_notes(list(old_block.nodes))
    before = json.dumps(original, sort_keys=True)

    new_block = build_managed_content(
        [_track("New", track_key="k-new")],
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    updated = replace_managed_content(original, new_block.nodes)

    # Original is untouched.
    assert json.dumps(original, sort_keys=True) == before
    children = updated["root"]["children"]
    assert inline_text(children[0]) == "Human note before the block"
    assert inline_text(children[1]) == BEGIN_MARKER
    assert inline_text(children[-2]) == END_MARKER
    assert inline_text(children[-1]) == "Human note after the block"
    assert list(extract_managed_content(updated)) == list(new_block.nodes)
    assert block_matches(updated, new_block)
    assert not block_matches(updated, old_block)


def test_preserve_rich_human_outside_nodes_unchanged() -> None:
    old_block = build_managed_content(
        [_track("Old", track_key="k-old")],
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    link_paragraph = paragraph_node(
        text_node("See "),
        {
            "children": [text_node("Docs")],
            "direction": None,
            "format": "",
            "indent": 0,
            "rel": "noopener",
            "target": "_blank",
            "title": None,
            "type": "link",
            "url": "https://example.test/docs",
            "version": 1,
        },
    )
    original = document_node(
        link_paragraph,
        paragraph_node(BEGIN_MARKER),
        *old_block.nodes,
        paragraph_node(END_MARKER),
        paragraph_node("Trailing note"),
    )
    new_block = build_managed_content(
        [_track("New", track_key="k-new")],
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    updated = replace_managed_content(original, new_block.nodes)
    assert updated["root"]["children"][0] == link_paragraph
    assert updated["root"]["children"][-1] == paragraph_node("Trailing note")


def test_find_markers_returns_root_indexes_and_inline_text_ignores_blocks() -> None:
    block = build_managed_content(
        [_track("Alpha", track_key="k1")],
        target_display="Plex",
        app_url=APP_URL,
        target_id="Plex",
    )
    doc = _doc_with_outside_notes(list(block.nodes))
    span = find_managed_block(doc)
    assert span.begin_index == 1
    assert span.end_index == len(doc["root"]["children"]) - 2


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        (None, "document_invalid"),
        ({}, "document_invalid"),
        ({"root": {"children": "nope"}}, "document_invalid"),
        (
            {
                "root": {
                    "type": "root",
                    "version": 1,
                    "children": [paragraph_node("no markers")],
                }
            },
            "missing_markers",
        ),
        (
            document_node(
                paragraph_node(BEGIN_MARKER),
                paragraph_node("content"),
                paragraph_node(END_MARKER),
                paragraph_node(BEGIN_MARKER),
            ),
            "duplicate_markers",
        ),
        (
            document_node(
                paragraph_node(BEGIN_MARKER),
                paragraph_node("content"),
                paragraph_node(END_MARKER),
                paragraph_node(END_MARKER),
            ),
            "duplicate_markers",
        ),
        (
            document_node(
                paragraph_node(END_MARKER),
                paragraph_node("content"),
                paragraph_node(BEGIN_MARKER),
            ),
            "malformed_markers",
        ),
        (
            document_node(
                paragraph_node(
                    "nested ",
                ),
                {
                    "children": [
                        {
                            "children": [text_node(BEGIN_MARKER)],
                            "type": "listitem",
                            "version": 1,
                        }
                    ],
                    "type": "list",
                    "listType": "bullet",
                    "version": 1,
                },
                paragraph_node(END_MARKER),
            ),
            "malformed_markers",
        ),
    ],
)
def test_invalid_markers_raise_content_conflict_and_never_replace(document, reason) -> None:
    with pytest.raises(ContentConflictError) as excinfo:
        find_managed_block(document)
    assert excinfo.value.reason == reason
    with pytest.raises(ContentConflictError):
        replace_managed_content(document, [])


def test_hashes_are_deterministic() -> None:
    block = build_managed_content(
        _fixture_tracks(), target_display="Plex", app_url=APP_URL, target_id="Plex"
    )
    assert block.content_hash == managed_block_hash(block.nodes)
    doc = build_initial_description(block)
    assert description_hash(doc) == description_hash(build_initial_description(block))
