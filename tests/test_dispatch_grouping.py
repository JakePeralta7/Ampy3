"""Artist/track identity, unmatched grouping and threshold gate."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from src.app.core.integrations.dispatch.grouping import (
    ARTIST_KEY_PREFIX,
    TRACK_KEY_PREFIX,
    TrackEntry,
    apply_threshold,
    compute_track_key,
    group_unmatched_tracks,
    is_eligible_sync,
    is_unmatched_for_target,
    make_artist_key,
    run_triggers_reconcile,
)
from src.app.core.matching import normalize_artist_name
from src.app.core.matching.legacy import _normalize_artist_name


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _entry(
    sync_id: int,
    track_id: int,
    *,
    source: str = "youtube_music",
    item_id: str | None = None,
    title: str | None = "Song",
    artist: str | None = "Artist",
    album: str | None = "Album",
    duration_ms: int | None = 180_000,
    playlist_name: str | None = None,
    matched: bool = False,
    recency: datetime | None = None,
) -> TrackEntry:
    return TrackEntry(
        sync_id=sync_id,
        playlist_track_id=track_id,
        source=source,
        playlist_name=playlist_name if playlist_name is not None else f"Playlist {sync_id}",
        item_id=item_id,
        title=title,
        artist=artist,
        album=album,
        duration_ms=duration_ms,
        matched=matched,
        recency=recency,
    )


# ── Track key ───────────────────────────────────────────────────


def test_track_key_item_id_exact_formula() -> None:
    key = compute_track_key(
        source="youtube_music",
        item_id="VIDEO123",
        title="ignored",
        artist="ignored",
        album="ignored",
    )
    assert key == TRACK_KEY_PREFIX + _sha("youtube_music|item:VIDEO123")


def test_track_key_meta_exact_formula_uses_artist_normalizer() -> None:
    key = compute_track_key(
        source="deezer",
        title="Café  (Live)",
        artist="Sinéad O'Connor",
        album="Début",
        duration_ms=123_456,
    )
    title = normalize_artist_name("Café  (Live)")
    artist = normalize_artist_name("Sinéad O'Connor")
    album = normalize_artist_name("Début")
    payload = f"deezer|meta:{title}|{artist}|{album}|123456"
    assert key == TRACK_KEY_PREFIX + _sha(payload)
    assert artist == "sinead oconnor"


def test_track_key_meta_missing_duration_is_empty_segment() -> None:
    key = compute_track_key(
        source="deezer", title="Song", artist="Artist", album="Album", duration_ms=None
    )
    assert key == TRACK_KEY_PREFIX + _sha("deezer|meta:song|artist|album|")


def test_track_key_unstable_without_item_id_or_usable_metadata() -> None:
    assert compute_track_key(source="deezer", title=None, artist="A", album="B") is None
    assert compute_track_key(source="deezer", title="   ", artist="A") is None
    # An item id alone is enough even without metadata.
    assert compute_track_key(source="deezer", item_id="x") is not None


def test_track_key_prefers_item_id_and_metadata_correction_changes_meta_key() -> None:
    with_item = compute_track_key(source="deezer", item_id="42", title="A", artist="X")
    corrected = compute_track_key(source="deezer", item_id="42", title="B", artist="Y")
    assert with_item == corrected

    meta_a = compute_track_key(source="deezer", title="Song", artist="A")
    meta_b = compute_track_key(source="deezer", title="Song", artist="B")
    assert meta_a != meta_b


# ── Artist identity ─────────────────────────────────────────────


def test_public_normalize_artist_name_is_unchanged_legacy_alias() -> None:
    for sample in [
        "Destiny's Child",
        "Sinéad O'Connor",
        "Guns N' Roses",
        "  A & B  ",
        "Earth, Wind & Fire",
        "",
        "!!!",
    ]:
        assert normalize_artist_name(sample) == _normalize_artist_name(sample)


def test_artist_key_exact_formula_and_variant_merging() -> None:
    normalized = normalize_artist_name("Sinéad O'Connor")
    expected = ARTIST_KEY_PREFIX + _sha(normalized)
    assert make_artist_key("Sinéad O'Connor") == expected
    assert make_artist_key("Sinead OConnor") == expected
    assert make_artist_key("SINÉAD O'CONNOR") == expected
    assert make_artist_key("Beyoncé") == make_artist_key("Beyonce")
    assert make_artist_key("Destiny's Child") == make_artist_key("Destinys Child")


def test_missing_blank_or_punctuation_only_artist_has_no_key() -> None:
    assert make_artist_key(None) is None
    assert make_artist_key("") is None
    assert make_artist_key("   ") is None
    assert make_artist_key("!!!") is None


def test_multi_artist_credits_are_never_split() -> None:
    assert make_artist_key("A & B") != make_artist_key("A")
    assert make_artist_key("A, B") != make_artist_key("A")
    assert make_artist_key("A feat. B") != make_artist_key("A")
    assert make_artist_key("Earth, Wind & Fire") != make_artist_key("Earth")
    assert make_artist_key("Simon & Garfunkel") != make_artist_key("Simon")


# ── Unmatched definition helpers ────────────────────────────────


def test_eligible_sync_owner_and_ad_hoc_filter() -> None:
    assert is_eligible_sync(
        sync_user_id="u1",
        connection_created_by="u1",
        schedule_interval="daily",
        include_ad_hoc=False,
    )
    assert not is_eligible_sync(
        sync_user_id="u2",
        connection_created_by="u1",
        schedule_interval="daily",
        include_ad_hoc=True,
    )
    assert not is_eligible_sync(
        sync_user_id="u1",
        connection_created_by="u1",
        schedule_interval="once",
        include_ad_hoc=False,
    )
    assert is_eligible_sync(
        sync_user_id="u1",
        connection_created_by="u1",
        schedule_interval="once",
        include_ad_hoc=True,
    )


def test_unmatched_target_rule_and_completed_trigger() -> None:
    assert is_unmatched_for_target([], "Plex")
    assert is_unmatched_for_target(["Jellyfin"], "Plex")
    assert not is_unmatched_for_target(["Plex"], "Plex")
    assert run_triggers_reconcile("completed")
    assert not run_triggers_reconcile("failed")
    assert not run_triggers_reconcile("running")


# ── Grouping and display ────────────────────────────────────────


def test_grouping_deduplicates_across_playlists_and_uses_most_recent_link() -> None:
    older = _entry(
        10,
        1,
        item_id="t1",
        album="A1",
        playlist_name="Old",
        recency=datetime(2026, 1, 1, tzinfo=UTC),
    )
    newer = _entry(
        20,
        2,
        item_id="t1",
        album="A1",
        playlist_name="New",
        recency=datetime(2026, 2, 1, tzinfo=UTC),
    )

    result = group_unmatched_tracks([older, newer])

    assert len(result.artists) == 1
    group = result.artists[0]
    assert len(group.tracks) == 1
    track = group.tracks[0]
    assert track.sync_id == 20
    assert track.playlist_name == "New"
    assert track.playlist_count == 2
    assert len(track.occurrences) == 2
    assert [occ.sync_id for occ in track.occurrences] == [10, 20]


def test_grouping_artist_display_most_frequent_raw_spelling_tie_lexicographic() -> None:
    tracks = [
        _entry(1, 1, item_id="a", artist="Beyonce"),
        _entry(1, 2, item_id="b", artist="Beyoncé"),
        _entry(1, 3, item_id="c", artist="Beyoncé"),
    ]
    result = group_unmatched_tracks(tracks)
    assert len(result.artists) == 1
    assert result.artists[0].artist_display == "Beyoncé"

    tie = [
        _entry(1, 1, item_id="a", artist="Zed"),
        _entry(1, 2, item_id="b", artist="Alpha"),
    ]
    tied = group_unmatched_tracks(tie)
    assert tied.artists[0].artist_display == "Alpha"


def test_artist_display_truncated_to_255() -> None:
    long_name = "A" * 300
    result = group_unmatched_tracks([_entry(1, 1, item_id="a", artist=long_name)])
    assert len(result.artists[0].artist_display) == 255


def test_missing_artist_skipped_counted_with_sync_link_no_unknown_bucket() -> None:
    entries = [
        _entry(7, 1, item_id="t1", artist=""),
        _entry(8, 2, item_id="t2", artist="   "),
        _entry(9, 3, item_id="t3", artist="Real Artist"),
    ]
    result = group_unmatched_tracks(entries)
    assert result.missing_artist == 2
    assert result.missing_artist_sync_ids == (7, 8)
    assert [group.artist_display for group in result.artists] == ["Real Artist"]
    assert all("Unknown" not in group.artist_display for group in result.artists)


def test_unstable_tracks_counted_and_no_task_material() -> None:
    entries = [
        _entry(5, 1, item_id=None, title=None, artist="Artist"),
        _entry(6, 2, item_id="stable", title=None, artist="Artist"),
    ]
    result = group_unmatched_tracks(entries)
    assert result.unstable == 1
    assert result.unstable_sync_ids == (5,)
    assert len(result.artists) == 1
    assert len(result.artists[0].tracks) == 1


def test_matched_entries_are_not_grouped() -> None:
    result = group_unmatched_tracks(
        [
            _entry(1, 1, item_id="m", matched=True),
            _entry(1, 2, item_id="u"),
        ]
    )
    assert result.total_unmatched_entries == 1
    assert len(result.artists) == 1
    assert len(result.artists[0].tracks) == 1


def test_deterministic_order_artist_title_album_sync_track_key() -> None:
    entries = [
        _entry(2, 1, item_id="b", artist="Beta", title="Song", album="Album"),
        _entry(1, 2, item_id="c", artist="Alpha", title="Zeta", album="Album"),
        _entry(1, 3, item_id="a", artist="Alpha", title="Alpha", album="Album"),
    ]
    result = group_unmatched_tracks(entries)
    assert [group.artist_display for group in result.artists] == ["Alpha", "Beta"]
    assert [track.title for track in result.artists[0].tracks] == ["Alpha", "Zeta"]


def test_metadata_correction_moves_track_between_artist_groups() -> None:
    before = group_unmatched_tracks([_entry(1, 1, item_id="same", artist="Old Name")])
    after = group_unmatched_tracks([_entry(1, 1, item_id="same", artist="New Name")])
    assert before.artists[0].artist_key != after.artists[0].artist_key
    assert before.artists[0].tracks[0].track_key == after.artists[0].tracks[0].track_key


# ── Threshold ───────────────────────────────────────────────────


def test_threshold_counts_unique_track_keys_per_artist() -> None:
    entries = [
        # Same track in two playlists counts once for this artist.
        _entry(1, 1, item_id="dup", artist="Solo"),
        _entry(2, 2, item_id="dup", artist="Solo"),
        # Two unique tracks for the other artist.
        _entry(1, 3, item_id="x", artist="Duo"),
        _entry(1, 4, item_id="y", artist="Duo"),
    ]
    result = group_unmatched_tracks(entries)
    threshold = apply_threshold(result.artists, 2)
    assert [group.artist_display for group in threshold.eligible] == ["Duo"]
    assert [group.artist_display for group in threshold.below_threshold] == ["Solo"]
    assert threshold.below_threshold_count == 1
    assert threshold.below_threshold_tracks == 1


def test_threshold_one_admits_every_artist() -> None:
    result = group_unmatched_tracks(
        [_entry(1, 1, item_id="a"), _entry(1, 2, item_id="b", artist="B")]
    )
    threshold = apply_threshold(result.artists, 1)
    assert len(threshold.eligible) == 2
    assert threshold.below_threshold_count == 0


def test_grouping_does_not_apply_threshold_itself() -> None:
    # Reconcile maintains existing active tasks even below threshold, so the
    # grouping step must return every artist group.
    result = group_unmatched_tracks([_entry(1, 1, item_id="a")])
    assert len(result.artists) == 1
    old = datetime(2026, 1, 1, tzinfo=UTC)
    assert result.artists[0].tracks[0].occurrences[0].recency is None
    del old
