import { describe, expect, it } from "vitest";
import type { ExploreItemOut } from "../../api/explore";
import { canCreateSync, cleanSubtitle, itemTypeLabel, uniqueItems } from "./itemMeta";

function item(overrides: Partial<ExploreItemOut> = {}): ExploreItemOut {
  return {
    id: "item-1",
    title: "Coffee Shop Blend",
    subtitle: "Playlist • YouTube Music",
    item_type: "playlist",
    thumbnail_url: null,
    url: "https://music.youtube.com/playlist?list=PL123",
    source_id: "youtube_music",
    ...overrides,
  };
}

describe("explore item metadata", () => {
  it("labels every item type", () => {
    expect(itemTypeLabel("playlist")).toBe("Playlist");
    expect(itemTypeLabel("artist")).toBe("Artist");
    expect(itemTypeLabel("video")).toBe("Video");
  });

  it("drops a subtitle that only repeats the type and source", () => {
    expect(cleanSubtitle(item())).toBe("");
    expect(
      cleanSubtitle(
        item({ subtitle: "Artist • Deezer", item_type: "artist", source_id: "deezer" }),
      ),
    ).toBe("");
  });

  it("keeps meaningful subtitles", () => {
    expect(cleanSubtitle(item({ subtitle: "50 tracks", source_id: "deezer" }))).toBe("50 tracks");
    expect(cleanSubtitle(item({ subtitle: "Tame Impala", item_type: "song" }))).toBe("Tame Impala");
    expect(cleanSubtitle(item({ subtitle: "Playlist • YouTube Music", item_type: "song" }))).toBe(
      "Playlist",
    );
  });

  it("only offers sync creation for playlists", () => {
    expect(canCreateSync(item())).toBe(true);
    expect(canCreateSync(item({ item_type: "album" }))).toBe(false);
    expect(canCreateSync(item({ item_type: "song" }))).toBe(false);
    expect(canCreateSync(item({ item_type: "artist" }))).toBe(false);
    expect(canCreateSync(item({ item_type: "video" }))).toBe(false);
  });

  it("keeps one card per provider item", () => {
    const first = item({ id: "same", title: "First" });
    const duplicate = item({ id: "same", title: "Duplicate" });
    const other = item({ id: "other", title: "Other" });

    expect(uniqueItems([first, duplicate, other])).toEqual([first, other]);
  });
});
