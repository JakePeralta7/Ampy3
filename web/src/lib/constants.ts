/**
 * Platform identifiers — single source of truth for target and source IDs.
 * Must stay in sync with src/app/constants.py
 *
 * Source display names live in lib/presentation.ts, fed by /v1/sources/.
 */

// Target platform IDs
export const TARGET_PLEX = "Plex";
export const TARGET_JELLYFIN = "Jellyfin";

// Source platform IDs
export const SOURCE_YOUTUBE_MUSIC = "youtube_music";
export const SOURCE_DEEZER = "deezer";

// Display label maps
export const TARGET_LABELS: Record<string, string> = {
  [TARGET_PLEX]: "Plex",
  [TARGET_JELLYFIN]: "Jellyfin",
};

export function getTargetLabel(target: string): string {
  return Object.hasOwn(TARGET_LABELS, target) ? TARGET_LABELS[target] : target;
}
