"""Pure unmatched-artist -> Lidarr match classification.

No network or database access: lookup results are sanitized by the gateway and
classified here by normalized artist name. Only a unique exact normalized-name
match is ``ready``; multiple exact matches are ``ambiguous``; fuzzy-only
results are ``low_confidence``; no results are ``not_found`` and a match
already present in Lidarr is ``exists``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.core.matching import normalize_artist_name

MatchState = Literal["ready", "ambiguous", "low_confidence", "not_found", "exists"]
MAX_MATCH_CANDIDATES = 5


@dataclass(frozen=True, slots=True)
class MatchCandidate:
    """One Lidarr lookup candidate."""

    foreign_artist_id: str
    artist_name: str
    disambiguation: str | None = None
    in_lidarr: bool = False


@dataclass(frozen=True, slots=True)
class MatchClassification:
    """Result of classifying one local artist against Lidarr lookup rows."""

    state: MatchState
    candidates: tuple[MatchCandidate, ...] = ()
    message: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


def _candidate_from_mapping(raw: Mapping[str, object]) -> MatchCandidate | None:
    foreign = str(raw.get("foreign_artist_id") or raw.get("foreignArtistId") or "").strip()
    name = str(raw.get("artist_name") or raw.get("artistName") or "").strip()
    if not foreign or not name:
        return None
    disambiguation = raw.get("disambiguation")
    disambig_text = str(disambiguation).strip() if disambiguation else None
    return MatchCandidate(
        foreign_artist_id=foreign,
        artist_name=name,
        disambiguation=disambig_text or None,
        in_lidarr=bool(raw.get("in_lidarr") or raw.get("id")),
    )


def classify_lookup(
    artist_display: str,
    results: Sequence[Mapping[str, object]],
    *,
    existing_foreign_ids: Iterable[str] = (),
) -> MatchClassification:
    """Classify Lidarr lookup results for one local artist display name."""
    seen: set[str] = set()
    candidates: list[MatchCandidate] = []
    for raw in results:
        option = _candidate_from_mapping(raw)
        if option is None or option.foreign_artist_id in seen:
            continue
        seen.add(option.foreign_artist_id)
        candidates.append(option)
    if not candidates:
        return MatchClassification(
            state="not_found", message="No matching artist was found in Lidarr."
        )

    normalized = normalize_artist_name(artist_display)
    existing = set(existing_foreign_ids)
    exact = [
        option for option in candidates if normalize_artist_name(option.artist_name) == normalized
    ]
    ordered = exact + [option for option in candidates if option not in exact]

    def _exists(option: MatchCandidate) -> bool:
        return option.in_lidarr or option.foreign_artist_id in existing

    if len(exact) > 1:
        options = tuple(ordered[:MAX_MATCH_CANDIDATES])
        return MatchClassification(
            state="ambiguous",
            candidates=options,
            message="Multiple exact matches were found. Choose the correct artist before adding.",
        )
    if len(exact) == 1:
        chosen = exact[0]
        if _exists(chosen):
            return MatchClassification(
                state="exists",
                candidates=(chosen,),
                message="Already in Lidarr.",
            )
        return MatchClassification(state="ready", candidates=(chosen,))
    return MatchClassification(
        state="low_confidence",
        candidates=tuple(ordered[:MAX_MATCH_CANDIDATES]),
        message="No exact name match was found; this artist cannot be selected from the preview.",
    )


def as_exists(classification: MatchClassification) -> MatchClassification:
    """Return the exists classification for a ready result confirmed in Lidarr."""
    chosen = classification.candidates[0] if classification.candidates else None
    if chosen is None:
        return MatchClassification(
            state="not_found", message="No matching artist was found in Lidarr."
        )
    return MatchClassification(
        state="exists",
        candidates=(
            MatchCandidate(
                foreign_artist_id=chosen.foreign_artist_id,
                artist_name=chosen.artist_name,
                disambiguation=chosen.disambiguation,
                in_lidarr=True,
            ),
        ),
        message="Already in Lidarr.",
    )
