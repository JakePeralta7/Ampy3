/**
 * Source and interval presentation - the one place that turns registry ids
 * into what the UI shows.
 *
 * Source display names are fed by GET /v1/sources/ through the
 * SourceCatalogProvider (see contexts/SourceCatalogContext); the fallback
 * labels below only cover the first paint or a missing server entry.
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

export function getSourceLabel(source: string, catalog?: readonly SourceInfoLike[]): string {
  const registered = catalog?.find((entry) => entry.id === source);
  if (registered) return registered.name;
  // Object.hasOwn: inherited keys ("toString", ...) must fall back to the raw
  // id instead of resolving through the prototype.
  return Object.hasOwn(FALLBACK_SOURCE_LABELS, source) ? FALLBACK_SOURCE_LABELS[source] : source;
}

/** Select options for every known source (catalog first, fallback ids too). */
export function getSourceOptions(catalog?: readonly SourceInfoLike[]): SelectOption[] {
  const ids = new Set([
    ...Object.keys(FALLBACK_SOURCE_LABELS),
    ...(catalog ?? []).map((entry) => entry.id),
  ]);
  return [...ids].map((id) => ({ value: id, label: getSourceLabel(id, catalog) }));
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
