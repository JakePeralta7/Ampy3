"""Dispatch compatibility re-export of the shared artist-grouping helpers.

The pure identity/unmatched grouping logic lives in
:mod:`app.core.integrations.grouping` so other integrations (Lidarr) can share
it without importing the Dispatch adapter. Existing Dispatch imports keep
working through this module.
"""

from __future__ import annotations

from app.core.integrations.grouping import (
    ARTIST_KEY_PREFIX,
    MAX_ARTIST_DISPLAY,
    TRACK_KEY_PREFIX,
    ArtistGroup,
    GroupedTrack,
    GroupingResult,
    ThresholdResult,
    TrackEntry,
    TrackOccurrence,
    apply_threshold,
    compute_track_key,
    group_unmatched_tracks,
    is_eligible_sync,
    is_unmatched_for_target,
    make_artist_key,
    run_triggers_reconcile,
)

__all__ = [
    "ARTIST_KEY_PREFIX",
    "MAX_ARTIST_DISPLAY",
    "TRACK_KEY_PREFIX",
    "ArtistGroup",
    "GroupedTrack",
    "GroupingResult",
    "ThresholdResult",
    "TrackEntry",
    "TrackOccurrence",
    "apply_threshold",
    "compute_track_key",
    "group_unmatched_tracks",
    "is_eligible_sync",
    "is_unmatched_for_target",
    "make_artist_key",
    "run_triggers_reconcile",
]
