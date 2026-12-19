"""TrackMatcher — matches a single source track against a target library.

Uses SyncContext for DB access and target resolution. Persists
PlaylistTrackTarget on success.

Manual/bulk parity: this shares the bulk MatchPhase semantics — the
engine's infrastructure and rule-config errors propagate (never disguised
as "no match"), and a successful match persists ``match_score`` exactly
like the bulk upsert does.
"""

import logging
from typing import Any

from sqlalchemy import select

from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import MatchEngine
from src.app.models import PlaylistTrack
from src.app.services.audit import log_event_sync
from src.app.services.match_rules import get_active_rules_sync
from src.app.worker.context import MatchResult, SyncContext
from src.app.worker.match_persist import (
    clear_target_match,
    duration_seconds,
    run_rules,
    track_metadata_from_row,
    upsert_target_match,
)

logger = logging.getLogger(__name__)


class TrackMatcher:
    """Matches a single source track against a target library and persists the result."""

    def __init__(self, ctx: SyncContext) -> None:
        self.ctx = ctx

    def match(self, item_id: str) -> MatchResult:
        """Match a single track by source item_id. Saves PlaylistTrackTarget row."""
        with self.ctx.session() as db:
            stmt = select(PlaylistTrack).where(
                PlaylistTrack.sync_id == self.ctx.sync_id,
                PlaylistTrack.item_id == item_id,
            )
            db_row = db.execute(stmt).scalars().first()
            if not db_row:
                return MatchResult(
                    matched=False,
                    message=f"Track not found (sync={self.ctx.sync_id}, item={item_id})",
                )

            track = track_metadata_from_row(db_row)

            match = self._match_with_rules(track)

            if not match:
                logger.info(
                    "No match for '%s' (sync %d, target %s)",
                    db_row.source_title,
                    self.ctx.sync_id,
                    self.ctx.target_id,
                )
                # One no-match rule, shared with the bulk path: drop this
                # target's previous row so the UI and Finalize never read a
                # stale match.  This path resolves its row by a non-empty
                # item_id, so the bulk path's missing-id branch cannot occur
                # here by construction.
                clear_target_match(db, db_row.id, self.ctx.target_id)
                return MatchResult(
                    matched=False,
                    message=f"No match found for '{db_row.source_title}'",
                )

            match_item_id = match.get("item_id")
            duration = duration_seconds(match)
            upsert_target_match(db, db_row.id, self.ctx.target_id, match)

            log_event_sync(
                event_type="track.matched",
                resource_type="track",
                resource_id=match_item_id,
                summary=(
                    f"Track '{db_row.source_title}' by {db_row.source_artist or '?'}"
                    f" matched to '{match.get('title', '')}'"
                    f" in sync {self.ctx.sync_id}"
                ),
                actor_user_id=self.ctx.user_id,
            )

            logger.info(
                "Matched '%s' to '%s' (sync %d, target %s)",
                db_row.source_title,
                match.get("title", ""),
                self.ctx.sync_id,
                self.ctx.target_id,
            )

            return MatchResult(
                matched=True,
                message=f"Matched '{db_row.source_title}' to '{match.get('title', '')}'",
                item_id=match_item_id,
                title=match.get("title"),
                artist_name=match.get("artist_name"),
                album_name=match.get("album_name"),
                duration=duration,
                rule_id=match.get("_rule_id"),
                score=match.get("score"),
            )

    def _match_with_rules(self, track: TrackMetadata) -> dict[str, Any] | None:
        """Resolve the manual path's rules/engine, then run them.

        Rule loading and engine construction stay local to this path; the
        engine invocation and first-match selection are shared with the
        bulk path in match_persist.run_rules.  Infrastructure failures
        propagate unchanged (never a bogus "no match").
        """
        rules = get_active_rules_sync()
        if not rules:
            return None
        engine = MatchEngine(self.ctx.target)
        return run_rules(track, engine, rules)
