"""Normalization rules must clean queries without mangling ordinary words.

Regression cases from a real sync: ``strip_ft`` lacked a word boundary, so
"AfterLife" was searched as "A" and "Feather" as "". The match node also used
to score the raw source fields, so cleaned titles only changed the query and
never the match.
"""

from pathlib import Path

import pytest

from src.app.core.matching.legacy import _best_match
from src.app.core.models import TrackMetadata
from src.app.core.nodes.matching import _with_reference
from src.app.core.services.matcher import NodeGraphExecutor
from src.app.match_rules import validate_rule_yaml, yaml_to_canvas

DEFAULT_RULE = (
    Path(__file__).parent.parent / "src/app/match_rules/defaults/02-title-normalization.yaml"
)


class _CapturingTarget:
    """Search stub that records the query the rule produced."""

    def __init__(self, candidates: list[dict] | None = None) -> None:
        self.calls: list[dict] = []
        self._candidates = candidates or []

    async def search_library(self, **kwargs):  # noqa: ANN003
        self.calls.append(kwargs)
        return list(self._candidates)

    async def search_title_only(self, title: str) -> list[dict]:
        self.calls.append({"title": title})
        return list(self._candidates)

    async def search_artist_tracks(self, artist: str, genre: str = "") -> list[dict]:
        self.calls.append({"artist": artist})
        return list(self._candidates)


def _canvas():
    rule = validate_rule_yaml(DEFAULT_RULE.read_text(encoding="utf-8"))
    return yaml_to_canvas(rule)


@pytest.mark.parametrize(
    ("raw_title", "expected_title"),
    [
        ("AfterLife", "AfterLife"),
        ("Feather", "Feather"),
        ("Liftoff", "Liftoff"),
        ("Softcore", "Softcore"),
        ("Daft Punk", "Daft Punk"),
        ("Lift Me Up (feat. Rob Halford)", "Lift Me Up"),
        ("Crazy Train (Official Animated Video)", "Crazy Train"),
        ("The Sentinel (Official Audio)", "The Sentinel"),
        ("Bodies (Official HD Music Video)", "Bodies"),
        ("Denial [Clean]", "Denial"),
        (
            "I'd Do Anything For Love (But I Won't Do That) (Official Musi...",
            "I'd Do Anything For Love (But I Won't Do That)",
        ),
        ("Song (Official Video", "Song"),
    ],
)
async def test_default_rule_cleans_without_mangling(raw_title, expected_title):
    target = _CapturingTarget()
    steps = await NodeGraphExecutor(target).execute(
        _canvas(), TrackMetadata(title=raw_title, artist_name="Artist"), collect_trace=True
    )
    search_step = next(step for step in steps if step["node_type"] == "search")

    assert search_step["inputs"]["in"]["title"] == expected_title


async def test_default_rule_extracts_the_artist_from_a_video_title():
    target = _CapturingTarget()
    steps = await NodeGraphExecutor(target).execute(
        _canvas(),
        TrackMetadata(
            title="Disturbed - Down With The Sickness (Official Music Video) [HD UPGRADE]",
            artist_name="DisturbedVEVO",
        ),
        collect_trace=True,
    )
    search_step = next(step for step in steps if step["node_type"] == "search")
    cleaned = search_step["inputs"]["in"]

    assert cleaned["title"] == "Down With The Sickness"
    assert cleaned["artist_name"] == "Disturbed"


@pytest.mark.parametrize(
    "raw_title",
    [
        "Scatman (Ski-Ba-Bop-Ba-Dop-Bop)",
        "Re-Hash",
        "Mother-In-Law",
    ],
)
async def test_hyphens_inside_a_title_are_not_artist_separators(raw_title):
    # The separator is " - " with spaces. A bare hyphen used to split the
    # title, so "Scatman (Ski-Ba-Bop-Ba-Dop-Bop)" was searched as
    # "Ba-Bop-Ba-Dop-Bop)" by the artist "Scatman (Ski".
    target = _CapturingTarget()
    steps = await NodeGraphExecutor(target).execute(
        _canvas(),
        TrackMetadata(title=raw_title, artist_name="Scatman John"),
        collect_trace=True,
    )
    cleaned = next(step for step in steps if step["node_type"] == "search")["inputs"]["in"]

    assert cleaned["title"] == raw_title
    assert cleaned["artist_name"] == "Scatman John"


def test_with_reference_overrides_normalized_fields_only():
    track = TrackMetadata(
        title="Disturbed - Down With The Sickness (Official Music Video)",
        artist_name="DisturbedVEVO",
        album_name="Album",
        duration_ms=218_000,
        mbid="recording-mbid",
        artist_mbid="artist-mbid",
        source_id="abc",
    )

    normalized = _with_reference(
        track,
        {"reference": {"title": "Down With The Sickness", "artist_name": "Disturbed"}},
    )

    assert normalized.title == "Down With The Sickness"
    assert normalized.artist_name == "Disturbed"
    assert normalized.album_name == "Album"
    assert normalized.duration_ms == 218_000
    assert normalized.mbid == "recording-mbid"
    assert normalized.artist_mbid == "artist-mbid"
    assert normalized.source_id == "abc"


def test_with_reference_without_a_reference_input_is_a_noop():
    track = TrackMetadata(title="Song", artist_name="Artist")

    assert _with_reference(track, {}) is track
    assert _with_reference(track, {"reference": "not-a-dict"}) is track


async def test_match_node_scores_the_normalized_fields():
    candidate = {"item_id": "1", "title": "Down With the Sickness", "artist_name": "Disturbed"}
    raw = TrackMetadata(
        title="Disturbed - Down With The Sickness (Official Music Video)",
        artist_name="YouTube Music",
    )

    # The raw fields alone do not clear the rule's 0.70 threshold:
    # containment title (0.85) * 0.6 + unrelated artist (0.0) * 0.4 = 0.51.
    assert _best_match(raw.title, [candidate], 0.70, raw.artist_name) is None

    target = _CapturingTarget([candidate])
    matches = await NodeGraphExecutor(target).execute(_canvas(), raw)

    assert len(matches) == 1
    assert matches[0]["title"] == "Down With the Sickness"
