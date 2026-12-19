/**
 * Source and interval presentation - the one place that turns registry ids
 * into what the UI shows.
 *
 * Source display names are fed by GET /v1/sources/ (hooks/useSourceCatalog);
 * the fallback labels below only cover the first paint and call sites that
 * render outside the catalog query.
 */

export interface SourceInfoLike {
  id: string;
  name: string;
}

export interface SelectOption {
  value: string;
  label: string;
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
  { value: "every_6h", label: "Every 6 hours" },
  { value: "every_12h", label: "Every 12 hours" },
  { value: "every_24h", label: "Every 24 hours" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
];

export function getIntervalLabel(interval: string): string {
  // Array lookup is prototype-safe: "toString" is not an option value.
  return SCHEDULE_INTERVALS.find((option) => option.value === interval)?.label ?? interval;
}
