"""Confidence scoring: unknown artist, substring titles and duration gates.

The default threshold is 0.75. These cases used to clear it:
  * exact title + unknown artist (neutral 0.5 artist credit -> 0.80)
  * substring title (0.9) with a matching artist
They no longer do unless there is artist or duration support.

A conflicting duration halves the score, except when both title and artist are
an exact match — YouTube video lengths routinely differ from album masters.
"""

import pytest

from src.app.core.matching.legacy import (
    _artist_similarity,
    _best_match,
    _match_titles,
)


def _candidate(**overrides):  # noqa: ANN001
    base = {
        "item_id": "1",
        "title": "Intro",
        "artist_name": "The Band",
        "duration_ms": 200_000,
    }
    return {**base, **overrides}


def test_unknown_artist_is_not_positive_evidence():
    assert _artist_similarity("", "The Band") == 0.0
    assert _artist_similarity("The Band", "") == 0.0


def test_exact_title_without_artist_still_matches_but_is_discounted():
    match = _best_match("Intro", [_candidate(artist_name="")], search_artist="Intro Artist")

    assert match is not None
    assert match["score"] == pytest.approx(0.85)


def test_substring_title_without_artist_no_longer_clears_the_threshold():
    # "Intro" is contained in the candidate title; the asymmetric "(Live)"
    # version marker discounts containment to 0.85 * 0.75, and the
    # title-only factor lands it well below 0.75.
    match = _best_match("Intro", [_candidate(title="Intro (Live)", artist_name="")])

    assert match is None


def test_substring_title_with_a_matching_artist_still_matches():
    match = _best_match(
        "Intro",
        [_candidate(title="Intro (Live)", artist_name="The Band")],
        search_artist="The Band",
    )

    assert match is not None
    assert match["score"] >= 0.75


def test_a_conflicting_duration_halves_weak_evidence():
    # Containment title (0.85, discounted to 0.6375 by the asymmetric
    # "(Live)" marker) + exact artist: 0.6*0.6375 + 0.4 = 0.7825, halved
    # by a 60s conflict -> rejected.
    match = _best_match(
        "Intro",
        [_candidate(title="Intro (Live)", duration_ms=260_000, artist_name="The Band")],
        search_artist="The Band",
        search_duration_ms=200_000,
    )

    assert match is None


def test_exact_title_and_artist_survive_a_duration_conflict():
    # YouTube Music reports the music-video length, the library holds the
    # album master: "Zick Zack" is 275s on YT and 244s in Plex. An exact
    # title by an exact artist still identifies the recording.
    match = _best_match(
        "Intro",
        [_candidate(duration_ms=260_000, artist_name="The Band")],
        search_artist="The Band",
        search_duration_ms=200_000,
    )

    assert match is not None
    assert match["score"] == pytest.approx(1.0)


def test_duration_conflict_still_applies_without_a_matching_artist():
    match = _best_match(
        "Intro",
        [_candidate(duration_ms=260_000, artist_name="Another Band")],
        search_artist="The Band",
        search_duration_ms=200_000,
    )

    assert match is None


def test_a_close_duration_is_not_penalised():
    match = _best_match(
        "Intro",
        [_candidate(duration_ms=203_000, artist_name="The Band")],
        search_artist="The Band",
        search_duration_ms=200_000,
    )

    assert match is not None
    assert match["score"] == pytest.approx(1.0)


def test_missing_durations_do_not_penalise():
    match = _best_match(
        "Intro",
        [_candidate(duration_ms=None, artist_name="The Band")],
        search_artist="The Band",
        search_duration_ms=200_000,
    )

    assert match is not None


def test_title_containment_score_is_below_equality():
    # Asymmetric "(Live)" marker: containment discounted 0.85 * 0.75.
    assert _match_titles("Intro", "Intro (Live)") == pytest.approx(0.85 * 0.75)
    assert _match_titles("Intro", "Intro") == 1.0


@pytest.mark.parametrize(
    ("search_artist", "candidate_artist"),
    [
        ("Destiny's Child", "Destinys Child"),
        ("Guns N' Roses", "Guns N Roses"),
        ("Sinéad O'Connor", "Sinead OConnor"),
        ("Snap!", "Snap"),
    ],
)
def test_artist_spelling_variants_are_the_same_artist(search_artist, candidate_artist):
    assert _artist_similarity(search_artist, candidate_artist) >= 0.9


@pytest.mark.parametrize(
    ("search_artist", "candidate_artist"),
    [
        ("P. Diddy", "Diddy"),
        ("The Cranberries", "Cranberries"),
        ("Gala", "Phil Jay, Molella, Gala"),
        ("Simon & Garfunkel", "Simon and Garfunkel"),
    ],
)
def test_artist_credit_variants_are_the_same_artist(search_artist, candidate_artist):
    assert _artist_similarity(search_artist, candidate_artist) >= 0.9


def test_artist_close_alias_still_matches():
    assert _artist_similarity("Alice DJ", "Alice Deejay") >= 0.78


def test_a_shared_first_name_does_not_admit_a_different_artist():
    # "Show Me Love" by Robin S was linked to Robin Schulz's cover: an exact
    # title (0.6) plus a half-credit artist (0.4 * 0.5 = 0.2) cleared 0.70.
    assert _artist_similarity("Robin S", "Robin Schulz") <= 0.25

    match = _best_match(
        "Show Me Love",
        [_candidate(title="Show Me Love", artist_name="Robin Schulz")],
        threshold=0.70,
        search_artist="Robin S",
    )

    assert match is None


def test_the_returned_candidate_carries_its_confidence():
    match = _best_match(
        "Intro",
        [_candidate(artist_name="The Band")],
        search_artist="The Band",
    )

    assert match is not None
    assert match["score"] == pytest.approx(1.0)
