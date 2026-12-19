import type { ExploreItemOut } from "../../api/explore";
import { getSourceLabel, type SourceInfoLike } from "../../lib/presentation";

const TYPE_LABELS: Record<ExploreItemOut["item_type"], string> = {
  album: "Album",
  playlist: "Playlist",
  artist: "Artist",
  song: "Song",
  video: "Video",
};

export function itemTypeLabel(itemType: ExploreItemOut["item_type"]): string {
  return TYPE_LABELS[itemType] ?? "Item";
}

/** Sync targets only accept playlist URLs today (see core/sources/*). */
export function canCreateSync(item: ExploreItemOut): boolean {
  return item.item_type === "playlist";
}

/** Providers can repeat the same item in one collection; keep the first. */
export function uniqueItems(items: ExploreItemOut[]): ExploreItemOut[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Provider subtitles mix in the item type and platform ("Playlist • YouTube
 * Music"), both of which the card already implies. Keep the meaningful part.
 */
export function cleanSubtitle(item: ExploreItemOut, catalog?: readonly SourceInfoLike[]): string {
  const subtitle = item.subtitle?.trim() ?? "";
  if (!subtitle) return "";

  const sourceLabel = getSourceLabel(item.source_id, catalog);
  const withoutSource = subtitle
    .replace(new RegExp(`\\s*[•·]\\s*${escapeRegExp(sourceLabel)}\\s*$`, "i"), "")
    .trim();

  if (withoutSource.toLowerCase() === itemTypeLabel(item.item_type).toLowerCase()) {
    return "";
  }
  return withoutSource;
}
