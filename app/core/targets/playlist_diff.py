"""Multiset diff helpers shared by target playlist updates."""

from __future__ import annotations

from collections import Counter


def multiset_excess(source: list[str], allowed: Counter[str]) -> list[str]:
    """Items of *source* (in order, with multiplicity) beyond *allowed*."""
    remaining = Counter(allowed)
    excess: list[str] = []
    for item in source:
        if remaining[item] > 0:
            remaining[item] -= 1
        else:
            excess.append(item)
    return excess


def multiset_kept(source: list[str], allowed: Counter[str]) -> list[str]:
    """Items of *source* (in order) covered by *allowed* (first copies)."""
    remaining = Counter(allowed)
    kept: list[str] = []
    for item in source:
        if remaining[item] > 0:
            remaining[item] -= 1
            kept.append(item)
    return kept
