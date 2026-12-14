/**
 * Shared polling cadences.
 *
 * Only values that something actually polls on live here: unused knobs
 * (retry backoff, pipeline/task intervals, source cache TTL) were removed so
 * the config cannot imply a behaviour that does not exist. One-shot UI
 * timers (redirect delays, canvas fit) and the bounded match-task poll in
 * usePlaylistDetails (MATCH_POLL_*) are not page-data cadences and stay
 * with their owners.
 */

export const POLLING_CONFIG = {
  /** Default cadence for background refreshes (settings, lists, history). */
  DEFAULT_INTERVAL: 30_000,

  /** How long Explore content is considered fresh before refetching. */
  EXPLORE_CACHE_TTL: 60_000,

  /** Sync-history poll cadence while a pipeline run is active. */
  SYNC_HISTORY_ACTIVE_INTERVAL: 2_000,

  /** Sync-history poll cadence while nothing is running. */
  SYNC_HISTORY_IDLE_INTERVAL: 10_000,

  /** Fast poll cadence after "sync now" until the run lands. */
  SCHEDULED_FAST_POLL_INTERVAL: 3_000,

  /** How long the fast poll runs before giving up. */
  SCHEDULED_FAST_POLL_WINDOW: 60_000,
} as const;
