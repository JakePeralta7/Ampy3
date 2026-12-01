/**
 * Shared polling cadences.
 *
 * Only values that something actually polls on live here: unused knobs
 * (retry backoff, pipeline/task intervals, source cache TTL) were removed so
 * the config cannot imply a behaviour that does not exist.
 */

export const POLLING_CONFIG = {
  /** Default cadence for background refreshes (settings, lists, history). */
  DEFAULT_INTERVAL: 30_000,

  /** How long Explore content is considered fresh before refetching. */
  EXPLORE_CACHE_TTL: 60_000,
} as const;
