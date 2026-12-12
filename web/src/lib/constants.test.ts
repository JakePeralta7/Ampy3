import { describe, expect, it } from "vitest";

import { getSourceLabel, getTargetLabel } from "./constants";

describe("platform labels", () => {
  it("resolves known ids", () => {
    expect(getSourceLabel("youtube_music")).toBe("YouTube Music");
    expect(getSourceLabel("deezer")).toBe("Deezer");
    expect(getTargetLabel("Plex")).toBe("Plex");
    expect(getTargetLabel("Jellyfin")).toBe("Jellyfin");
  });

  it("falls back to the raw id for hostile prototype keys", () => {
    for (const key of ["toString", "constructor", "__proto__", "hasOwnProperty"]) {
      expect(getSourceLabel(key)).toBe(key);
      expect(getTargetLabel(key)).toBe(key);
    }
  });
});
