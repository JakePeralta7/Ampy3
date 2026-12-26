"""Shared target helpers: multiset playlist diffs and search normalization."""

from __future__ import annotations

from collections import Counter

from app.core.targets.playlist_diff import multiset_excess, multiset_kept
from app.core.targets.search import normalize_search_query


def test_multiset_excess_preserves_order_and_multiplicity():
    allowed = Counter({"a": 1, "b": 2})
    assert multiset_excess(["a", "a", "b", "b", "c"], allowed) == ["a", "c"]


def test_multiset_kept_preserves_first_copies():
    allowed = Counter({"a": 1, "b": 2})
    assert multiset_kept(["b", "a", "b", "a", "c"], allowed) == ["b", "a", "b"]


def test_normalize_search_query_strips_bracket_noise_and_punctuation():
    assert normalize_search_query("Hello (Live) [Remix] {Deluxe}, World..") == "hello world"
    assert normalize_search_query("Don't Stop") == "dont stop"


def test_normalize_search_query_leading_dot_mode_preserves_target_behavior():
    assert normalize_search_query(".Song") == ".song"
    assert normalize_search_query("\u2026Song") == "...song"
    assert normalize_search_query(".Song", strip_leading_dots=True) == "song"
    assert normalize_search_query("\u2026Song", strip_leading_dots=True) == "song"
