"""Subtask policy decisions, identity keys and content builders."""

from __future__ import annotations

import pytest

from src.app.core.integrations.dispatch.managed_block import (
    canonical_link,
    document_node,
    inline_text,
    paragraph_node,
)
from src.app.core.integrations.dispatch.subtasks import (
    REASON_BELOW_PERSISTENCE,
    REASON_CAP_REACHED,
    REASON_EXISTS,
    REASON_MODE_OFF,
    REASON_OPERATOR_OWNED,
    SUBTASK_REASONS,
    build_subtask_description,
    decide_subtask,
    subtask_content_hash,
    subtask_custom_fields,
    subtask_idempotency_key,
    subtask_marker,
    subtask_title,
)

TRACK_KEY = "ampy3-track:v1:" + "a" * 64


def _decide(**overrides):
    values = {
        "mode": "auto",
        "unmatched_run_count": 2,
        "subtask_after_runs": 2,
        "managed_subtask_count": 0,
        "max_track_subtasks": 20,
        "has_subtask": False,
        "operator_owned": False,
    }
    values.update(overrides)
    return decide_subtask(**values)


# ── Decision matrix ─────────────────────────────────────────────


def test_mode_off_never_creates() -> None:
    decision = _decide(mode="off", unmatched_run_count=99)
    assert decision.create is False
    assert decision.reason == REASON_MODE_OFF


def test_auto_waits_for_persistence_then_creates() -> None:
    below = _decide(mode="auto", unmatched_run_count=1, subtask_after_runs=2)
    assert below.create is False
    assert below.reason == REASON_BELOW_PERSISTENCE
    ready = _decide(mode="auto", unmatched_run_count=2, subtask_after_runs=2)
    assert ready.create is True
    assert ready.reason is None


def test_always_creates_without_persistence_wait() -> None:
    decision = _decide(mode="always", unmatched_run_count=0)
    assert decision.create is True
    assert decision.reason is None


def test_existing_subtask_reason_exists() -> None:
    decision = _decide(mode="always", has_subtask=True)
    assert decision.create is False
    assert decision.reason == REASON_EXISTS


def test_operator_owned_takes_precedence_and_never_recreates() -> None:
    decision = _decide(mode="always", has_subtask=True, operator_owned=True)
    assert decision.create is False
    assert decision.reason == REASON_OPERATOR_OWNED
    assert _decide(mode="off", operator_owned=True).reason == REASON_OPERATOR_OWNED


def test_cap_reached_and_zero_disables_even_always() -> None:
    capped = _decide(mode="always", managed_subtask_count=3, max_track_subtasks=3)
    assert capped.create is False
    assert capped.reason == REASON_CAP_REACHED
    zero = _decide(mode="always", managed_subtask_count=0, max_track_subtasks=0)
    assert zero.create is False
    assert zero.reason == REASON_CAP_REACHED


def test_persistence_checked_before_cap_in_auto() -> None:
    decision = _decide(
        mode="auto",
        unmatched_run_count=1,
        subtask_after_runs=3,
        managed_subtask_count=5,
        max_track_subtasks=5,
    )
    assert decision.reason == REASON_BELOW_PERSISTENCE


def test_unknown_mode_rejected() -> None:
    with pytest.raises(ValueError, match="track_subtask_mode"):
        _decide(mode="sometimes")


def test_reason_set_is_exact() -> None:
    assert {
        "mode_off",
        "below_persistence",
        "cap_reached",
        "exists",
        "operator_owned",
    } == SUBTASK_REASONS


# ── Identity and title ──────────────────────────────────────────


def test_idempotency_key_deterministic_and_tuple_scoped() -> None:
    key = subtask_idempotency_key(
        connection_id=5, artist_key="artist", episode=1, track_key=TRACK_KEY
    )
    assert key == subtask_idempotency_key(
        connection_id=5, artist_key="artist", episode=1, track_key=TRACK_KEY
    )
    assert len(key) <= 255
    assert key.startswith("ampy3:subtask:v1:")
    variants = {
        subtask_idempotency_key(
            connection_id=6, artist_key="artist", episode=1, track_key=TRACK_KEY
        ),
        subtask_idempotency_key(
            connection_id=5, artist_key="other", episode=1, track_key=TRACK_KEY
        ),
        subtask_idempotency_key(
            connection_id=5, artist_key="artist", episode=2, track_key=TRACK_KEY
        ),
        subtask_idempotency_key(
            connection_id=5,
            artist_key="artist",
            episode=1,
            track_key="ampy3-track:v1:other",
        ),
    }
    assert key not in variants
    assert len(variants) == 4


def test_subtask_title_shape_bounded() -> None:
    assert subtask_title("Song", "Album") == "Song — Album"
    assert subtask_title("Song", None) == "Song"
    assert subtask_title("", "Album") == "Untitled track — Album"
    long = subtask_title("T" * 600, "A" * 600)
    assert len(long) <= 500
    assert long.startswith("T")


def test_subtask_marker_exact() -> None:
    assert subtask_marker(TRACK_KEY) == f"<!-- ampy3:subtask:v1:{TRACK_KEY} -->"


def test_custom_fields_shape_no_secrets() -> None:
    fields = subtask_custom_fields(
        connection_id=5,
        target_id="Plex",
        artist_key="artist-key",
        artist_display="Artist",
        episode=2,
        track_key=TRACK_KEY,
        canonical_url="https://ampy3.example/syncs?sync=4&tab=Plex",
        parent_task_id=99,
    )
    meta = fields["ampy3"]
    assert meta["source"] == "ampy3"
    assert meta["kind"] == "subtask"
    assert meta["connection_id"] == 5
    assert meta["target_id"] == "Plex"
    assert meta["artist_key"] == "artist-key"
    assert meta["artist_display"] == "Artist"
    assert meta["episode"] == 2
    assert meta["track_key"] == TRACK_KEY
    assert meta["canonical_url"] == "https://ampy3.example/syncs?sync=4&tab=Plex"
    assert meta["parent_task_id"] == 99
    assert "token" not in str(fields).lower()


# ── Description ─────────────────────────────────────────────────


def test_subtask_description_marker_link_and_source_metadata() -> None:
    doc = build_subtask_description(
        track_key=TRACK_KEY,
        title="Song",
        artist="Artist",
        album="Album",
        playlist_name="Mix",
        sync_id=4,
        target_id="Plex",
        app_url="https://ampy3.example/",
        duration_ms=180_000,
    )
    children = doc["root"]["children"]
    assert inline_text(children[0]) == f"<!-- ampy3:subtask:v1:{TRACK_KEY} -->"
    link_line = children[1]
    expected_url = canonical_link("https://ampy3.example/", 4, "Plex")
    assert inline_text(link_line) == f"Open in Ampy3: {expected_url}"
    link = next(node for node in link_line["children"] if node["type"] == "link")
    assert link["url"] == expected_url
    assert inline_text(children[2]) == "Title: Song"
    assert inline_text(children[3]) == "Artist: Artist"
    assert inline_text(children[4]) == "Album: Album"
    assert inline_text(children[5]) == "Playlist: Mix"
    assert inline_text(children[6]) == "Duration: 180000 ms"
    assert subtask_content_hash(doc) == subtask_content_hash(doc)


def test_subtask_description_sanitises_long_fields_and_omits_optional_duration() -> None:
    doc = build_subtask_description(
        track_key=TRACK_KEY,
        title="T" * 300,
        artist="A" * 300,
        album="B" * 300,
        playlist_name="P" * 300,
        sync_id=4,
        target_id="Plex",
        app_url="https://ampy3.example",
    )
    texts = [inline_text(node) for node in doc["root"]["children"]]
    assert len(texts) == 6
    assert texts[2] == "Title: " + "T" * 120
    assert texts[3] == "Artist: " + "A" * 120
    assert texts[4] == "Album: " + "B" * 80
    assert texts[5] == "Playlist: " + "P" * 60


def test_description_is_a_lexical_document() -> None:
    doc = document_node(paragraph_node("x"))
    assert doc["root"]["type"] == "root"
