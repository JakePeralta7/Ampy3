/**
 * Source and interval presentation - the one place that turns registry ids
 * into what the UI shows.
 *
 * The source catalog is fed by GET /v1/sources/ (see hooks/useSourceCatalog,
 * mounted once by the app layout). Keeping it here means every consumer
 * (playlists, explore, home, pipeline) resolves the same display names, and
 * the fallback map only covers the first paint or a missing server entry.
 */

export interface SourceInfoLike {
  id: string;
  name: string;
}

export interface SelectOption {
  value: string;
  label: string;
  /** Compact form for dense tables ("Every 6h" vs "Every 6 hours"). */
  shortLabel?: string;
}

/** Fallback labels used until the /sources catalog has loaded. */
const FALLBACK_SOURCE_LABELS: Record<string, string> = {
  youtube_music: "YouTube Music",
  deezer: "Deezer",
};

let sourceCatalog: readonly SourceInfoLike[] = [];

/** Feed the presentation module with the latest /sources response. */
export function setSourceCatalog(sources: readonly SourceInfoLike[] | undefined): void {
  sourceCatalog = sources ?? [];
}

/** Drop the catalog (tests); the next query result repopulates it. */
export function resetSourceCatalog(): void {
  sourceCatalog = [];
}

export function getSourceLabel(source: string): string {
  const registered = sourceCatalog.find((entry) => entry.id === source);
  if (registered) return registered.name;
  // Object.hasOwn: inherited keys ("toString", ...) must fall back to the raw
  // id instead of resolving through the prototype.
  return Object.hasOwn(FALLBACK_SOURCE_LABELS, source) ? FALLBACK_SOURCE_LABELS[source] : source;
}

/** Select options for every known source (catalog first, fallback ids too). */
export function getSourceOptions(): SelectOption[] {
  const ids = new Set([
    ...Object.keys(FALLBACK_SOURCE_LABELS),
    ...sourceCatalog.map((entry) => entry.id),
  ]);
  return [...ids].map((id) => ({ value: id, label: getSourceLabel(id) }));
}

/** Canonical interval options for the schedule form. */
export const SCHEDULE_INTERVALS: readonly SelectOption[] = [
  { value: "every_6h", label: "Every 6 hours", shortLabel: "Every 6h" },
  { value: "every_12h", label: "Every 12 hours", shortLabel: "Every 12h" },
  { value: "every_24h", label: "Every 24 hours", shortLabel: "Every 24h" },
  { value: "daily", label: "Daily", shortLabel: "Daily" },
  { value: "weekly", label: "Weekly", shortLabel: "Weekly" },
];

/** Compact interval label for tables/cards; unknown values render raw. */
export function getIntervalLabel(interval: string): string {
  const option = SCHEDULE_INTERVALS.find((entry) => entry.value === interval);
  return option?.shortLabel ?? option?.label ?? interval;
}
